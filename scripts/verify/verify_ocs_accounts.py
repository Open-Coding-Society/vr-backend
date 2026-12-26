#!/usr/bin/env python3
"""Verify model/ocs_link.py, which says whose account is whose for people who sign in with OCS: a first visit makes an
account and never hands somebody one that is there, two first visits at once make one, the role from OCS is never
saved, a user ID that was joined into an account can't be taken, and a backup and an upgrade keep all of it.

Runs the real app against throwaway SQLite databases with the network blocked, and checksums the real dev DB before
and after to prove it was never touched.

Usage:  python scripts/verify/verify_ocs_accounts.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, importlib.util, json, logging, os, socket, sqlite3, subprocess, sys, tempfile, threading, time, unicodedata, warnings
from contextlib import redirect_stdout
from unittest.mock import patch

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "scripts"))
os.environ.setdefault("SECRET_KEY", "verify-ocs-accounts-0123456789abcdef")
warnings.filterwarnings("ignore")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Aa1!TestPass9"
KEPT = "belonged to an account that was joined"
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""), flush=True)
    if not cond:
        _failures.append(label)


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def no_network(*_args, **_kwargs):
    raise OSError("network blocked by verify_ocs_accounts.py")


def open_database(path, create=True):
    from sqlalchemy import create_engine
    from main import app, db  # registers every model and blueprint
    with app.app_context():
        db.session.remove()
        db.engines[None] = create_engine(f"sqlite:///{path}")
        if create:
            db.create_all()
    return app, db


def child(spec):
    """Another process: one first visit at a set moment, or db_upgrade.py on one database."""
    app, db = open_database(spec["db"], create=False)
    if spec["what"] == "upgrade":
        import db_schema, db_upgrade
        db_schema.BACKUP_DIR = spec["backups"]
        sys.argv = ["db_upgrade.py"] + spec["args"]
        return db_upgrade.main()
    from model.ocs_link import OcsPerson, link_for
    time.sleep(max(0, spec["at"] - time.time()))
    with app.app_context():
        print("ACCOUNT", link_for(OcsPerson(*spec["person"])).user.uid)
    return 0


def start_child(**spec):
    return subprocess.Popen([sys.executable, os.path.abspath(__file__)], env=dict(os.environ, VERIFY_OCS_ACCOUNTS=json.dumps(spec)),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def main():
    real_before = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    socket.socket.connect = no_network
    tmp = tempfile.mkdtemp(prefix="ocs-accounts-")
    app, db = open_database(os.path.join(tmp, "new.db"))
    from sqlalchemy import event, text
    from model.user import User
    from model.ocs_link import (OcsJoinedUid, OcsLink, OcsPerson, export_joined_uids, export_links, import_joined_uids, import_links, joined_uids, link_for)
    app.config.update(TESTING=True, PROPAGATE_EXCEPTIONS=False, GITHUB_TOKEN=None, UPLOAD_FOLDER=os.path.join(tmp, "uploads"))
    logging.disable(logging.CRITICAL)

    def person(number, uid, role="User", name=None):
        return OcsPerson(number, uid, name or f"{uid} on OCS", role)

    def visit(*args, **more):
        """(uid here, whether it says that the user ID was taken, user id)"""
        with app.app_context():
            link = link_for(person(*args, **more))
            return link.user.uid, link.uid_taken, link.user_id

    def add(uid, role="User", active=True):
        with app.app_context():
            user = User(name=f"{uid} here", uid=uid, password=PASSWORD, role=role)
            user.active = active
            user.create()

    def rows(sql, **values):
        with app.app_context():
            return [tuple(row) for row in db.session.execute(text(sql), values)]

    def client_for(uid):
        client = app.test_client()
        r = client.post("/api/authenticate", json={"uid": uid, "password": PASSWORD})
        assert r.status_code == 200, f"could not sign in as {uid}: {r.status_code}"
        return client

    # ---- An account that was here already is never handed over
    for uid, role in (("boss", "Admin"), ("boss2", "Admin"), ("teach", "Teacher"), ("sam", "User"), ("Mixed.Case", "User")):
        add(uid, role)
    with app.app_context():
        User.query.filter_by(_uid="boss2").first().activate()
    before = rows("SELECT * FROM users ORDER BY id")
    for number, uid, here in ((1, "boss", "boss"), (2, "teach", "teach"), (3, "sam", "sam"), (4, "mixed.CASE", "Mixed.Case"), (5, "  SAM ", "sam")):
        account = visit(number, uid)
        check(f"somebody from OCS called {uid!r} gets a new account of their own, not the one of {here!r}",
              account[1] is True and account[0].lower().startswith(uid.strip().lower() + "-ocs") and account[2] not in [row[0] for row in before], account)
    check("the second one with the same name gets the next ending", visit(5, "sam")[0] == "SAM-ocs2", visit(5, "sam"))
    check("nothing about the accounts that were here has changed", rows("SELECT * FROM users WHERE id <= :n ORDER BY id", n=len(before)) == before)
    check("a free user ID is kept as it is", visit(10, "ana")[:2] == ("ana", False))
    made = rows("SELECT _name, _role, active, _email FROM users WHERE _uid = 'ana'")
    check("a made account is active, a User, has the name from OCS and no email", made == [("ana on OCS", "User", 1, "?")], made)
    check("the account of a teacher on OCS is saved as a User too", visit(11, "ocs_teacher", "Teacher") and rows("SELECT _role FROM users WHERE _uid = 'ocs_teacher'") == [("User",)])
    with app.app_context():
        check("nobody can sign in to a made account with a password that is written anywhere",
              not any(User.query.filter_by(_uid="ana").first().is_password(word) for word in (app.config["DEFAULT_PASSWORD"], "", "ana")))

    # ---- Who counts as the same person
    ana = visit(10, "ana")
    check("the same id and user ID come back to the same account", visit(10, "ana") == ana)
    check("capitals and spaces around the user ID don't matter", visit(10, "  ANA ") == visit(10, "Ana") == ana)
    renamed, registered, moved = visit(10, "ana.new"), visit(99, "ana"), visit(3, "ana")
    check("somebody with that id and another user ID (renamed) is somebody new", renamed[2] != ana[2] and renamed[0] == "ana.new", renamed)
    check("so is somebody with that user ID and another id (registered again)", registered[2] not in (ana[2], renamed[2]) and registered[:2] == ("ana-ocs", True), registered)
    check("and an id that belonged to somebody else (moved in a restore)", moved[2] not in (ana[2], registered[2], visit(3, "sam")[2]), moved)
    with app.app_context():
        last = OcsLink.last_seen(" Ana")
        check("last_seen gives whoever used a user ID last", last is not None and last.ocs_id in (3, 99, 10) and last.seen_at == max(l.seen_at for l in OcsLink.query.filter_by(uid_key="ana")))
        check("and nobody for a user ID nobody used", OcsLink.last_seen("nobody") is None)

    # ---- User IDs that can't be one here
    for number, (uid, wanted) in enumerate((("old/uid?", "old-uid-"), ("a\\b#c%d", "a-b-c-d"), ("new\nline", "new-line"), ("..", "ocs-user"), (".", "ocs-user-ocs"), ("///", "---"), ("名前", "名前"), ("x" * 255, "x" * 200)), 200):
        check(f"{uid[:12]!r} becomes {wanted[:12]!r}", visit(number, uid)[0] == wanted, visit(number, uid)[0][:40])
    check("a taken long one still fits", len(visit(299, "x" * 255)[0]) <= 255 and visit(299, "x" * 255)[0].endswith("-ocs"))

    # A database that takes José and jose for the same, like MySQL
    def plain(uid):
        return "".join(letter for letter in unicodedata.normalize("NFKD", uid) if not unicodedata.combining(letter)).lower()
    column = User.__table__.c._uid.type
    app, db = open_database(os.path.join(tmp, "accents.db"), create=False)
    with app.app_context():
        @event.listens_for(db.engine, "connect")
        def like_mysql(connection, _):
            connection.create_collation("no_accents", lambda a, b: (plain(a) > plain(b)) - (plain(a) < plain(b)))
        column.collation = "no_accents"
        db.create_all()
        column.collation = None
    add("jose")
    try:
        account = visit(1, "José")
        check("where the database takes two letters for the same, the person still gets in, with their own account", account[0] == "José-ocs", account)
    except Exception as error:
        check("where the database takes two letters for the same, the person still gets in, with their own account", False, type(error).__name__)
    with app.app_context():
        done = import_links([{"ocs_id": 5, "ocs_uid": "x", "name": "x", "role": "User", "uid": "josé"}])
        check("and an import doesn't link a person to an account that only looks alike", done["failed"] == 1 and OcsLink.query.filter_by(ocs_id=5).count() == 0, done)

    # ---- First visits at the same moment
    for count in (2, 12):
        path = os.path.join(tmp, f"threads{count}.db")
        app, db = open_database(path)
        add("many")
        together, found = threading.Barrier(count), []

        def first_visit():
            together.wait()
            try:
                found.append(visit(7, "many"))
            except Exception as error:
                found.append(repr(error)[:90])
        threads = [threading.Thread(target=first_visit) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        check(f"{count} first visits at once make one account, and everybody gets it", len(found) == count and len(set(found)) == 1
              and rows("SELECT COUNT(*) FROM users") == [(2,)] and rows("SELECT COUNT(*) FROM ocs_links") == [(1,)], found)
    path = os.path.join(tmp, "processes.db")
    app, db = open_database(path)
    children = [start_child(what="visit", db=path, person=[7, "many", "Many", "User"], at=time.time() + 12) for _ in range(2)]
    said = [process.communicate(timeout=110)[0] for process in children]
    check("two servers at once make one account too", all("ACCOUNT many\n" in text_ for text_ in said) and rows("SELECT _uid FROM users") == [("many",)], [t[-200:] for t in said])

    # ---- The role is never saved
    app, db = open_database(os.path.join(tmp, "roles.db"))
    visit(1, "tess", "Teacher")
    with app.test_request_context("/"):
        user = link_for(person(1, "tess", "Teacher")).user
        user.ocs_role = "Teacher"
        check("the role from OCS counts while the request lasts", user.role == "Teacher" and user.is_teacher() and user.is_staff() and not user.is_admin())
        user.name = "Tess New"
        db.session.commit()
        user.update({"name": "Tess Newer", "school": "Somewhere"})
        db.session.commit()
        link_for(person(1, "tess", "Guest"))
        db.session.commit()
        saved = db.session.execute(text("SELECT _role, _name FROM users WHERE _uid = 'tess'")).fetchall()
        check("and whatever is saved during it, the database keeps User", [tuple(row) for row in saved] == [("User", "Tess Newer")], saved)
    with app.app_context():
        check("the next request starts without it", User.query.filter_by(_uid="tess").first().role == "User")
        check("the link remembers the role of the last visit", OcsLink.query.one().role == "Guest")

    # ---- A joined user ID is nobody else's
    app, db = open_database(os.path.join(tmp, "kept.db"))
    for uid, role in (("boss", "Admin"), ("sam", "User"), ("ana", "User")):
        add(uid, role)
    with app.app_context():
        db.session.add(OcsJoinedUid("ana-ocs", User.query.filter_by(_uid="ana").first()))
        db.session.commit()
    boss, sam = client_for("boss"), client_for("sam")

    def refused(label, r, status=400):
        check(f"a kept user ID can't be taken by {label}: {status}", r.status_code == status and KEPT in r.get_data(as_text=True), f"{r.status_code} {r.get_data(as_text=True)[:140]}")
    for uid in ("ana-ocs", "ANA-ocs", " Ana-OCS "):
        refused(f"signing up as {uid!r}", app.test_client().post("/api/user", json={"name": "Some Name", "uid": uid, "password": PASSWORD}))
    refused("a guest", app.test_client().post("/api/user/guest", json={"uid": "ana-ocs", "password": PASSWORD}))
    refused("an account that staff make", boss.post("/api/user/admin-create", json={"name": "Some Name", "uid": "ana-ocs", "password": PASSWORD, "accountType": "mentor"}))
    refused("changing one's own", sam.put("/api/user", json={"uid": "ana-ocs"}))
    password_before = rows("SELECT _password, token_version, _name FROM users WHERE _uid = 'sam'")
    sam.put("/api/user", json={"uid": "ana-ocs", "password": "Bb2@OtherPass", "name": "Changed"})
    check("and nothing else in that change is saved", rows("SELECT _password, token_version, _name FROM users WHERE _uid = 'sam'") == password_before)
    done = boss.post("/api/export/import/users", json={"users": [{"uid": "ana-ocs", "name": "Taker", "password": PASSWORD}, {"uid": "fine", "name": "Fine", "password": PASSWORD}]}).get_json()
    check("nor by an import, which still brings in the others", done.get("users", {}).get("failed") == 1 and done["users"]["imported"] == 1, done)
    check("somebody from OCS with that user ID gets another one", visit(50, "ana-ocs")[:2] == ("ana-ocs-ocs", True), visit(50, "ana-ocs"))
    with app.app_context():
        user = User(name="Late", uid="late", password=PASSWORD)
        db.session.execute(text("INSERT INTO ocs_joined_uids (uid, key_hash, joined_at) VALUES ('late', :h, '2026-12-26 00:00:00')"), {"h": OcsJoinedUid.hash_of("late")})
        db.session.add(user)
        try:
            db.session.commit()
            check("one that is joined while somebody signs up is refused when it is saved", False)
        except Exception as error:
            check("one that is joined while somebody signs up is refused when it is saved", type(error).__name__ == "ReservedUidError", type(error).__name__)
        db.session.rollback()
    check("nobody has it", rows("SELECT COUNT(*) FROM users WHERE lower(trim(_uid)) IN ('ana-ocs', 'late')") == [(0,)])

    # ---- GitHub knows people by their OCS user ID
    import api.analytics as analytics
    asked = []
    with app.app_context():
        user = link_for(person(70, "sam")).user
        # Past the rule that it never gets a password, only to have somebody signed in the old way here.
        db.session.execute(text("UPDATE users SET _password = (SELECT _password FROM users WHERE _uid = 'sam') WHERE id = :i"), {"i": user.id})
        db.session.commit()
    sam_ocs = client_for("sam-ocs")
    names = [name for name in vars(analytics.GitHubUser) if name == "get" or name.startswith("get_")] + ["get_issue_comment_stats"]
    with patch.multiple(analytics.GitHubUser, create=True, **{name: lambda _self, uid, *_: asked.append(uid) or ({}, 200) for name in names}):
        for client, suffixes in ((sam_ocs, [f"github/user{part}" for part in ("", "/profile_links", "/commits", "/prs", "/issues", "/issue_comments", "/received_issue_comments")]),
                                 (boss, ["commits/sam-ocs", "issues/sam-ocs"]), (sam, ["github/user"])):
            for suffix in suffixes:
                client.get(f"/api/analytics/{suffix}", json={})
    check("GitHub is always asked about the OCS user ID, and somebody without a link about the one here", asked == ["sam"] * 10, asked)

    # ---- Backup and restore
    visit(60, "Zoe", "Teacher")
    with app.app_context():
        db.session.add(OcsJoinedUid("zoe-ocs", None))
        db.session.commit()
    names = ("ocs_links", "ocs_joined_uids")
    paged = {name: boss.get(f"/api/export/{name}").get_json()[name] for name in names}
    everything = boss.get("/api/export/all").get_json()
    counts = boss.get("/api/export/counts").get_json()["counts"]
    check("export all, the paged exports and the counts carry both tables", all(everything[name] == paged[name] and counts[name] == len(paged[name]) for name in names)
          and [len(paged[name]) for name in names] == [3, 2], {name: len(paged[name]) for name in names})
    check("without an email or a password", "email" not in json.dumps(paged) and "pbkdf2" not in json.dumps(paged))
    for name in names:
        for who, client, status in (("a visitor", app.test_client(), 401), ("a learner", sam, 403)):
            check(f"{who} can't export or import {name}: {status}", client.get(f"/api/export/{name}").status_code == status and client.post(f"/api/export/import/{name}", json={name: []}).status_code == status)

    def script(name):
        spec = importlib.util.spec_from_file_location(name.replace("-", "_"), os.path.join(REPO, "scripts", f"{name}.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    pull, push = script("db_migrate-prod2sqlite"), script("db_restore-sqlite2prod")
    order = list(push.IMPORT_ENDPOINTS)
    check("both db scripts carry them, after the users and in order", all(name in pull.EXPORT_ENDPOINTS and name in pull.PAGINATED_TYPES and name in push.LARGE_DATA_TYPES for name in names)
          and order.index("users") < order.index("ocs_links") < order.index("ocs_joined_uids"), order)
    with open(os.devnull, "w") as quiet, redirect_stdout(quiet):
        local, error = push.read_local_data_from_db()
    check("the restore script reads them from the database", error is None and all(local[name] == paged[name] for name in names), error)
    asked = {}
    pull.fetch_remote_counts = push.fetch_remote_counts = lambda _cookies: (dict(counts), None)
    pull.report_reconciliation = push.report_reconciliation = lambda source, target, *_: asked.update(source=source, target=target) or True
    pull.verify_pull({}, 0), push.verify_push({})
    check("and counts them when it compares", asked["source"]["ocs_links"] == asked["target"]["ocs_links"] == 3 and asked["source"]["ocs_joined_uids"] == 2)

    changed = [dict(row, name="Somebody Else", role="Guest", uid="ana") for row in paged["ocs_links"]]
    r = boss.post("/api/export/import", json={"ocs_links": changed, "ocs_joined_uids": paged["ocs_joined_uids"]}).get_json()["results"]
    check("importing never changes a link that is there", r["ocs_links"]["skipped"] == 3 and r["ocs_joined_uids"]["skipped"] == 2 and boss.get("/api/export/ocs_links").get_json()["ocs_links"] == paged["ocs_links"], r["ocs_links"])
    r = boss.post("/api/export/import/ocs_links", json={"ocs_links": [dict(paged["ocs_links"][0], ocs_id=777)]}).get_json()["ocs_links"]
    check("nor gives an account that has a person to another one", (r["imported"], r["failed"]) == (0, 1), r)
    for label, bad in (("no id", {"ocs_id": None}), ("an id that is true", {"ocs_id": True}), ("no user ID", {"ocs_uid": ""}), ("a user ID that is a list", {"ocs_uid": ["x"]}),
                       ("the role Admin", {"role": "Admin"}), ("an account nobody has", {"uid": "nobody", "ocs_id": 5}), ("a row that isn't one", None)):
        with app.app_context():
            r = import_links([5 if bad is None else {**paged["ocs_links"][0], "ocs_id": 778, "uid": "sam", **bad}])
        check(f"a link with {label} is refused", (r["imported"], r["failed"]) == (0, 1), r)

    users = everything["users"]
    for way in ("in one go", "with the db scripts' own steps"):
        app, db = open_database(os.path.join(tmp, f"restored-{way[:6].strip()}.db"))
        add("filler", "Admin")  # other numeric ids than before
        if way == "in one go":
            admin = client_for("filler")
            r = admin.post("/api/export/import", json={"users": users, **paged}).get_json()["results"]
            check("importing everything into an empty database brings both tables in", (r["ocs_links"]["imported"], r["ocs_joined_uids"]["imported"]) == (3, 2), r)
        else:
            with app.app_context(), open(os.devnull, "w") as quiet, redirect_stdout(quiet):
                pull.load_all({"users": users, **paged})
        with app.app_context():
            check(f"restored {way}: what is exported is what went in", {"ocs_links": export_links(), "ocs_joined_uids": export_joined_uids()} == paged)
            check("the joined user ID is still that person's", joined_uids(User.query.filter_by(_uid="ana").first()) == ["ana-ocs"])
        total = rows("SELECT COUNT(*) FROM users")
        check("the person comes back to their own account", visit(60, "zoe", "Teacher")[0] == "Zoe" and rows("SELECT COUNT(*) FROM users") == total)
        refused("signing up after the restore", app.test_client().post("/api/user", json={"name": "Some Name", "uid": "Ana-ocs", "password": PASSWORD}))

    # ---- Upgrading a database from before this
    path, backups = os.path.join(tmp, "old.db"), os.path.join(tmp, "backups")
    app, db = open_database(path)
    for uid in ("one", "two", "three"):
        add(uid)
    with sqlite3.connect(path) as old:
        old.execute("DROP TABLE ocs_links")
        old.execute("DROP TABLE ocs_joined_uids")
        old.execute("DROP TRIGGER ocs_links_gone")
        old.execute("DROP TRIGGER ocs_joined_uids_gone")
        users_before = old.execute("SELECT * FROM users ORDER BY id").fetchall()
        tables_before = {name for (name,) in old.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}

    def upgrade(*args):
        process = start_child(what="upgrade", db=path, backups=backups, args=list(args))
        return process.communicate(timeout=110)[0], process.returncode
    said, code = upgrade("--check")
    check("db_upgrade.py --check says that both tables would be made in place", code == 2 and "ocs_joined_uids, ocs_links" in said, said[-300:])
    said, code = upgrade()
    with sqlite3.connect(path) as new:
        check("db_upgrade.py makes them and keeps every row", code == 0 and new.execute("SELECT * FROM users ORDER BY id").fetchall() == users_before
              and {name for (name,) in new.execute("SELECT name FROM sqlite_master WHERE type = 'table'")} == tables_before | set(names) and "kept their rows" in said, said[-300:])
    copy = os.path.join(backups, os.listdir(backups)[0]) if os.path.isdir(backups) else ""
    check("it names the copy to go back to", bool(copy) and copy in said, said[-300:])
    with sqlite3.connect(copy) as back:
        check("and that copy is the database as it was", back.execute("SELECT * FROM users ORDER BY id").fetchall() == users_before
              and {name for (name,) in back.execute("SELECT name FROM sqlite_master WHERE type = 'table'")} == tables_before)
    app, db = open_database(path, create=False)
    check("people can come in after it", visit(1, "one")[:2] == ("one-ocs", True))

    # ---- Going back to the version before this, and forward again. That version knows nothing of the new tables, so deleting
    # an account there leaves them alone, and SQLite gives the number of the last account to the next one.
    visit(2, "leaver", "Teacher"), visit(3, "stays")
    leaver = rows("SELECT id FROM users WHERE _uid = 'leaver'")[0][0]
    stays = rows("SELECT id FROM users WHERE _uid = 'stays'")[0][0]
    with sqlite3.connect(path) as old:
        old.execute("INSERT INTO vr_classes (id, uuid, name, owner_id, created_at) VALUES (1, 'u-1', 'Period 1', ?, '2026-12-26 00:00:00')", (stays,))
        old.execute("INSERT INTO vr_class_teachers (class_id, user_id, added_by, added_at) VALUES (1, ?, ?, '2026-12-26 00:00:00')", (leaver, stays))
        old.execute("INSERT INTO vr_class_open_places (class_id, ocs_uid, uid_key, key_hash, name, added_by, added_at) VALUES (1, 'x', 'x', 'h', 'X', ?, '2026-12-26 00:00:00')", (leaver,))
        old.execute("INSERT INTO ocs_joined_uids (uid, key_hash, user_id, joined_at) VALUES ('leaver-ocs', ?, ?, '2026-12-26 00:00:00')", (OcsJoinedUid.hash_of("leaver-ocs"), leaver))
        last = old.execute("SELECT MAX(id) FROM users").fetchone()[0]
        for number in {leaver, stays, last}:
            old.execute("DELETE FROM users WHERE id = ?", (number,))
        columns = [column[1] for column in old.execute("PRAGMA table_info(users)") if column[1] not in ("id", "_uid", "_name")]
        old.execute(f"INSERT INTO users (id, _uid, _name, {', '.join(columns)}) SELECT ?, 'vera', 'Vera', {', '.join(columns)} FROM users WHERE _uid = 'one'", (stays,))
    app, db = open_database(path, create=False)
    back = visit(3, "stays")
    check("somebody whose account was deleted there is somebody new, and never whoever got its number", back[0] == "stays" and rows("SELECT _name FROM users WHERE id = :i", i=back[2]) == [("stays on OCS",)]
          and back[2] != stays, back)
    check("   also a teacher", visit(2, "leaver", "Teacher")[0] == "leaver")
    check("nothing in the new tables points at an account that is gone", rows("SELECT user_id FROM vr_class_teachers") == [] and rows("SELECT added_by FROM vr_class_open_places") == [(None,)]
          and rows("SELECT user_id FROM ocs_joined_uids") == [(None,)] and rows("SELECT COUNT(*) FROM ocs_links WHERE user_id NOT IN (SELECT id FROM users)") == [(0,)])
    with app.app_context():
        db.session.execute(text("DROP TRIGGER IF EXISTS ocs_links_gone"))
        db.session.execute(text("DELETE FROM users WHERE id = :i"), {"i": back[2]})
        db.session.commit()
    check("and a link to nobody, however it came about, is made new", visit(3, "stays")[0] == "stays")

    # ---- What the log says on the real server
    process = subprocess.run([sys.executable, "-W", "ignore", "-c", "import main, logging; print(main.app.logger.isEnabledFor(logging.INFO))"], cwd=REPO, capture_output=True, text=True,
                             env={**os.environ, "IS_PRODUCTION": "true", "SECRET_KEY": "x" * 40, "DEFAULT_PASSWORD": PASSWORD})
    check("who added or made what is written to the log there too", process.stdout.strip().endswith("True"), process.stdout[-100:] + process.stderr[-200:])

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)
    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    if os.environ.get("VERIFY_OCS_ACCOUNTS"):
        sys.exit(child(json.loads(os.environ["VERIFY_OCS_ACCOUNTS"])))
    main()
