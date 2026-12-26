#!/usr/bin/env python3
"""Verify scripts/ocs_accounts.py and the parts of scripts/remove_user.py about OCS: joining an old account to the
person it belongs to moves everything from the account they were given, loses no result, shuts out whoever knew the old
password, and refuses whatever isn't clear. A dry run says the same and changes nothing at all.

Runs the real app against throwaway SQLite databases with foreign keys enforced (like production) and the network
blocked, and checksums the real dev DB before and after to prove it was never touched.

Usage:  python scripts/verify/verify_ocs_join.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, secrets, io, json, logging, os, re, socket, stat, sys, tempfile, warnings
from contextlib import redirect_stdout
from datetime import datetime, timedelta

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "scripts"))
os.environ.setdefault("SECRET_KEY", "verify-ocs-join-0123456789abcdef")
warnings.filterwarnings("ignore")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Aa1!TestPass9"
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""), flush=True)
    if not cond:
        _failures.append(label)


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def no_network(*_args, **_kwargs):
    raise OSError("network blocked by verify_ocs_join.py")


def result(best, day):
    return {"best_score": best, "last_score": best, "attempts": 1, "completions": 1, "best_time_s": 60, "completed_at": f"2026-12-{day:02d}T10:00:00.000Z", "hints": 0}


def save(uid, day, results, **parts):
    return {"schema_version": 2, "learner_uid": uid, "updated_at": f"2026-12-{day:02d}T10:00:00.000Z", "free_play": results, "settings": {"input": uid}, **parts}


BOSS_PASSWORD = "Aa1!" + secrets.token_urlsafe(16)  # new every run, for a throwaway database


def main():
    real_before = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    socket.socket.connect = no_network
    tmp = tempfile.mkdtemp(prefix="ocs-join-")
    from sqlalchemy import create_engine, event, text
    from main import app, db  # registers every model and blueprint
    from model.microblog import MicroBlog
    from model.ocs_link import OcsJoinedUid, OcsLink, OcsPerson, link_for
    from model.training import TrainingSession
    from model.user import User
    from model.vr_assignment import VRAssignment, VRAssignmentLearner, VRClass, VRClassLearner
    from model.vr_profile import DATA_MAX_BYTES, VRProfile
    import ocs_accounts, remove_user
    app.config.update(TESTING=True, PROPAGATE_EXCEPTIONS=False)
    ocs_accounts.BACKUP_DIR = os.path.join(tmp, "backups")
    logged = []

    class Listen(logging.Handler):
        def emit(self, record):
            logged.append(record.getMessage())
    app.logger.handlers = [Listen()]
    app.logger.setLevel(logging.INFO)
    now = {"db": None}

    def new_database(name, teachers=True):
        now["db"] = os.path.join(tmp, name)
        engine = create_engine(f"sqlite:///{now['db']}")

        @event.listens_for(engine, "connect")
        def foreign_keys_on(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
        with app.app_context():
            db.session.remove()
            db.engines[None] = engine
            db.create_all()
            if not teachers:  # a database from before classes could have more than one
                db.session.execute(text("DROP TABLE vr_class_teachers"))
                db.session.execute(text("DROP TRIGGER IF EXISTS vr_class_teachers_gone"))
            db.session.commit()

    def rows(sql, **values):
        with app.app_context():
            return [tuple(row) for row in db.session.execute(text(sql), values)]

    def one(sql, **values):
        return rows(sql, **values)[0][0]

    def add(uid, role="User", active=True, password=PASSWORD):
        with app.app_context():
            user = User(name=f"{uid} name", uid=uid, password=password, role=role)
            user.active = active
            user.email = f"{uid}@example.com"
            user.create()
            return user.id

    def visit(number, uid, role="User"):
        with app.app_context():
            link = link_for(OcsPerson(number, uid, f"{uid} on OCS", role))
            return link.user.uid

    def add_all(build):
        with app.app_context():
            db.session.add_all(build(lambda uid: User.query.filter_by(_uid=uid).first().id))
            db.session.commit()

    def give_save(uid, data, day, raw=None):
        with app.app_context():
            profile = VRProfile(User.query.filter_by(_uid=uid).first().id, 2, data)
            profile.updated_at = datetime(2026, 12, day, 10)
            if raw is not None:
                profile.data = raw
            db.session.add(profile)
            db.session.commit()

    def saved(uid):
        with app.app_context():
            profile = VRProfile.of(User.query.filter_by(_uid=uid).first().id)
            return None if profile is None else (json.loads(profile.data), profile.updated_at)

    everything = []

    def join(*lines, apply=False, relink=False, header="ocs_id,ocs_uid,vr_uid", raw=None):
        path = os.path.join(tmp, "people.csv")
        with open(path, "wb") as fh:
            fh.write(raw if raw is not None else "\n".join([header, *lines, ""]).encode())
        out = []
        code = ocs_accounts.join_accounts(path, apply=apply, relink=relink, out=out.append)
        everything.extend(out)
        return code, "\n".join(out)

    def same_but_for_the_ending(dry, real):
        """The dry run's lines, and the real run's, without what only one of them can say."""
        def kept(said):
            return [line for line in said.split("\n") if not re.search(r"a copy|DRY RUN|row\(s\):", line)]
        return kept(dry) == kept(real)

    def unchanged(before):
        with app.app_context():
            db.session.remove()
        return sha256(now["db"]) == before

    # ---- One student with an account from before, who has been here since
    new_database("one.db")
    for uid, role in (("boss", "Admin"), ("teach", "Teacher"), ("ana", "User"), ("ben", "User")):
        add(uid, role)
    check("ana from OCS was given a new account", visit(104, "Ana") == "Ana-ocs")
    add_all(lambda who: [VRClass("Both", who("teach")), VRClass("New only", who("teach")), VRClass("Hers", who("Ana-ocs")), VRClass("Shared", who("ana")), VRClass("Help", who("teach"))])
    add_all(lambda who: [VRClassLearner(class_id=1, user_id=who("ana")), VRClassLearner(class_id=1, user_id=who("Ana-ocs")), VRClassLearner(class_id=2, user_id=who("Ana-ocs")), VRClassLearner(class_id=1, user_id=who("ben")),
                         VRAssignment(1, "a.b", who("teach")), VRAssignment(2, "a.b", who("teach")), VRAssignment(3, "a.b", who("Ana-ocs"))])
    add_all(lambda who: [VRAssignmentLearner(assignment_id=1, user_id=who("ana")), VRAssignmentLearner(assignment_id=1, user_id=who("Ana-ocs")), VRAssignmentLearner(assignment_id=2, user_id=who("Ana-ocs")),
                         TrainingSession(who("ana"), "a.b"), TrainingSession(who("Ana-ocs"), "a.b"), TrainingSession(who("Ana-ocs"), "a.c"), TrainingSession(who("ben"), "a.b"),
                         MicroBlog(user_id=who("Ana-ocs"), content="hello"), OcsJoinedUid("ana-older", User.query.filter_by(_uid="Ana-ocs").first())])
    with app.app_context():
        ids = {user.uid: user.id for user in User.query}
        for class_id, uid in ((5, "ana"), (5, "Ana-ocs"), (4, "Ana-ocs"), (3, "ana"), (2, "Ana-ocs"), (1, "ben")):
            db.session.execute(text("INSERT INTO vr_class_teachers (class_id, user_id, added_at) VALUES (:c, :u, '2026-01-01 00:00:00')"), {"c": class_id, "u": ids[uid]})
        db.session.commit()
    old_save, new_save = save("ana", 3, {"a": result(90, 1), "b": result(40, 2)}), save("Ana-ocs", 9, {"b": result(70, 8), "c": result(50, 8)})
    give_save("ana", old_save, 20)
    give_save("Ana-ocs", new_save, 9)
    client = app.test_client()
    check("before it, the old password works", client.post("/api/authenticate", json={"uid": "ana", "password": PASSWORD}).status_code == 200 and client.get("/api/id").status_code == 200)
    version = one("SELECT token_version FROM users WHERE _uid = 'ana'")
    others = rows("SELECT * FROM users WHERE _uid IN ('boss', 'teach', 'ben') ORDER BY id")

    logged.clear()
    before = sha256(now["db"])
    code, dry = join("104,ana,ana")
    print("\n" + dry + "\n")
    check("a dry run is fine (exit 0) and says that it changed nothing", code == 0 and "DRY RUN" in dry and "1 would be joined" in dry, dry)
    check("the database is byte for byte the same after it", unchanged(before))
    check("it wrote no copy of a save, and nothing to the log", not os.path.exists(ocs_accounts.BACKUP_DIR) and logged == [], logged)
    code, real = join("104,ana,ana", apply=True)
    check("--apply does it (exit 0) and says the same as the dry run", code == 0 and "1 joined" in real and same_but_for_the_ending(dry, real), real)

    link = rows("SELECT ocs_id, ocs_uid, user_id, made, uid_taken, name FROM ocs_links")
    check("the link goes to the old account, which wasn't made for them and isn't taken", link == [(104, "Ana", ids["ana"], 0, 0, "Ana on OCS")], link)
    check("the training sessions are together, and nobody else's moved", rows("SELECT user_id, COUNT(*) FROM training_sessions GROUP BY user_id ORDER BY user_id") == [(ids["ana"], 3), (ids["ben"], 1)])
    check("so are the class places, once each", rows("SELECT class_id FROM vr_class_learners WHERE user_id = :u ORDER BY class_id", u=ids["ana"]) == [(1,), (2,)] and one("SELECT COUNT(*) FROM vr_class_learners") == 3)
    check("and the assignment places", rows("SELECT assignment_id FROM vr_assignment_learners ORDER BY assignment_id, user_id") == [(1,), (2,)])
    check("a class the emptied account owned is the old account's", one("SELECT owner_id FROM vr_classes WHERE id = 3") == ids["ana"])
    check("co-teacher places move once each, and nobody is a co-teacher of a class they own",
          rows("SELECT class_id, user_id FROM vr_class_teachers ORDER BY class_id") == [(1, ids["ben"]), (2, ids["ana"]), (5, ids["ana"])], rows("SELECT * FROM vr_class_teachers"))
    data, when = saved("ana")
    check("the two saved games are one, with every result and the best of each", {k: v["best_score"] for k, v in data["free_play"].items()} == {"a": 90, "b": 70, "c": 50}, data["free_play"])
    check("with the newer save's settings, and the old account's user ID", data["settings"] == {"input": "Ana-ocs"} and data["learner_uid"] == "ana")
    check("every device sees that it changed: both times are later than either save's", when > datetime(2026, 12, 20, 10) and data["updated_at"] > new_save["updated_at"] and when.microsecond == 0, (when, data["updated_at"]))
    check("and there is one profile", one("SELECT COUNT(*) FROM vr_profiles") == 1)
    copies = {}
    for name in os.listdir(ocs_accounts.BACKUP_DIR):
        path = os.path.join(ocs_accounts.BACKUP_DIR, name)
        with open(path) as fh:
            kept = json.load(fh)
        copies[kept["learner_id"]] = kept["data"]
        check("a copy is only for the server's own user, and the command says where it is", stat.S_IMODE(os.stat(path).st_mode) == 0o600 and path in real, oct(os.stat(path).st_mode))
    check("both saves are kept as they were", copies == {"ana": old_save, "Ana-ocs": new_save}, list(copies))
    check("the emptied account is switched off", one("SELECT active FROM users WHERE _uid = 'Ana-ocs'") == 0)
    check("its user ID is kept for the old account, with what it was given before", rows("SELECT uid, user_id FROM ocs_joined_uids ORDER BY uid") == [("Ana-ocs", ids["ana"]), ("ana-older", ids["ana"])])
    check("it says what stays behind, and leaves it", "microblogs.user_id 1" in real or "microblogs._user_id 1" in real and one("SELECT COUNT(*) FROM microblogs") == 1, real)
    check("the old password doesn't work any more", app.test_client().post("/api/authenticate", json={"uid": "ana", "password": PASSWORD}).status_code == 401)
    check("and whoever was signed in with it is out", client.get("/api/id").status_code == 401 and one("SELECT token_version FROM users WHERE _uid = 'ana'") == version + 1)
    check("nobody else's account changed", rows("SELECT * FROM users WHERE _uid IN ('boss', 'teach', 'ben') ORDER BY id") == others)
    check("the person comes in to the old account", visit(104, "ana") == "ana")
    check("one AUDIT line says what happened", len(logged) == 1 and all(word in logged[0] for word in ("AUDIT", "'ana'", "104", "'Ana-ocs'")), logged)
    before = sha256(now["db"])
    code, said = join("104,ana,ana", apply=True)
    check("doing it again is fine and changes nothing", code == 0 and "1 so already" in said and unchanged(before), said)

    # ---- What it refuses
    new_database("refuse.db", teachers=False)
    for uid, role, active in (("boss", "Admin", True), ("off_boss", "Admin", False), ("teach", "Teacher", True), ("Ana", "User", True), ("ben", "User", True), ("cat", "User", True), ("off", "User", False), ("gone", "User", False)):
        add(uid, role, active)
    visit(1, "new1"), visit(2, "new2")
    with app.app_context():
        db.session.add(OcsLink(OcsPerson(50, "ben_ocs", "Ben", "User"), User.query.filter_by(_uid="ben").first(), made=False))
        db.session.add(OcsJoinedUid("gone", User.query.filter_by(_uid="ben").first()))
        db.session.commit()
    before, accounts = sha256(now["db"]), rows("SELECT * FROM users ORDER BY id")
    for label, lines, why in (("a user ID nobody has here", ["1,new1,nobody"], "no account"), ("one with other capitals", ["1,new1,ana"], "no account"), ("one with a space after it", ["1,new1,Ana "], "no account"),
                              ("the last active Admin's account", ["1,new1,boss"], "last active Admin"), ("an account that is switched off", ["1,new1,off"], "switched off"),
                              ("an account that was joined into another one", ["1,new1,gone"], "joined into another"), ("an account that belongs to somebody else", ["1,new1,ben"], "belongs to ocs_uid 'ben_ocs'"),
                              ("a person whose account wasn't made for them", ["50,ben_ocs,cat"], "wasn't made for them"), ("the same user ID with another id", ["51,ben_ocs,ben"], "belongs to ocs_uid"),
                              ("one person twice", ["1,new1,Ana", "1,new1,cat"], "same OCS id"), ("one user ID twice, in other capitals", ["1,new1,Ana", "3,NEW1,cat"], "same OCS user ID"),
                              ("one account twice", ["1,new1,Ana", "2,new2,Ana"], "same account"), ("the same row twice", ["1,new1,Ana", "1,new1,Ana"], "same")):
        for apply in (False, True):
            code, said = join(*lines, apply=apply)
            check(f"{label} is refused{' with --apply' if apply else ''} (exit 1), and nothing changes",
                  code == 1 and why in said and said.count("REFUSED") == len(lines) and unchanged(before), said)
    code, said = join("1,new1,off", "2,new2,Ana", "3,third,gone")
    check("a dry run marks an account that is switched off, and names it at the end for staff to decide", code == 1 and "-> 'off'  [SWITCHED OFF]" in said
          and "Switched off here, so they are not joined: 'off' (0 session(s))\n" in said and said.count("SWITCHED OFF") == 1, said)
    check("   and the rest of the list is still looked at", "1 would be joined" in said and unchanged(before), said)
    code, said = join("2,new2,Ana")
    check("   and without one it says nothing about it", "witched off here" not in said, said)
    for label, raw in (("another header", b"ocs_uid,ocs_id,vr_uid\nnew1,1,Ana\n"), ("no header", b"1,new1,Ana\n"), ("nothing in it", b""), ("only a header", b"ocs_id,ocs_uid,vr_uid\n"), ("too few values", b"ocs_id,ocs_uid,vr_uid\n1,new1,Ana\n2,new2\n"),
                       ("too many values", b"ocs_id,ocs_uid,vr_uid\n1,new1,Ana,x\n"), ("an id that isn't a number", b"ocs_id,ocs_uid,vr_uid\none,new1,Ana\n"), ("an id of 0", b"ocs_id,ocs_uid,vr_uid\n0,new1,Ana\n"),
                       ("an id that is too big", b"ocs_id,ocs_uid,vr_uid\n2147483648,new1,Ana\n"), ("an empty user ID", b"ocs_id,ocs_uid,vr_uid\n1, ,Ana\n"), ("no account", b"ocs_id,ocs_uid,vr_uid\n1,new1,\n"),
                       ("bytes that aren't text", b"ocs_id,ocs_uid,vr_uid\n1,\xff\xfe,Ana\n"), ("an open quote", b'ocs_id,ocs_uid,vr_uid\n1,"new1,Ana\n')):
        code, said = join(raw=raw, apply=True)
        check(f"a file with {label} is refused as a whole", code == 1 and said.startswith("STOP") and unchanged(before), said)
    out = []
    check("so is a file that isn't there", ocs_accounts.join_accounts(os.path.join(tmp, "none.csv"), out=out.append) == 1 and out[0].startswith("STOP"), out)
    check("no account has changed", rows("SELECT * FROM users ORDER BY id") == accounts)

    code, said = join("1,new1,nobody", "2,new2,cat", "70,never_here,teach", apply=True)
    check("each row is on its own: the good ones are done, and the exit is 1", code == 1 and "2 joined" in said and visit(2, "new2") == "cat", said)
    check("a staff account keeps its password and stays signed in", "keeps its password" in said and app.test_client().post("/api/authenticate", json={"uid": "teach", "password": PASSWORD}).status_code == 200)
    check("somebody who hasn't been here yet comes in to the joined account", visit(70, "never_here", "Teacher") == "teach" and rows("SELECT name, role FROM ocs_links WHERE ocs_id = 70") == [("never_here on OCS", "Teacher")])
    add("boss2", "Admin")
    code, said = join("80,ocs_boss,boss2", apply=True)
    check("an Admin's account can be joined when another Admin is left", code == 0 and rows("SELECT token_version FROM users WHERE _uid = 'boss2'") == rows("SELECT token_version FROM users WHERE _uid = 'boss'"), said)
    code, said = join(raw=b"\xef\xbb\xbfocs_id,ocs_uid,vr_uid\r\n1,new1,Ana\r\n\r\n", apply=True)
    check("a file from Excel works too", code == 0 and visit(1, "new1") == "Ana", said)
    code, said = join("90,new9,new1", apply=True)
    check("an emptied account can't be joined to anybody", code == 1 and "joined into another" in said, said)

    # ---- An old guest account becomes an ordinary one, because guest accounts are switched off after a few hours
    new_database("guest.db", teachers=False)
    add("boss", "Admin"), add("gast", "Guest"), add("other_guest", "Guest")
    with app.app_context():
        db.session.execute(text("UPDATE users SET last_verified = '2026-01-01 00:00:00' WHERE _role = 'Guest'"))
        db.session.commit()
    code, dry = join("9,gast,gast")
    check("a dry run says that a guest account becomes an ordinary one, and leaves it", code == 0 and "guest account" in dry and rows("SELECT _role FROM users WHERE _uid = 'gast'") == [("Guest",)], dry)
    code, said = join("9,gast,gast", apply=True)
    check("   and --apply does it", code == 0 and same_but_for_the_ending(dry, said) and rows("SELECT _role, active FROM users WHERE _uid = 'gast'") == [("User", 1)], said)
    with app.app_context():
        User.query.filter_by(_uid="boss").first().update({"password": BOSS_PASSWORD})
        User.query.filter_by(_uid="boss").first().activate()
    boss = app.test_client()
    assert boss.post("/api/authenticate", json={"uid": "boss", "password": BOSS_PASSWORD}).status_code == 200, "could not sign in as boss"
    seen, off = boss.get("/api/admin/accounts").status_code, boss.post("/api/guest/disable", json={}).status_code
    check("so neither the list of accounts nor switching off the guests locks that person out", (seen, off) == (200, 200)
          and rows("SELECT _uid, active FROM users WHERE _uid IN ('gast', 'other_guest') ORDER BY 1") == [("gast", 1), ("other_guest", 0)], (seen, off))

    # ---- Whoever was joined signs in with OCS from then on
    new_database("password.db", teachers=False)
    add("boss", "Admin"), add("joe"), add("teach", "Teacher")
    join("5,joe,joe", "6,teach,teach", apply=True)
    with app.app_context():
        for uid, gets_one in (("joe", False), ("teach", True)):
            try:
                User.query.filter_by(_uid=uid).first().update({"password": "Aa1!" + secrets.token_urlsafe(9)})
                got = True
            except Exception as error:
                got = getattr(error, "code", None) != 400
            db.session.rollback()
            check(f"a joined {'teacher keeps' if gets_one else 'student never gets'} a password of this server", got is gets_one)

    # ---- --relink
    new_database("relink.db", teachers=False)
    add("boss", "Admin"), add("dan"), add("eve")
    join("5,dan,dan", "6,eve,eve", apply=True)
    check("dan changed his user ID on OCS, and is somebody new", visit(5, "daniel") == "daniel")
    add_all(lambda who: [TrainingSession(who("daniel"), "a.b"), TrainingSession(who("eve"), "a.b")])
    code, said = join("5,daniel,dan", apply=True)
    check("his old account isn't given to the new name by itself", code == 1 and "--relink" in said, said)
    before = sha256(now["db"])
    code, dry = join("5,daniel,dan", relink=True)
    check("with --relink a dry run still changes nothing", code == 0 and unchanged(before), dry)
    code, real = join("5,daniel,dan", relink=True, apply=True)
    check("and --apply does the same, and says who it was taken from", code == 0 and same_but_for_the_ending(dry, real) and "RELINK: it is taken from ocs_uid 'dan' (id 5)" in real, real)
    check("he has his old account, with what he did since", visit(5, "daniel") == "dan" and rows("SELECT COUNT(*) FROM training_sessions s JOIN users u ON u.id = s.user_id WHERE u._uid = 'dan'") == [(1,)])
    check("and the old name counts as somebody new", visit(5, "dan") == "dan-ocs")
    kept = "SELECT u._uid FROM ocs_joined_uids j LEFT JOIN users u ON u.id = j.user_id WHERE j.uid = 'daniel'"
    check("and his account remembers the one that went into it", rows(kept) == [("dan",)], rows(kept))
    code, dry = join("5,daniel,eve", "6,eve,dan", relink=True)
    code2, real = join("5,daniel,eve", "6,eve,dan", relink=True, apply=True)
    check("two people who were mixed up can be put right in one file", code == code2 == 0 and same_but_for_the_ending(dry, real) and (visit(5, "daniel"), visit(6, "eve")) == ("eve", "dan"), real)
    check("neither old account is emptied or switched off by that", rows("SELECT COUNT(*) FROM users WHERE _uid IN ('dan', 'eve') AND active = 1") == [(2,)] and "keeps everything" in real
          and rows("SELECT u._uid, COUNT(*) FROM training_sessions s JOIN users u ON u.id = s.user_id GROUP BY u._uid ORDER BY 1") == [("dan", 1), ("eve", 1)])
    check("the user ID that went into his account goes with him, and not with the account", rows(kept) == [("eve",)], rows(kept))
    add("mia"), visit(81, "ben")
    join("81,ben,mia", apply=True)
    code, real = join("82,mia,mia", relink=True, apply=True)
    ben = "SELECT u._uid FROM ocs_joined_uids j LEFT JOIN users u ON u.id = j.user_id WHERE j.uid = 'ben'"
    check("when somebody was joined to the wrong account, its owner isn't told about their user ID afterwards", code == 0 and visit(82, "mia") == "mia"
          and rows(ben) == [(None,)] and "no longer shown to this one" in real, (rows(ben), real))
    check("   and it is still kept", visit(83, "ben") == "ben-ocs")
    check("it warns when neither the id nor the user ID is the same", "neither the id nor the user ID" in real, real)

    # ---- Saved games that are hard to join
    big = {"layout": [{"item": "x" * (DATA_MAX_BYTES - 2000)}], "saved_at": "2026-12-09T10:00:00.000Z"}
    many = {f"m{number}": result(5, 5) for number in range(20)}
    for label, old, new, raws, wanted in (
            ("only the new account has one: it moves over", None, save("n", 9, {"c": result(5, 5)}), (None, None), save("n", 9, {"c": result(5, 5)})),
            ("only the old account has one: it stays", save("o", 3, {"a": result(5, 5)}), None, (None, None), save("o", 3, {"a": result(5, 5)})),
            ("together they are too big: the newer one stays as it is", save("o", 3, many), save("n", 9, {}, open_world=big), (None, None), save("n", 9, {}, open_world=big)),
            ("too big, and the old account's is the newer one", save("o", 9, {}, open_world=big), save("n", 3, many), (None, None), save("o", 9, {}, open_world=big)),
            ("one can't be read: the other's results stay", save("o", 3, {"a": result(5, 5)}), {}, (None, '{"free_play": '), {"a"}),
            ("the other way around", {}, save("n", 9, {"c": result(5, 5)}), ("[1, 2]", None), {"c"})):
        new_database(f"save{len(everything)}.db", teachers=False)
        add("boss", "Admin"), add("fay"), visit(8, "fay")
        for uid, data, raw, day in (("fay", old, raws[0], 3), ("fay-ocs", new, raws[1], 9)):
            if data is not None:
                give_save(uid, data, day, raw)
        copies = set(os.listdir(ocs_accounts.BACKUP_DIR))
        code, said = join("8,fay,fay", apply=True)
        data, when = saved("fay") or ({}, None)
        good = data == wanted if isinstance(wanted, dict) else set(data["free_play"]) == wanted
        check(f"{label}", code == 0 and good and ("NOT merged" in said) == ("too big" in label)
              and ("can't be read, so nothing came from it" in said) == ("way around" in label or "can't be read" in label), said)
        if old is not None and new is not None:
            check("  and a copy of both is there, and the time is new", len(set(os.listdir(ocs_accounts.BACKUP_DIR)) - copies) == 2 and when > datetime(2026, 12, 9, 10), when)

    # ---- A reset on one of the two never takes away what was played on the other
    story = lambda mission, day: {"pc": {"current": mission, "completed": [mission], "results": {mission: result(70, day)}}}
    for label, old_reset, new_reset in (("the new account", None, 9), ("the old account", 9, None), ("both", 5, 9)):
        new_database(f"reset-{label[4:7].strip()}.db", teachers=False)
        add("boss", "Admin"), add("fay"), visit(8, "fay")
        at = lambda day: {} if day is None else {"reset_at": {mode: f"2026-12-{day:02d}T09:00:00.000Z" for mode in ("free_play", "story")}}
        give_save("fay", save("fay", 7, {"a": result(95, 6)}, story=story("s1", 6), activity={"seen": ["finale_a"]}, **at(old_reset)), 7)
        give_save("fay-ocs", save("fay-ocs", 9, {"b": result(60, 8)}, story=story("s2", 8), **at(new_reset)), 9)
        join("8,fay,fay", apply=True)
        data, _ = saved("fay")
        check(f"a reset on {label} takes away nothing of the other", set(data["free_play"]) == {"a", "b"} and set(data["story"]["pc"]["results"]) == {"s1", "s2"}
              and set(data["story"]["pc"]["completed"]) == {"s1", "s2"} and data["activity"]["seen"] == ["finale_a"], data)

    # ---- When something breaks halfway
    new_database("broken.db", teachers=False)
    add("boss", "Admin"), add("gus"), add("hal"), visit(8, "gus")
    give_save("gus", old_save, 3)
    give_save("gus-ocs", new_save, 9)
    add_all(lambda who: [TrainingSession(who("gus-ocs"), "a.b")])
    before, copies, lines = sha256(now["db"]), os.listdir(ocs_accounts.BACKUP_DIR), len(logged)
    real_password, ocs_accounts.random_password = ocs_accounts.random_password, lambda: "weak"
    code, said = join("8,gus,gus", apply=True)
    ocs_accounts.random_password = real_password
    check("a row that breaks halfway changes nothing, leaves no copy, and isn't in the log as done", code == 1 and "FAILED" in said and unchanged(before)
          and os.listdir(ocs_accounts.BACKUP_DIR) == copies and len(logged) == lines, said)
    code, said = join("8,gus,gus", "9,hal,hal", apply=True)
    check("and it works the next time", code == 0 and visit(8, "gus") == "gus", said)

    # ---- list, and what is shown
    out = []
    code = ocs_accounts.list_accounts(out=out.append)
    line = next(line.split() for line in out if line.startswith("gus "))
    check("list shows each account with its role, state, sessions and OCS person", code == 0 and line == ["gus", "User", "yes", "1", "gus", "8"] and any(line_.split() == ["boss", "Admin", "yes", "0", "-", "-"] for line_ in out), out)
    check("names only with --names", "gus name" not in "\n".join(out) and ocs_accounts.list_accounts(names=True, out=everything.append) == 0 and "gus name" in everything[-5] + everything[-4] + everything[-3] + everything[-2])
    add("new\x9b2Jline")
    ocs_accounts.list_accounts(out=out.append)
    check("a user ID can't send commands to the terminal", "\x9b" not in "\n".join(out) and any("new?2Jline" in line_ for line_ in out))
    shown = "\n".join(everything + out + logged)
    check("nothing it showed or logged has a password or an email", not any(word in shown for word in ("pbkdf2", PASSWORD, "Aa1!", "@example.com")))

    # ---- remove_user.py
    said = io.StringIO()
    with redirect_stdout(said):
        code = remove_user.remove_users(["gus"], also=(), apply=False)
        code2 = remove_user.remove_users(["gus"], also=("training_sessions", "vr_profiles"), apply=True)
    check("removing somebody takes their link along", code2 == 0 and one("SELECT COUNT(*) FROM ocs_links WHERE ocs_id = 8") == 0 and "ocs_links: 1 row(s) link them" in said.getvalue(), said.getvalue())
    check("and their joined user ID stays kept, for nobody", rows("SELECT uid, user_id FROM ocs_joined_uids") == [("gus-ocs", None)], rows("SELECT uid, user_id FROM ocs_joined_uids"))
    with redirect_stdout(said):
        remove_user.remove_users(["gus-ocs"], apply=True)
    check("also when the emptied account is removed", rows("SELECT uid FROM ocs_joined_uids") == [("gus-ocs",)] and one("SELECT COUNT(*) FROM users WHERE _uid = 'gus-ocs'") == 0
          and app.test_client().post("/api/user/guest", json={"uid": "gus-ocs", "password": PASSWORD}).status_code == 400)
    check("the person can come back, to a new account", visit(8, "gus") == "gus")

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)
    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
