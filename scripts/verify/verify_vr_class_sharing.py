#!/usr/bin/env python3
"""Verify what OCS VR classes got with OCS accounts (api/vr_class_api.py, model/vr_assignment.py, model/vr_class_people.py):
several teachers in a class and what only its owner may do, who may read a learner's progress, OCS groups, learners added
by OCS user ID, the places kept for people who haven't been here, that nothing is said about an account that only has the
same user ID, backup and restore, and that a database from before this is upgraded in place with every row.

Runs the real app against a throwaway SQLite database with the network blocked, and checksums the
real dev DB before and after to prove it was never touched.

Usage:  python scripts/verify/verify_vr_class_sharing.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, io, logging, os, secrets, socket, sys, tempfile, warnings
from contextlib import redirect_stdout

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "scripts"))
os.environ.setdefault("SECRET_KEY", "verify-vr-class-sharing")
warnings.filterwarnings("ignore")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Aa1!" + secrets.token_urlsafe(16)  # new every run; the accounts live only in a throwaway database
SWITCH = "build_network.switch"
PEOPLE = (("zz_admin", "Admin"), ("zz_owner", "Teacher"), ("zz_second", "Teacher"), ("zz_other", "Teacher"), ("zz_nolink", "Teacher"),
          ("zz_ada", "User"), ("zz_bo", "User"), ("zz_cy", "User"), ("zz_dee", "User"))
# The accounts that belong to somebody on OCS: OCS id, OCS user ID, role there
LINKED = {"zz_owner": (1, "Owner", "Teacher"), "zz_second": (2, "Second/T", "Teacher"), "zz_other": (3, "Other", "Teacher"), "zz_bo": (4, "BoOnOcs", "User")}
ASK = "Ask them to open the hub once."
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        _failures.append(label)


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def said(r):
    return f"{r.status_code} {r.get_data(as_text=True)[:300]}"


def body_of(r):
    return r.get_json(silent=True) or {}


def main():
    real_before = sha256(REAL_DB) if os.path.exists(REAL_DB) else None

    def no_network(*_args, **_kwargs):
        raise OSError("network blocked by verify_vr_class_sharing.py")
    socket.socket.connect = no_network

    import __init__ as pkg
    from sqlalchemy import create_engine, event, text
    app, db = pkg.app, pkg.db

    def new_database(name):
        with app.app_context():
            db.session.remove()
            path = os.path.join(tempfile.mkdtemp(prefix="vr-class-sharing-"), name)
            db.engines[None] = create_engine(f"sqlite:///{path}")
            return path

    new_database("first.db")
    import main  # noqa: F401  registers every model and blueprint
    from model import vr_assignment
    from model.ocs_link import OcsLink, OcsPerson, link_for
    from model.user import User
    from model.vr_class_people import claim_open_places
    from model.vr_assignment import VRClass, VRClassLearner, export_assignments, export_classes, import_assignments, import_classes
    app.config["TESTING"] = True
    app.config["PROPAGATE_EXCEPTIONS"] = False

    log = []

    class Keep(logging.Handler):
        def emit(self, record):
            if "AUDIT" in record.getMessage():
                log.append(record.getMessage())
    app.logger.setLevel(logging.INFO)
    app.logger.handlers = [Keep()]
    app.logger.propagate = False

    def account(uid):
        return User.query.filter_by(_uid=uid).first()

    def make_people(people=PEOPLE):
        with app.app_context():
            db.create_all()
            for uid, role in people:
                user = User(name=f"Name {uid}", uid=uid, password=PASSWORD, role=role)
                user.email = f"{uid}@example.invalid"
                db.session.add(user)
                db.session.commit()
                user.activate()
                if uid in LINKED:
                    number, ocs_uid, ocs_role = LINKED[uid]
                    db.session.add(OcsLink(OcsPerson(number, ocs_uid, f"Name {uid}", ocs_role), user, made=False))
                    db.session.commit()

    def client_for(uid):
        client = app.test_client()
        status = client.post("/api/authenticate", json={"uid": uid, "password": PASSWORD}).status_code
        assert status == 200, f"could not sign in as {uid}: {status}"
        return client

    def visit(number, uid, name, role="User"):
        """This person opens the hub, as api/ocs_identity.py does it. Returns the user ID they get here."""
        with app.app_context():
            link = link_for(OcsPerson(number, uid, name, role), claim_open_places)
            return link.user.uid

    make_people()
    admin, owner, second, other, nolink, ada = (client_for(uid) for uid in ("zz_admin", "zz_owner", "zz_second", "zz_other", "zz_nolink", "zz_ada"))
    owner_line = {"uid": "zz_owner", "name": "Name zz_owner", "ocs_uid": "Owner"}

    # ---- The OCS group a class came from
    r = owner.post("/api/vr/classes", json={"name": "Period 1", "group": {"id": 2 ** 63 - 1, "name": "  CSP   Period 1 "}})
    made = body_of(r).get("class", {})
    room = made.get("id")
    url = f"/api/vr/classes/{room}"
    check("a class keeps the OCS group it is made from, up to the largest id", r.status_code == 201 and made.get("group") == {"id": 2 ** 63 - 1, "name": "CSP Period 1"}, said(r))
    check("a class answers with the owner's OCS user ID, no other teachers and no open places", made.get("owner") == owner_line
          and made.get("teachers") == [] and made.get("open_places") == [], said(r))
    r = owner.put(url, json={"group": {"id": 7, "name": "Group 7"}})
    check("PUT with only a group leaves the name", r.status_code == 200 and body_of(r)["class"].get("group") == {"id": 7, "name": "Group 7"}
          and body_of(r)["class"]["name"] == "Period 1", said(r))
    r = owner.put(url, json={"name": "Period 2"})
    check("PUT with only a name leaves the group", r.status_code == 200 and body_of(r)["class"].get("group") == {"id": 7, "name": "Group 7"}
          and body_of(r)["class"]["name"] == "Period 2", said(r))
    r = owner.put(url, json={"name": "Period 3", "group": None})
    check("null clears the group, and a name can go with it", body_of(r).get("class", {}).get("group", 0) is None and body_of(r)["class"]["name"] == "Period 3", said(r))
    owner.put(url, json={"name": "Period 1", "group": {"id": 7, "name": "Group 7"}})
    check("PUT with neither is a 400", owner.put(url, json={}).status_code == 400)
    for label, group in (("an id of 0", {"id": 0, "name": "G"}), ("an id that is too large", {"id": 2 ** 63, "name": "G"}), ("an id of true", {"id": True, "name": "G"}),
                         ("an id that is text", {"id": "7", "name": "G"}), ("an id with a fraction", {"id": 7.5, "name": "G"}), ("no id", {"name": "G"}), ("no name", {"id": 7}),
                         ("a blank name", {"id": 7, "name": "  "}), ("a name of 81 characters", {"id": 7, "name": "a" * 81}), ("a name with half an emoji", {"id": 7, "name": "a\ud800"}),
                         ("a name that is a number", {"id": 7, "name": 7}), ("text", "Group 7"), ("a list", [7, "G"])):
        tries = [owner.put(url, json={"name": "Taken", "group": group}), owner.post("/api/vr/classes", json={"name": "Taken", "group": group})]
        check(f"a group that is or has {label}: 400 with a reason", all(r.status_code == 400 and "group" in r.get_json()["message"] for r in tries), said(tries[0]))
    check("none of those changed or made anything", [(c["name"], c.get("group")) for c in owner.get("/api/vr/classes").get_json()["classes"]] == [("Period 1", {"id": 7, "name": "Group 7"})])

    # ---- A second teacher
    owner.post(f"{url}/learners", json={"uids": ["zz_ada", "zz_bo"]})
    other_room = body_of(other.post("/api/vr/classes", json={"name": "Other's"}))["class"]["id"]
    other.post(f"/api/vr/classes/{other_room}/learners", json={"uids": ["zz_cy"]})
    check("before they are added, the class is a 404 to them", second.get(url).status_code == 404)
    r = second.post(f"{url}/teachers", json={"uid": "Second/T"})
    check("a teacher can't add themself to a class: the same 404 as for a class that doesn't exist", r.status_code == 404
          and body_of(r) == body_of(second.post("/api/vr/classes/9999/teachers", json={"uid": "Second/T"})) == {"message": "No class with that id"}, said(r))
    unknown, unlinked = (owner.post(f"{url}/teachers", json={"uid": uid}) for uid in ("nobody_here", "zz_nolink"))
    check("somebody who hasn't been here: 404 that says to open the hub once", unknown.status_code == 404 and body_of(unknown).get("message") == ASK, said(unknown))
    check("and an account that only has the same user ID gets the same answer", unlinked.status_code == 404 and body_of(unlinked) == body_of(unknown), said(unlinked))
    r = owner.post(f"{url}/teachers", json={"uid": "BoOnOcs"})
    check("somebody who isn't a teacher: 400 with a reason", r.status_code == 400 and "teacher" in r.get_json()["message"], said(r))
    for label, uid in (("missing", None), ("blank", "  "), ("a number", 5), ("half an emoji", "\ud800"), ("256 characters", "a" * 256)):
        check(f"a teacher's uid that is {label}: 400", owner.post(f"{url}/teachers", json={"uid": uid}).status_code == 400)
    for uid in ("Owner", "owner "):
        r = owner.post(f"{url}/teachers", json={"uid": uid})
        check(f"adding the owner as {uid!r}: 200, and nothing changes", r.status_code == 200 and body_of(r).get("teachers") == [], said(r))
    log.clear()
    r = owner.post(f"{url}/teachers", json={"uid": " second/t"})
    check("a teacher is added by their OCS user ID, whatever its capitals", r.status_code == 200 and body_of(r).get("teachers") == [{"uid": "Second/T", "name": "Name zz_second"}], said(r))
    check("the log says who added them", log == [f"AUDIT teacher uid='zz_second' added to class {room} by uid='zz_owner'"], log)
    r = owner.post(f"{url}/teachers", json={"uid": "Second/T"})
    check("adding them again: 200, and nothing changes", r.status_code == 200 and body_of(r).get("teachers") == [{"uid": "Second/T", "name": "Name zz_second"}] and len(log) == 1, said(r))
    lines = body_of(second.get("/api/vr/classes"))["classes"]
    check("the class is in their list, with its owner, group and teachers", lines == [{"id": room, "name": "Period 1", "owner": owner_line,
          "teachers": [{"uid": "Second/T", "name": "Name zz_second"}], "group": {"id": 7, "name": "Group 7"}, "learners": 2, "assignments": 0}], lines)

    def as_owner(client):
        """What the owner can do and every teacher of the class can too. Returns the statuses, all fine when it is allowed."""
        work = body_of(client.post(f"{url}/assignments", json={"mission_id": SWITCH})).get("assignment", {}).get("id", 9999)
        answers = [client.get(url), client.put(url, json={"name": "Period 1"}), client.post(f"{url}/learners", json={"uids": ["zz_dee"]}),
                   client.put(f"/api/vr/assignments/{work}", json={"note": "x"}), client.get(f"{url}/results"), client.get("/api/learners/zz_ada/progress"),
                   client.put(f"{url}/learners/zz_dee", json={"new": False}), client.delete(f"{url}/learners/zz_dee"), client.delete(f"/api/vr/assignments/{work}")]
        return [r.status_code for r in answers]
    check("they can do what the owner can: read, rename, add, assign, results, progress, confirm, take out", as_owner(second) == [200] * 9, as_owner(second))
    r = second.post(f"{url}/teachers", json={"uid": "Other"})
    check("a co-teacher can't add a teacher: 403 with a reason", r.status_code == 403 and "owner" in body_of(r).get("message", ""), said(r))
    r = second.delete(url)
    check("a co-teacher can't delete the class: 403 with a reason", r.status_code == 403 and "owner" in body_of(r).get("message", ""), said(r))
    r = admin.post(f"{url}/teachers", json={"uid": "Other"})
    check("an admin can add a teacher", r.status_code == 200 and len(body_of(r).get("teachers", [])) == 2, said(r))
    r = second.delete(f"{url}/teachers/Other")
    check("a co-teacher can't take another teacher out: 403", r.status_code == 403 and "owner" in body_of(r).get("message", ""), said(r))
    check("and the class still has everybody", [t["uid"] for t in body_of(owner.get(url))["class"].get("teachers", [])] == ["Other", "Second/T"])
    r = other.delete(f"{url}/teachers/other")
    check("a co-teacher can take themself out", r.status_code == 200 and other.get(url).status_code == 404 and owner.get(url).status_code == 200, said(r))
    r = owner.delete(f"{url}/teachers/Other")
    check("taking out somebody who isn't in it: 404", r.status_code == 404 and "Other" in body_of(r).get("message", ""), said(r))
    check("the owner can't be taken out", owner.delete(f"{url}/teachers/Owner").status_code == 404 and owner.get(url).status_code == 200)

    # ---- Who reads a learner's progress
    def progress(client, uid):
        return client.get(f"/api/learners/{uid}/progress")
    check("a teacher reads the progress of a learner in their class", progress(owner, "zz_ada").status_code == 200)
    r, nobody = progress(other, "zz_ada"), progress(other, "nobody_here")
    check("a teacher can't read another teacher's learner: 404", r.status_code == 404 and "Name zz_ada" not in r.get_data(as_text=True), said(r))
    check("and it is word for word the answer for an account that doesn't exist", nobody.status_code == 404 and body_of(r) == body_of(nobody), f"{said(r)} / {said(nobody)}")
    check("nor another teacher's or an admin's own progress", [progress(other, uid).status_code for uid in ("zz_owner", "zz_admin")] == [404, 404])
    check("everybody reads their own", [progress(c, uid).status_code for c, uid in ((ada, "zz_ada"), (other, "zz_other"), (admin, "zz_admin"))] == [200] * 3)
    check("an admin reads anyone's, and gets a 404 for nobody", [progress(admin, uid).status_code for uid in ("zz_ada", "zz_cy", "zz_nolink", "nobody_here")] == [200, 200, 200, 404])
    check("a learner asking about somebody else is a 403, whether they exist or not", [progress(ada, uid).status_code for uid in ("zz_bo", "nobody_here")] == [403, 403])
    r = owner.delete(f"{url}/teachers/Second%2FT")
    check("the owner takes the second teacher out", r.status_code == 200 and "Second/T" in body_of(r).get("message", ""), said(r))
    check("who has lost the class, its assignments, its results and its learners' progress at once", as_owner(second) == [404] * 9
          and body_of(second.get("/api/vr/classes")) == {"classes": []}, as_owner(second))
    spare = body_of(owner.post("/api/vr/classes", json={"name": "Spare"}))["class"]["id"]
    owner.post(f"/api/vr/classes/{spare}/learners", json={"uids": ["zz_dee"]})
    seen = progress(owner, "zz_dee").status_code
    owner.delete(f"/api/vr/classes/{spare}")
    check("deleting a class ends reading the progress of its learners", (seen, progress(owner, "zz_dee").status_code) == (200, 404))
    with app.app_context():
        account("zz_dee").activate()
        db.session.add(OcsLink(OcsPerson(5, "DeeOnOcs", "Dee", "Teacher"), account("zz_dee"), made=False))
        db.session.commit()
    dee = client_for("zz_dee")
    owner.post(f"{url}/teachers", json={"uid": "DeeOnOcs"})
    check("somebody whose OCS role is Teacher can be added, and their account's own role still decides when they sign in to it",
          [t["uid"] for t in body_of(owner.get(url))["class"].get("teachers", [])] == ["DeeOnOcs"]
          and (dee.get(url).status_code, progress(dee, "zz_ada").status_code) == (403, 403))
    r = owner.post(f"{url}/learners", json={"uids": ["zz_dee"]})
    check("somebody who is a teacher on OCS can't be a learner", body_of(r).get("added") == [] and "teacher" in body_of(r)["refused"][0]["reason"], said(r))
    owner.delete(f"{url}/teachers/DeeOnOcs")

    # ---- Learners by their OCS user ID
    log.clear()
    r = owner.post(f"{url}/learners", json={"ocs_people": [{"uid": "zz_cy", "name": "Somebody Else"}, {"uid": "Nobody.Here", "name": "New  Person"}]})
    check("people nobody here is linked to get an open place, also when an account has the same user ID", r.status_code == 200
          and body_of(r) == {"added": [], "already": [], "refused": [], "open": ["zz_cy", "Nobody.Here"]}, said(r))
    check("the log says who added them", log == [f"AUDIT open place for ocs_uid={uid!r} added to class {room} by uid='zz_owner'" for uid in ("zz_cy", "Nobody.Here")], log)
    now_has = body_of(owner.get(url))["class"]
    places = now_has.get("open_places", [])
    check("the class shows them by the name that was typed, and nothing of the account", [(p["ocs_uid"], p["name"]) for p in places] == [("Nobody.Here", "New Person"), ("zz_cy", "Somebody Else")]
          and all(set(p) == {"id", "ocs_uid", "name", "added_at"} for p in places) and "Name zz_cy" not in str(now_has), places)
    check("no account is made, and the one with the same user ID isn't in the class", [line["uid"] for line in now_has["learners"]] == ["zz_ada", "zz_bo"], now_has["learners"])
    check("an open place has no progress to read, whoever has that user ID", [body_of(progress(owner, uid)) for uid in ("zz_cy", "Nobody.Here")] == [body_of(nobody)] * 2)
    check("nor any row in the results", [row["uid"] for row in body_of(owner.get(f"{url}/results"))["rows"]] == ["zz_ada", "zz_bo"])
    r = owner.post(f"{url}/learners", json={"ocs_people": [{"uid": " NOBODY.here ", "name": "Again"}]})
    check("adding an open place again says it is there already", body_of(r) == {"added": [], "already": [" NOBODY.here "], "refused": [], "open": []}, said(r))
    check("each learner has their OCS user ID, or null", [(line["uid"], line.get("ocs_uid", 0), line.get("new")) for line in now_has["learners"]]
          == [("zz_ada", None, False), ("zz_bo", "BoOnOcs", False)], now_has["learners"])
    owner.delete(f"{url}/learners/zz_bo")
    with app.app_context():
        db.session.add(OcsLink(OcsPerson(6, "ZZ_Ada", "Not that Ada", "User"), account("zz_cy"), made=False))  # another person, with the user ID of zz_ada
        db.session.commit()
    log.clear()
    r = owner.post(f"{url}/learners", json={"uids": ["zz_ada"], "ocs_people": [{"uid": "boonocs", "name": "Bo"}, {"uid": "zz_ada", "name": "x"}, {"uid": "DeeOnOcs", "name": "x"}]})
    check("uids and ocs_people go together, and an OCS user ID with a link means the account it is linked to", (body_of(r).get("added"), body_of(r).get("already"),
          [line["uid"] for line in body_of(r).get("refused", [])], body_of(r).get("open")) == (["boonocs", "zz_ada"], ["zz_ada"], ["DeeOnOcs"], []), said(r))
    check("the log has both by their user ID here", log == [f"AUDIT learner uid={uid!r} added to class {room} by uid='zz_owner'" for uid in ("zz_bo", "zz_cy")], log)
    owner.delete(f"{url}/learners/zz_cy")
    before = body_of(owner.get(url))
    good = {"uid": "fine", "name": "Fine"}
    for label, body in (("missing", {}), ("empty", {"ocs_people": []}), ("text", {"ocs_people": "zz_ada"}), ("a list of text", {"ocs_people": ["zz_ada"]}),
                        ("101 long", {"ocs_people": [{"uid": f"u{n}", "name": "x"} for n in range(101)]}),
                        ("101 together with uids", {"uids": [f"v{n}" for n in range(50)], "ocs_people": [{"uid": f"u{n}", "name": "x"} for n in range(51)]})):
        r = owner.post(f"{url}/learners", json=body)
        check(f"ocs_people that are {label}: 400", r.status_code == 400 and bool(r.get_json().get("message")), said(r))
    bad = [{"uid": "  ", "name": "x"}, {"uid": "a\ud800", "name": "x"}, {"uid": "a" * 256, "name": "x"}, {"uid": "a\u0000", "name": "x"}, {"uid": "\u200b", "name": "x"}, {"name": "x"}, {"uid": 5, "name": "x"}, {"uid": ["x"], "name": "x"}]
    r = owner.post(f"{url}/learners", json={"ocs_people": bad})
    check("a uid that is missing, empty, too long or no plain text is refused with a reason", r.status_code == 200 and len(body_of(r)["refused"]) == len(bad)
          and all(line["reason"] for line in body_of(r)["refused"]) and body_of(r).get("open") == [], said(r))
    check("none of those changed the class", body_of(owner.get(url)) == before)
    most = vr_assignment.LEARNERS_MAX
    try:
        vr_assignment.LEARNERS_MAX = len(before["class"]["learners"]) + 2
        r = owner.post(f"{url}/learners", json={"uids": ["zz_cy"], "ocs_people": [good]})
        check("open places count when a class is full", [line["uid"] for line in body_of(r)["refused"]] == ["zz_cy", "fine"] and "full" in body_of(r)["refused"][0]["reason"], said(r))
    finally:
        vr_assignment.LEARNERS_MAX = most
    most = vr_assignment.TEACHERS_MAX
    try:
        vr_assignment.TEACHERS_MAX = 0
        r = owner.post(f"{url}/teachers", json={"uid": "Other"})
        check("a teacher too many: 400 with a reason", r.status_code == 400 and "at most" in r.get_json()["message"], said(r))
    finally:
        vr_assignment.TEACHERS_MAX = most
    here = {p["ocs_uid"]: p["id"] for p in before["class"].get("open_places", [])}
    check("another teacher can't take out an open place", other.delete(f"{url}/open_places/{here.get('zz_cy')}").status_code == 404)
    r = other.delete(f"/api/vr/classes/{other_room}/open_places/{here.get('zz_cy')}")
    check("nor through a class of their own", r.status_code == 404 and len(body_of(owner.get(url))["class"].get("open_places", [])) == 2, said(r))
    r = owner.delete(f"{url}/open_places/{here.get('zz_cy')}")
    check("an open place can be taken out", r.status_code == 200 and [p["ocs_uid"] for p in body_of(owner.get(url))["class"].get("open_places", [])] == ["Nobody.Here"], said(r))
    check("taking it out again, or an id that is too large: 404", [owner.delete(f"{url}/open_places/{n}").status_code for n in (here.get("zz_cy"), 10 ** 20)] == [404, 404])

    # ---- The first visit of somebody with an open place
    owner.post(f"{url}/learners", json={"ocs_people": [{"uid": "zz_dee", "name": "Typed Name"}, {"uid": "t.new", "name": "T"}, {"uid": "g.new", "name": "G"}]})
    other.post(f"/api/vr/classes/{other_room}/learners", json={"ocs_people": [{"uid": "ZZ_dee", "name": "Dee"}]})
    old_room = body_of(owner.post("/api/vr/classes", json={"name": "Archived"}))["class"]["id"]
    owner.post(f"/api/vr/classes/{old_room}/learners", json={"ocs_people": [{"uid": "zz_dee", "name": "Dee"}]})
    owner.delete(f"/api/vr/classes/{old_room}")
    got = visit(50, "ZZ_Dee", "Dee From Ocs")
    lines = {line["ocs_uid"]: line for line in body_of(owner.get(url))["class"]["learners"] if line.get("ocs_uid")}
    check("on the first visit the open place becomes theirs, by a new account and the name OCS has", got == "ZZ_Dee-ocs" and lines.get("ZZ_Dee")
          == {"uid": "ZZ_Dee-ocs", "ocs_uid": "ZZ_Dee", "name": "Dee From Ocs", "active": True, "new": True}, lines)
    check("in every class that had one, and the open places are gone", [line["uid"] for line in body_of(other.get(f"/api/vr/classes/{other_room}"))["class"]["learners"]] == ["ZZ_Dee-ocs", "zz_cy"]
          and "zz_dee" not in [p["ocs_uid"] for p in body_of(owner.get(url))["class"].get("open_places", [])], body_of(other.get(f"/api/vr/classes/{other_room}")))
    with app.app_context():
        check("a deleted class is no trouble", {p.class_id for p in VRClassLearner.query.filter_by(user_id=account("ZZ_Dee-ocs").id)} == {room, other_room, old_room})
        check("the account that had that user ID is in no class because of it", VRClassLearner.query.filter_by(user_id=account("zz_dee").id).filter(VRClassLearner.class_id != spare).count() == 0)
        db.session.execute(text("INSERT INTO vr_class_open_places (class_id, ocs_uid, uid_key, key_hash, name, added_at)"
                                f" VALUES ({room}, 'zz_dee', 'zz_dee', 'made up', 'Dee', '2027-01-01 00:00:00')"))
        claim_open_places(account("ZZ_Dee-ocs").ocs_link)
        db.session.commit()
        check("somebody who is in the class already is in it once, and the open place goes", VRClassLearner.query.filter_by(user_id=account("ZZ_Dee-ocs").id, class_id=room).count() == 1
              and "zz_dee" not in [p.ocs_uid for p in db.session.get(VRClass, room).open_places])
    row = next((row for row in body_of(owner.get(f"{url}/results"))["rows"] if row["uid"] == "ZZ_Dee-ocs"), {})
    check("the results say who they are on OCS and that they are new", (row.get("ocs_uid"), row.get("new")) == ("ZZ_Dee", True), row)
    visit(51, "T.new", "Terry", "Teacher")
    visit(52, "G.new", "Gus", "Guest")
    now_has = body_of(owner.get(url))["class"]
    waiting = {p["ocs_uid"] for p in now_has.get("open_places", [])}
    check("a guest doesn't take the place, which stays open", "g.new" in waiting and "G.new" not in {line["uid"] for line in now_has["learners"]}, now_has)
    check("a place kept for somebody who turns out to be a teacher is gone, and they are no learner", "t.new" not in waiting
          and "T.new" not in {line["uid"] for line in now_has["learners"]}, now_has)
    with app.app_context():  # a place that is still there, however it came about
        db.session.execute(text("INSERT INTO vr_class_open_places (class_id, ocs_uid, uid_key, key_hash, name, added_at)"
                                f" VALUES ({room}, 't.new', 't.new', 'made up for t', 'T', '2026-01-01 00:00:00')"))
        db.session.commit()
    r = owner.post(f"{url}/teachers", json={"uid": "T.NEW"})
    now_has = body_of(owner.get(url))["class"]
    check("and adding them as a teacher of the class takes such a place away too", r.status_code == 200 and "T.new" in [t["uid"] for t in now_has["teachers"]]
          and "t.new" not in {p["ocs_uid"] for p in now_has["open_places"]}, now_has)
    owner.delete(f"{url}/teachers/T.new")
    r = owner.post(f"{url}/learners", json={"ocs_people": [{"uid": "g.new", "name": "G"}]})
    check("adding a guest says why not", [line["uid"] for line in body_of(r)["refused"]] == ["g.new"] and "guest" in body_of(r)["refused"][0]["reason"].lower(), said(r))
    visit(52, "G.new", "Gus")
    now_has = body_of(owner.get(url))["class"]
    check("once OCS says they are no guest any more, the place is theirs", [line["new"] for line in now_has["learners"] if line["uid"] == "G.new"] == [True]
          and "g.new" not in [p["ocs_uid"] for p in now_has["open_places"]], now_has)
    with app.app_context():  # as scripts/ocs_accounts.py joins somebody who has never been here
        old = User(name="Old Joan", uid="zz_joan", password=PASSWORD).create().activate()
        db.session.add(OcsLink(OcsPerson(53, "J.new", "Joan", "User"), old, made=False))
        db.session.commit()
        db.session.execute(text("UPDATE ocs_links SET seen_at = '2026-01-01 00:00:00' WHERE ocs_id = 53"))
        db.session.commit()
        db.session.execute(text("INSERT INTO vr_class_open_places (class_id, ocs_uid, uid_key, key_hash, name, added_at)"
                                f" VALUES ({room}, 'j.new', 'j.new', 'made up too', 'Joan', '2026-01-01 00:00:00')"))
        db.session.commit()
    visit(53, "J.new", "Joan")
    now_has = body_of(owner.get(url))["class"]
    check("somebody whose old account was joined to them gets their place too", "zz_joan" in [line["uid"] for line in now_has["learners"]]
          and "j.new" not in [p["ocs_uid"] for p in now_has["open_places"]], now_has)
    check("and can be taken out again", owner.delete(f"{url}/learners/zz_joan").status_code == 200)

    # ---- One OCS user ID that two people have used
    visit(61, "Lia", "Lia Real")
    visit(62, "lia ", "Not Lia", "Guest")
    r = owner.post(f"{url}/learners", json={"ocs_people": [{"uid": "lia", "name": "Lia"}]})
    lines = {line["uid"]: line for line in body_of(owner.get(url))["class"]["learners"]}
    check("a guest who came with her user ID doesn't take her place", body_of(r).get("added") == ["lia"] and "Lia" in lines and "lia-ocs" not in lines, said(r))
    check("   and the teacher is asked to confirm, because two people have used it", lines.get("Lia", {}).get("new") is True, lines.get("Lia"))
    visit(63, "Mr.P", "Mr P", "Teacher")
    visit(64, "mr.p", "Not Mr P")
    r = owner.post(f"{url}/teachers", json={"uid": "Mr.P"})
    check("a student who came with a teacher's user ID later isn't added in his place", r.status_code == 200 and "Mr P" in [t["name"] for t in body_of(r)["teachers"]], said(r))
    owner.delete(f"{url}/teachers/Mr.P")
    owner.delete(f"{url}/learners/Lia")

    r = owner.post(f"{url}/learners", json={"ocs_people": [{"uid": None, "name": "Nobody"}, {"uid": "no.name"}, {"uid": "Lia"}]})
    check("a person from the group without a user ID is refused alone, and one without a name goes by their user ID", r.status_code == 200 and body_of(r).get("open") == ["no.name"]
          and body_of(r).get("added") == ["Lia"] and [line["uid"] for line in body_of(r)["refused"]] == [None]
          and "no.name" in [p["name"] for p in body_of(owner.get(url))["class"]["open_places"]], said(r))
    owner.delete(f"{url}/learners/Lia")
    r = owner.post(f"{url}/learners", json={"ocs_people": [{"uid": 5, "name": "Five"}, {"uid": "5", "name": "Five"}]})
    check("a number and the same number as text are two people in the answer", body_of(r).get("open") == ["5"] and len(body_of(r)["refused"]) == 1, said(r))
    with app.app_context():  # an old VR guest account that was joined to a student
        guest = User(name="Old Guest", uid="zz_oldguest", password=PASSWORD, role="Guest").create().activate()
        db.session.add(OcsLink(OcsPerson(65, "og", "Og", "User"), guest, made=False))
        db.session.commit()
        db.session.execute(text("UPDATE users SET last_verified = '2026-01-01 00:00:00' WHERE _uid = 'zz_oldguest'"))
        db.session.commit()
    r = owner.post(f"{url}/learners", json={"ocs_people": [{"uid": "og", "name": "Og"}]})
    check("whether somebody is a guest is for OCS to say, once their old account is joined", body_of(r).get("added") == ["og"], said(r))
    owner.delete(f"{url}/learners/zz_oldguest")
    with app.app_context():
        db.session.execute(text("UPDATE vr_classes SET owner_id = NULL WHERE id = :i"), {"i": room})
        db.session.execute(text("INSERT INTO vr_class_teachers (class_id, user_id, added_at) SELECT :i, id, '2026-01-01 00:00:00' FROM users WHERE _uid = 'zz_other'"), {"i": room})
        db.session.commit()
    r = other.delete(url)
    check("a co-teacher of a class without an owner is told that only an Admin can delete it", r.status_code == 403 and "no owner" in body_of(r)["message"], said(r))
    with app.app_context():
        db.session.execute(text("UPDATE vr_classes SET owner_id = (SELECT id FROM users WHERE _uid = 'zz_owner') WHERE id = :i"), {"i": room})
        db.session.execute(text("DELETE FROM vr_class_teachers WHERE class_id = :i AND user_id = (SELECT id FROM users WHERE _uid = 'zz_other')"), {"i": room})
        db.session.commit()

    # ---- Confirming somebody new
    who = f"{url}/learners/ZZ_Dee-ocs"
    for label, body in (("true", {"new": True}), ("nothing", {}), ("text", {"new": "false"}), ("0", {"new": 0})):
        check(f"confirming with {label}: 400", owner.put(who, json=body).status_code == 400)
    check("another teacher can't confirm them there", other.put(who, json={"new": False}).status_code == 404)
    check("somebody who isn't in the class: 404", owner.put(f"{url}/learners/zz_cy", json={"new": False}).status_code == 404)
    for turn in ("confirming", "confirming again"):
        r = owner.put(who, json={"new": False})
        check(f"{turn} a new learner", r.status_code == 200 and body_of(r).get("learner")
              == {"uid": "ZZ_Dee-ocs", "ocs_uid": "ZZ_Dee", "name": "Dee From Ocs", "active": True, "new": False}, said(r))
    check("and only in that class", [line.get("new") for line in body_of(other.get(f"/api/vr/classes/{other_room}"))["class"]["learners"]] == [True, False])

    # ---- Two of the same at the same moment: the other request saves it between this one's read and its save
    real_commit = db.session.commit

    def clash(sql):
        from sqlalchemy.exc import IntegrityError

        def commit():
            db.session.commit = real_commit
            db.session.rollback()
            db.session.execute(text(sql))
            real_commit()
            raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))
        db.session.commit = commit
    with app.app_context():
        second_id = account("zz_second").id
        db.session.remove()
    hashed = hashlib.sha256(b"twice").hexdigest()
    try:
        clash(f"INSERT INTO vr_class_teachers (class_id, user_id, added_at) VALUES ({room}, {second_id}, '2027-01-01 00:00:00')")
        r = owner.post(f"{url}/teachers", json={"uid": "Second/T"})
        check("the same teacher added twice at once is in it once", r.status_code == 200 and len(body_of(r).get("teachers", [])) == 1, said(r))
        clash(f"INSERT INTO vr_class_open_places (class_id, ocs_uid, uid_key, key_hash, name, added_at) VALUES ({room}, 'twice', 'twice', '{hashed}', 'T', '2027-01-01 00:00:00')")
        r = owner.post(f"{url}/learners", json={"ocs_people": [{"uid": "Twice", "name": "T"}]})
        check("the same open place added twice at once is there once", body_of(r).get("already") == ["Twice"], said(r))
    finally:
        db.session.commit = real_commit

    # ---- A few queries, however many classes or learners there are
    def queries(ask):
        count = []

        def seen(*_args):
            count.append(1)
        with app.app_context():
            engine = db.engines[None]
        event.listen(engine, "before_cursor_execute", seen)
        ask()
        event.remove(engine, "before_cursor_execute", seen)
        return len(count)
    def list_queries():
        return queries(lambda: admin.get("/api/vr/classes")), queries(lambda: owner.get("/api/vr/classes"))
    few = list_queries()
    for n in range(6):
        extra = body_of((owner if n % 2 else other).post("/api/vr/classes", json={"name": f"More {n}"}))["class"]["id"]
        admin.post(f"/api/vr/classes/{extra}/teachers", json={"uid": "Second/T" if n % 3 else "DeeOnOcs"})
    check("six more classes with teachers need no more queries", list_queries() == few and max(few) < 15, (few, list_queries()))
    big = body_of(owner.post("/api/vr/classes", json={"name": "Big"}))["class"]["id"]
    for n in range(12):
        visit(100 + n, f"many{n}", f"Many {n}")
    few = queries(lambda: owner.post(f"/api/vr/classes/{big}/learners", json={"ocs_people": [{"uid": f"come{n}", "name": "C"} for n in range(60)]}))
    check("60 open places are added with few reads", few < 90, few)
    few = queries(lambda: owner.post(f"/api/vr/classes/{big}/learners", json={"ocs_people": [{"uid": f"many{n}", "name": "M"} for n in range(12)]}))
    check("and 12 people with links with one look each", few < 40, few)
    few = [queries(lambda: owner.get(f"/api/vr/classes/{big}{part}")) for part in ("", "/results")]
    check("a class with 12 learners and 60 open places opens with few", max(few) < 15, few)

    # ---- Backup and restore
    with app.app_context():
        classes, work = export_classes(), export_assignments()
    one = next(c for c in classes if c["name"] == "Period 1")
    check("the export has the group, the teachers by their user ID here, the open places and who is new", one.get("group") == {"id": 7, "name": "Group 7"}
          and [t["uid"] for t in one.get("teachers", [])] == ["zz_second"] and "twice" in [p["ocs_uid"] for p in one.get("open_places", [])]
          and any(line.get("new") for c in classes for line in c["learners"]), one)
    before = body_of(owner.get(url))["class"]
    new_database("restored.db")
    make_people((("zz_filler", "User"),) + tuple(reversed(PEOPLE)))  # other numeric ids than before
    for number, uid, role in [(50, "ZZ_Dee", "User"), (51, "T.new", "Teacher"), (52, "G.new", "User")] + [(100 + n, f"many{n}", "User") for n in range(12)]:
        visit(number, uid, uid, role)
    with app.app_context():
        stats = import_classes(classes)
        import_assignments(work)
        check("everything comes back", (stats["imported"], stats["failed"], stats["errors"]) == (len(classes), 0, []) and export_classes() == classes, stats)
        check("and importing it again adds nothing", import_classes(classes)["skipped"] == len(classes) and export_classes() == classes)
        restored = VRClass.query.filter_by(name="Period 1").first().id
    same = body_of(client_for("zz_second").get(f"/api/vr/classes/{restored}")).get("class", {})
    check("the second teacher has the class again", [p["ocs_uid"] for p in same.get("open_places", [])] == [p["ocs_uid"] for p in before.get("open_places", [0])], same)
    with app.app_context():
        stats = import_classes([{"uuid": "old", "name": "Old export", "owner": "zz_owner", "created_at": "2027-01-01T00:00:00Z", "archived_at": None,
                                 "learners": [{"uid": "zz_ada", "added_at": "2027-01-01T00:00:00Z"}]}])
        old = VRClass.query.filter_by(uuid="old").first()
        check("an export from before this still comes in", stats["imported"] == 1 and stats["errors"] == [] and old is not None and "new" in str(old.read())
              and old.read().get("group", 0) is None and old.read()["learners"][0].get("new") is False, stats)
        stats = import_classes([{"uuid": "odd", "name": "Odd export", "owner": "zz_owner", "created_at": "2027-01-01T00:00:00Z", "group": {"id": "x", "name": "G"},
                                 "teachers": [{"uid": "gone"}, {"uid": "zz_owner"}, {"uid": "zz_second"}, {"uid": "zz_second"}, 5],
                                 "open_places": [{"ocs_uid": "a", "name": "A"}, {"ocs_uid": "A ", "name": "A"}, {"ocs_uid": "", "name": "A"}, {"ocs_uid": "b"}, 5]}])
        odd = VRClass.query.filter_by(uuid="odd").first()
        check("what can't be used in an import is left out and named, and the rest comes in", stats["imported"] == 1 and len(stats["errors"]) == 6 and odd is not None
              and [t["uid"] for t in odd.read().get("teachers", [])] == ["Second/T"] and [p["ocs_uid"] for p in odd.read().get("open_places", [])] == ["a"], stats)

    # ---- Deleted accounts
    boss = client_for("zz_admin")
    r = boss.delete("/api/user", json={"uid": "zz_second"})
    with app.app_context():
        check("deleting a teacher's account takes them out of every class", account("zz_second") is None
              and db.session.execute(text("SELECT COUNT(*) FROM vr_class_teachers WHERE user_id NOT IN (SELECT id FROM users)")).scalar() == 0, said(r))
    r = boss.delete("/api/user", json={"uid": "zz_owner"})
    with app.app_context():
        check("deleting the account that added others leaves them in", account("zz_owner") is None and db.session.execute(text(
              "SELECT COUNT(*) FROM vr_class_open_places WHERE added_by IS NULL")).scalar() == db.session.execute(text("SELECT COUNT(*) FROM vr_class_open_places")).scalar() > 0, said(r))
        room = VRClass.query.filter_by(name="Period 1").first().id
        former, helper = account("zz_nolink"), account("zz_cy")
        for table, columns, values in (("vr_class_teachers", "class_id, user_id, added_by, added_at", f"{room}, {former.id}, NULL, '2027-01-01'"),
                                       ("vr_class_teachers", "class_id, user_id, added_by, added_at", f"{room}, {helper.id}, {former.id}, '2027-01-01'"),
                                       ("vr_class_open_places", "class_id, ocs_uid, uid_key, key_hash, name, added_by, added_at", f"{room}, 'k', 'k', 'k', 'K', {former.id}, '2027-01-01'")):
            db.session.execute(text(f"INSERT INTO {table} ({columns}) VALUES ({values})"))
        former._role = "User"
        db.session.commit()
    from remove_user import remove_users
    lines = []
    code = remove_users(["zz_nolink"], apply=True, out=lines.append)
    with app.app_context():
        left = db.session.execute(text("SELECT COUNT(*) FROM vr_class_teachers WHERE added_by IS NULL AND user_id = :i"), {"i": account("zz_cy").id}).scalar()
        check("scripts/remove_user.py takes a former teacher out, and keeps who and what they added", code == 0 and account("zz_nolink") is None and left == 1
              and db.session.execute(text("SELECT COUNT(*) FROM vr_class_open_places WHERE ocs_uid = 'k' AND added_by IS NULL")).scalar() == 1, "\n".join(lines))

    # ---- A database from before this
    new_database("old.db")
    make_people()
    client_for("zz_owner").post("/api/vr/classes", json={"name": "Kept"})
    client_for("zz_owner").post("/api/vr/classes/1/learners", json={"uids": ["zz_ada", "zz_bo"]})
    client_for("zz_owner").post("/api/vr/classes/1/assignments", json={"mission_id": SWITCH, "learners": ["zz_ada"]})
    import db_schema, db_upgrade
    db_schema.BACKUP_DIR = tempfile.mkdtemp(prefix="vr-class-sharing-backups-")
    with app.app_context():
        for table in ("vr_class_teachers", "vr_class_open_places"):
            db.session.execute(text(f"DROP TABLE {table}"))
            db.session.execute(text(f"DROP TRIGGER IF EXISTS {table}_gone"))
        for table, column in (("vr_classes", "ocs_group_id"), ("vr_classes", "ocs_group_name"), ("vr_class_learners", "is_new")):
            db.session.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
        db.session.commit()
        db.session.remove()
        rows = {table: db.session.execute(text(f"SELECT * FROM {table} ORDER BY 1, 2")).fetchall() for table in ("vr_classes", "vr_class_learners", "vr_assignments", "users")}
        db.session.remove()
        to_create, missing, _, _ = db_schema.compare()
        check("the upgrade finds two tables and three columns", (to_create, missing) == (["vr_class_open_places", "vr_class_teachers"],
              {"vr_class_learners": ["is_new"], "vr_classes": ["ocs_group_id", "ocs_group_name"]}), (to_create, missing))
    out, argv = io.StringIO(), sys.argv
    sys.argv = ["db_upgrade.py"]
    with redirect_stdout(out):
        code = db_upgrade.main()
    sys.argv = argv
    with app.app_context():
        after = {table: db.session.execute(text(f"SELECT * FROM {table} ORDER BY 1, 2")).fetchall() for table in rows}
        check("db_upgrade.py does it in place, and every row is as it was", code == 0 and "Upgrade complete" in out.getvalue()
              and all([tuple(new)[:len(old)] for new, old in zip(after[t], rows[t])] == [tuple(old) for old in rows[t]] and len(after[t]) == len(rows[t]) for t in rows), out.getvalue()[-400:])
    now_has = body_of(client_for("zz_owner").get("/api/vr/classes/1")).get("class", {})
    check("and the class opens, with nobody new, no group and no other teachers", [(line["uid"], line.get("new")) for line in now_has.get("learners", [])] == [("zz_ada", False), ("zz_bo", False)]
          and now_has.get("group", 0) is None and now_has.get("teachers") == [] and len(now_has["assignments"]) == 1, now_has)

    check("no email is in the log", not any("@" in line for line in log) and len(log) > 0)
    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)

    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
