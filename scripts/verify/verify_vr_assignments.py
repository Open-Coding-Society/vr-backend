#!/usr/bin/env python3
"""Verify OCS VR classes and assignments (api/vr_class_api.py, model/vr_assignment.py): who may use each
route, what a bad request is told, how a result is worked out from training sessions, what a deleted
account leaves behind, and that a backup brings everything back once.

Runs the real app against a throwaway SQLite database with the network blocked, and checksums the
real dev DB before and after to prove it was never touched.

Usage:  python scripts/verify/verify_vr_assignments.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, logging, os, secrets, socket, subprocess, sys, tempfile, warnings
from datetime import datetime, timedelta

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "scripts"))
os.environ.setdefault("SECRET_KEY", "verify-vr-assignments")
warnings.filterwarnings("ignore")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Aa1!" + secrets.token_urlsafe(16)  # new every run; the accounts live only in a throwaway database
SWITCH, ROUTER = "build_network.switch", "build_network.router"
PEOPLE = (("zz_admin", "Admin"), ("zz_teacher", "Teacher"), ("zz_other", "Teacher"), ("zz_mentor", "Mentor"), ("zz_guest", "Guest"),
          ("zz_ada", "User"), ("zz_bo", "User"), ("zz_cy", "User"), ("zz_idle", "User"))
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        _failures.append(label)


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def main():
    real_before = sha256(REAL_DB) if os.path.exists(REAL_DB) else None

    def no_network(*_args, **_kwargs):
        raise OSError("network blocked by verify_vr_assignments.py")
    socket.socket.connect = no_network

    import __init__ as pkg
    from sqlalchemy import create_engine, inspect, text
    app, db = pkg.app, pkg.db

    def new_database(name):
        with app.app_context():
            db.session.remove()
            path = os.path.join(tempfile.mkdtemp(prefix="vr-assignments-"), name)
            db.engines[None] = create_engine(f"sqlite:///{path}")
            return path

    new_database("first.db")
    import main  # noqa: F401  registers every model and blueprint
    from model import training, vr_assignment
    from model.training import TrainingSession
    from model.user import User
    from model.vr_assignment import (VRAssignment, VRAssignmentLearner, VRClass, VRClassLearner, export_assignments,
                                     export_classes, import_assignments, import_classes, parse_time)
    app.config["TESTING"] = True
    app.config["PROPAGATE_EXCEPTIONS"] = False
    logging.disable(logging.CRITICAL)

    def make_people(people=PEOPLE):
        with app.app_context():
            db.create_all()
            for uid, role in people:
                user = User(name=f"Name {uid}", uid=uid, password=PASSWORD, role=role)
                db.session.add(user)
                db.session.commit()
                user.activate()
                if uid == "zz_idle":
                    user.deactivate()

    def client_for(uid):
        client = app.test_client()
        if uid is not None:
            status = client.post("/api/authenticate", json={"uid": uid, "password": PASSWORD}).status_code
            assert status == 200, f"could not sign in as {uid}: {status}"
        return client

    make_people()
    teacher, other, admin, ada, bo = (client_for(uid) for uid in ("zz_teacher", "zz_other", "zz_admin", "zz_ada", "zz_bo"))

    def said(r):
        return f"{r.status_code} {r.get_data(as_text=True)[:200]}"

    # ---- Classes
    r = teacher.get("/api/vr/classes")
    check("a teacher with no class gets an empty list", r.status_code == 200 and r.get_json() == {"classes": []}, said(r))
    r = teacher.post("/api/vr/classes", json={"name": "  Period   1 "})
    made = (r.get_json() or {}).get("class", {})
    check("a teacher makes a class, with the spaces in its name tidied (201)", r.status_code == 201 and made.get("name") == "Period 1"
          and made.get("owner") == {"uid": "zz_teacher", "name": "Name zz_teacher", "ocs_uid": None} and made.get("learners") == [] and made.get("assignments") == [], said(r))
    room = made.get("id")
    for label, name in (("missing", None), ("one letter", "a"), ("only spaces", "   "), ("81 characters", "a" * 81), ("a number", 12), ("a list", ["ab"]),
                        ("half an emoji", "ab\ud800"), ("only invisible", "\u200b\u200b"), ("a control character", "a\u0000b")):
        r = teacher.post("/api/vr/classes", json={"name": name})
        check(f"a class name that is {label} is a 400 with a reason", r.status_code == 400 and "name" in r.get_json()["message"], said(r))
    r = teacher.put(f"/api/vr/classes/{room}", json={"name": "Period 2"})
    check("renaming a class", r.status_code == 200 and r.get_json()["class"]["name"] == "Period 2", said(r))

    r = teacher.post(f"/api/vr/classes/{room}/learners", json={"uids": ["zz_ada", "zz_bo", "zz_ada", "nobody", "ZZ_ADA", "zz_idle", "zz_guest", "zz_other", "zz_mentor"]})
    answer = r.get_json() or {}
    refused = {line["uid"]: line["reason"] for line in answer.get("refused", [])}
    check("learners are added, each once, and a mentor can be one", r.status_code == 200 and answer.get("added") == ["zz_ada", "zz_bo", "zz_mentor"], said(r))
    check("an unknown id, another spelling of a real one, an inactive account, a guest and staff are refused with a reason",
          set(refused) == {"nobody", "ZZ_ADA", "zz_idle", "zz_guest", "zz_other"} and all(refused.values()), refused)
    r = teacher.post(f"/api/vr/classes/{room}/learners", json={"uids": ["zz_ada"]})
    check("adding someone again says they are already in", r.get_json() == {"added": [], "already": ["zz_ada"], "refused": [], "open": []}, said(r))
    for label, uids in (("missing", None), ("empty", []), ("text", "zz_ada"), ("a list with a number", [1]), ("101 long", [f"u{n}" for n in range(101)])):
        r = teacher.post(f"/api/vr/classes/{room}/learners", json={"uids": uids})
        check(f"uids that are {label}: 400", r.status_code == 400, said(r))
    r = teacher.post(f"/api/vr/classes/{room}/learners", json={"uids": ["\ud800", " zz_ada"]})
    check("an id with half an emoji, or with a space before it, is no account", len((r.get_json() or {}).get("refused", [])) == 2, said(r))
    r = teacher.delete(f"/api/vr/classes/{room}/learners/zz_mentor")
    check("taking a learner out", r.status_code == 200, said(r))
    r = teacher.delete(f"/api/vr/classes/{room}/learners/zz_mentor")
    check("taking out someone who isn't in it: 404", r.status_code == 404, said(r))
    r = teacher.get(f"/api/vr/classes/{room}")
    check("a class lists its learners by name, and whether each is active", [line for line in r.get_json()["class"]["learners"]]
          == [{"uid": uid, "ocs_uid": None, "name": f"Name {uid}", "active": True, "new": False} for uid in ("zz_ada", "zz_bo")], said(r))

    # ---- Assignments
    url = f"/api/vr/classes/{room}/assignments"
    r = teacher.post(url, json={"mission_id": SWITCH, "note": " Before the lab ", "min_score": 70, "due_at": "2030-01-15T16:59:00-07:00"})
    first = (r.get_json() or {}).get("assignment", {})
    check("a mission is assigned to the whole class, and a due date with an offset is kept in UTC (201)",
          r.status_code == 201 and {k: first.get(k) for k in ("mission_id", "note", "min_score", "due_at", "whole_class", "learners")}
          == {"mission_id": SWITCH, "note": "Before the lab", "min_score": 70, "due_at": "2030-01-15T23:59:00Z", "whole_class": True, "learners": []}, said(r))
    check("an assignment has the mission's title", first.get("title") == "Add a switch", first.get("title"))
    r = teacher.post(url, json={"mission_id": ROUTER, "learners": ["zz_ada"]})
    second = (r.get_json() or {}).get("assignment", {})
    check("a mission is assigned to one learner, with no due date or score needed", r.status_code == 201 and second.get("learners") == ["zz_ada"]
          and second.get("whole_class") is False and second.get("due_at") is None and second.get("min_score") == 0, said(r))
    good = {"mission_id": SWITCH}
    for label, body in (
            ("no mission", {}), ("an unknown mission", {"mission_id": "build_network.nope"}), ("a mission that is a list", {"mission_id": [SWITCH]}),
            ("a note of 281 characters", {**good, "note": "a" * 281}), ("a note that is a number", {**good, "note": 5}),
            ("a note with half an emoji", {**good, "note": "\ud800"}), ("a learner with half an emoji", {**good, "learners": ["\ud800"]}),
            ("a score of 101", {**good, "min_score": 101}), ("a score of -1", {**good, "min_score": -1}), ("a score of true", {**good, "min_score": True}),
            ("a score that is text", {**good, "min_score": "70"}), ("a due date with no time zone", {**good, "due_at": "2030-01-15T23:59:00"}),
            ("a due date that is no date", {**good, "due_at": "tomorrow"}), ("a due date that is a number", {**good, "due_at": 5}),
            ("a due date before year 1", {**good, "due_at": "0001-01-01T00:00:00+14:00"}), ("an empty list of learners", {**good, "learners": []}),
            ("a learner who isn't in the class", {**good, "learners": ["zz_ada", "zz_cy"]}), ("learners that are text", {**good, "learners": "zz_ada"})):
        r = teacher.post(url, json=body)
        check(f"assigning with {label}: 400 with a reason", r.status_code == 400 and bool(r.get_json().get("message")), said(r))
        if "mission" in label:
            check("   which asks for a lesson, the only word people read", r.get_json()["message"] == "Choose a lesson from the list", said(r))
    with app.app_context():
        check("none of those refused requests saved anything", VRAssignment.query.count() == 2, VRAssignment.query.count())

    one = f"/api/vr/assignments/{first.get('id')}"
    r = teacher.put(one, json={"min_score": 80})
    now_has = (r.get_json() or {}).get("assignment", {})
    check("changing one field leaves the others", r.status_code == 200 and now_has.get("min_score") == 80 and now_has.get("note") == "Before the lab"
          and now_has.get("due_at") == "2030-01-15T23:59:00Z" and now_has.get("whole_class") is True, said(r))
    r = teacher.put(one, json={"note": None, "due_at": None, "learners": ["zz_bo"]})
    now_has = (r.get_json() or {}).get("assignment", {})
    check("null clears the note and the due date, and a list gives it to those learners", now_has.get("note") == "" and now_has.get("due_at") is None
          and now_has.get("whole_class") is False and now_has.get("learners") == ["zz_bo"], said(r))
    r = teacher.put(one, json={"note": "First line\r\nsecond \U0001f600"})
    check("a note keeps its lines and its emoji", r.get_json()["assignment"]["note"] == "First line\nsecond \U0001f600", said(r))
    teacher.put(one, json={"note": None})
    r = teacher.put(one, json={"note": "changed", "min_score": 500})
    check("a change with one bad field is refused and changes nothing", r.status_code == 400
          and teacher.get(f"/api/vr/classes/{room}").get_json()["class"]["assignments"][0]["note"] == "", said(r))
    r = teacher.put(one, json={"mission_id": ROUTER})
    check("an assignment's lesson can't be changed: 400 that says so", r.status_code == 400 and r.get_json()["message"].startswith("An assignment's lesson can't be changed"), said(r))
    r = teacher.put(one, json={"learners": None, "min_score": 70, "due_at": "2030-01-15T23:59:00Z", "note": "Before the lab"})
    check("null for learners gives it to the whole class again", r.get_json()["assignment"]["whole_class"] is True, said(r))

    # ---- Who may do what
    staff_routes = [("GET", "/api/vr/classes", None), ("POST", "/api/vr/classes", {"name": "Mine now"}),
                    ("GET", f"/api/vr/classes/{room}", None), ("PUT", f"/api/vr/classes/{room}", {"name": "Taken"}), ("DELETE", f"/api/vr/classes/{room}", None),
                    ("POST", f"/api/vr/classes/{room}/learners", {"uids": ["zz_cy"]}), ("DELETE", f"/api/vr/classes/{room}/learners/zz_bo", None),
                    ("POST", url, {"mission_id": SWITCH}), ("GET", f"/api/vr/classes/{room}/results", None),
                    ("PUT", one, {"note": "taken"}), ("DELETE", one, None), ("PUT", f"/api/vr/classes/{room}/learners/zz_bo", {"new": False}),
                    ("POST", f"/api/vr/classes/{room}/teachers", {"uid": "zz_nobody"}), ("DELETE", f"/api/vr/classes/{room}/teachers/zz_nobody", None),
                    ("DELETE", f"/api/vr/classes/{room}/open_places/1", None)]
    listed = {(method, str(rule)) for rule in app.url_map.iter_rules() if str(rule).startswith(("/api/vr/classes", "/api/vr/assignments/"))
              for method in rule.methods - {"HEAD", "OPTIONS"}}
    check("every staff route is in this list", len(listed) == len(staff_routes), f"{len(listed)} routes, {len(staff_routes)} tried")
    before = teacher.get(f"/api/vr/classes/{room}").get_json()
    for uid, status in ((None, 401), ("zz_ada", 403), ("zz_mentor", 403), ("zz_guest", 403)):
        client = client_for(uid)
        for method, path, body in staff_routes:
            r = client.open(path, method=method, json=body)
            check(f"{uid or 'a signed-out visitor'} is refused {method} {path} ({status})",
                  r.status_code == status and "zz_bo" not in r.get_data(as_text=True), said(r))
    for method, path, body in staff_routes[2:]:
        r = other.open(path, method=method, json=body)
        missing = other.open(path.replace(f"/{room}", "/9999", 1) if "classes" in path else "/api/vr/assignments/9999", method=method, json=body)
        check(f"another teacher gets the same 404 for {method} {path} as for an id that doesn't exist",
              r.status_code == 404 and r.get_json() == missing.get_json(), f"{said(r)} / {said(missing)}")
    for path in (f"/api/vr/classes/{10 ** 20}", f"/api/vr/classes/{10 ** 20}/results"):
        check(f"GET {path}: 404", teacher.get(path).status_code == 404)
    check("an assignment id too large to exist: 404", teacher.delete(f"/api/vr/assignments/{10 ** 20}").status_code == 404)
    check("another teacher's list doesn't have the class", other.get("/api/vr/classes").get_json() == {"classes": []})
    check("nothing changed in all those requests", teacher.get(f"/api/vr/classes/{room}").get_json() == before)
    r = admin.get("/api/vr/classes")
    check("an admin sees every class, with its owner and counts", r.get_json()["classes"] == [{"id": room, "name": "Period 2",
          "owner": {"uid": "zz_teacher", "name": "Name zz_teacher", "ocs_uid": None}, "teachers": [], "group": None, "learners": 2, "assignments": 2}], said(r))
    for method, path in (("POST", "/api/vr/classes"), ("POST", url), ("PUT", one), ("POST", f"/api/vr/classes/{room}/learners"), ("PUT", f"/api/vr/classes/{room}")):
        r = teacher.open(path, method=method, data='{"name": "From a form"}', content_type="text/plain")
        check(f"{method} {path} from another site's form (not JSON): 400", r.status_code == 400, said(r))
    r = teacher.post("/api/vr/classes", data="[1]", content_type="application/json")
    check("a JSON body that isn't an object: 400", r.status_code == 400, said(r))

    # ---- What a learner sees, and how a result is worked out
    r = ada.get("/api/vr/assignments")
    mine = r.get_json() or {}
    check("a learner gets their assignments, the soonest due first", [line["mission_id"] for line in mine.get("assignments", [])] == [SWITCH, ROUTER]
          and parse_time(mine.get("server_time")) is not None, said(r))
    check("a line has what the game shows", mine["assignments"][0] == {"id": first["id"], "class_name": "Period 2", "mission_id": SWITCH, "title": "Add a switch",
          "note": "Before the lab", "min_score": 70, "due_at": "2030-01-15T23:59:00Z", "status": "todo", "overdue": False, "score": None, "best_score": None,
          "played_at": None}, mine["assignments"][0])
    r = bo.get("/api/vr/assignments")
    check("a learner doesn't get what only a classmate was assigned", [line["mission_id"] for line in r.get_json()["assignments"]] == [SWITCH], said(r))
    check("someone in no class gets an empty list", client_for("zz_cy").get("/api/vr/assignments").get_json()["assignments"] == [])
    check("a signed-out visitor is refused it (401)", client_for(None).get("/api/vr/assignments").status_code == 401)
    check("a guest is refused it (403)", client_for("zz_guest").get("/api/vr/assignments").status_code == 403)

    def results(uid, client=None):
        rows = (client or teacher).get(f"/api/vr/classes/{room}/results").get_json()["rows"]
        return {line["assignment_id"]: line for line in next(row for row in rows if row["uid"] == uid)["results"]}

    started = ada.post("/api/sessions/start", json={"module": SWITCH}).get_json()
    check("starting the mission shows as started", results("zz_ada")[first["id"]]["status"] == "started", results("zz_ada"))
    ada.post("/api/sessions/complete", json={"session_id": started["session_id"], "attempts": 1, "duration_s": 60, "score": 50})
    line = results("zz_ada")[first["id"]]
    check("finishing under the score needed shows as below, with the score", (line["status"], line["score"], line["best_score"], line["runs"]) == ("below", 50, 50, 1), line)
    ada.post("/api/sessions/complete", json={"module": SWITCH, "attempts": 1, "duration_s": 0, "score": 85})
    line = results("zz_ada")[first["id"]]
    check("reaching it shows as done, with that run's score and time", (line["status"], line["score"], line["best_score"], line["runs"]) == ("done", 85, 85, 2)
          and line["played_at"] and line["saved_at"], line)
    ada.post("/api/sessions/complete", json={"module": SWITCH, "attempts": 1, "duration_s": 0, "score": 100})
    line = results("zz_ada")[first["id"]]
    check("a better run later raises the best score and leaves the first passing run's", (line["score"], line["best_score"], line["runs"]) == (85, 100, 3), line)
    game = ada.get("/api/vr/assignments").get_json()["assignments"][0]
    check("the learner sees the same", (game["status"], game["score"], game["best_score"]) == ("done", 85, 100), game)
    bo.post("/api/sessions/complete", json={"module": SWITCH, "attempts": 1, "duration_s": 0, "score": 37})
    r = ada.get("/api/vr/assignments")
    check("a classmate's name, id and score are nowhere in it", all(word not in r.get_data(as_text=True) for word in ("zz_bo", "zz_teacher"))
          and all(37 not in line.values() for line in r.get_json()["assignments"]), said(r))
    check("a learner who wasn't given an assignment has no result for it", set(results("zz_bo")) == {first["id"]}, results("zz_bo"))

    class Run:
        """A training session, as far as result_of() reads one."""
        def __init__(self, at, score=None, sent=None, id=1):
            self.id, self.score = id, score
            self.status = training.STARTED if score is None else training.COMPLETED
            self.started_at, self.completed_at = at, None if score is None else (sent or at)
            self.played_at = None if score is None else at

    class Lost(Run):
        """A finished run without a score, and maybe without a time."""
        def __init__(self, at):
            super().__init__(at, 0, id=9)
            self.score, self.started_at = None, datetime(2020, 1, 1)

    made_at, due = datetime(2027, 1, 10, 10, 0, 0), datetime(2027, 1, 15, 23, 59, 0)

    class Work:
        id, created_at, due_at, min_score = 1, made_at, due, 70

    class NoDate(Work):
        due_at = None
    second_ = timedelta(seconds=1)
    day = timedelta(days=1)
    for label, work, runs, at, expected in (
            ("nothing yet", Work, [], made_at + day, ("todo", False, None, None, 0)),
            ("nothing yet and the due date has passed", Work, [], due + second_, ("todo", True, None, None, 0)),
            ("the due date is exactly now", Work, [], due, ("todo", False, None, None, 0)),
            ("begun, not finished", Work, [Run(made_at + day)], due, ("started", False, None, None, 0)),
            ("begun before it was assigned", Work, [Run(made_at - second_)], due, ("todo", False, None, None, 0)),
            ("finished before it was assigned", Work, [Run(made_at - second_, 100)], due, ("todo", False, None, None, 0)),
            ("finished in the very second it was assigned", Work, [Run(made_at, 100)], due, ("done", False, 100, 100, 1)),
            ("under the score needed, overdue", Work, [Run(due, 69)], due + day, ("below", True, 69, 69, 1)),
            ("exactly the score needed, exactly at the due date", Work, [Run(due, 70)], due + day, ("done", False, 70, 70, 1)),
            ("half a second after the due second is still on time", Work, [Run(due + timedelta(milliseconds=500), 70)], due + day, ("done", False, 70, 70, 1)),
            ("one second late", Work, [Run(due + second_, 70)], due + day, ("late", False, 70, 70, 1)),
            ("on time, then a better run after the due date", Work, [Run(due - day, 70, id=1), Run(due + day, 100, id=2)], due + 2 * day, ("done", False, 70, 100, 2)),
            ("too low on time, then enough late", Work, [Run(due - day, 40, id=1), Run(due + day, 90, id=2)], due + 2 * day, ("late", False, 90, 90, 2)),
            ("played offline on time, sent two days late", Work, [Run(due - day, 80, sent=due + 2 * day)], due + 3 * day, ("done", False, 80, 80, 1)),
            ("runs that arrived out of order", Work, [Run(due - second_, 90, sent=due + day, id=2), Run(due + second_, 95, sent=due + second_, id=1)],
             due + 2 * day, ("done", False, 90, 95, 2)),
            ("a finished run with no score, as an import can bring", Work, [Run(due - day, 60, id=1), Lost(due - day)], due, ("below", False, 60, 60, 2)),
            ("only a finished run with no score", Work, [Lost(due - day)], due, ("below", False, None, None, 1)),
            ("a finished run with no time", Work, [Lost(None)], due, ("todo", False, None, None, 0)),
            ("no due date is never late", NoDate, [Run(due + 300 * day, 70)], due + 400 * day, ("done", False, 70, 70, 1))):
        got = vr_assignment.result_of(work, runs, at)
        check(f"status: {label}", tuple(got[k] for k in ("status", "overdue", "score", "best_score", "runs")) == expected, got)
    got = vr_assignment.result_of(Work, [Run(due - day, 80, sent=due + 2 * day)], due + 3 * day)
    check("an offline run shows when it was played and when it was saved", (got["played_at"], got["saved_at"]) == ("2027-01-14T23:59:00Z", "2027-01-17T23:59:00Z"), got)
    for value, expected in (("2027-01-15T23:59:00Z", due), ("2027-01-16T07:59:00+08:00", due), ("2027-01-15T23:59:00.900Z", due), ("2027-01-15T23:59:00", None),
                            ("2027-01-15", None), ("", None), (None, None), (5, None)):
        check(f"the time {value!r} is read as {expected}", parse_time(value) == expected, parse_time(value))

    # The same through the API: a run played offline before the due date and sent after it.
    with app.app_context():
        work = db.session.get(VRAssignment, second["id"])
        moment = vr_assignment.now()
        work.created_at, work.due_at = moment - 3 * day, moment - day
        db.session.commit()
    check("an assignment past its due date is overdue", (results("zz_ada")[second["id"]]["status"], results("zz_ada")[second["id"]]["overdue"]) == ("todo", True))
    # This headset's clock is a year slow. Only the two days between playing and sending count.
    wrong = moment - 365 * day
    ada.post("/api/sessions/complete", json={"module": ROUTER, "attempts": 1, "duration_s": 60, "score": 90, "mode": "story",
             "played_at": training.iso(wrong - 2 * day), "sent_at": training.iso(wrong)})
    line = results("zz_ada")[second["id"]]
    check("a run played offline in time and sent late is done, whatever the headset's clock says", (line["status"], line["overdue"], line["score"]) == ("done", False, 90)
          and abs(parse_time(line["played_at"]) - (moment - 2 * day)) < timedelta(minutes=5) and abs(parse_time(line["saved_at"]) - moment) < timedelta(minutes=5), line)
    with app.app_context():
        TrainingSession.query.filter_by(module=ROUTER).delete()
        db.session.commit()
    ada.post("/api/sessions/complete", json={"module": ROUTER, "attempts": 1, "duration_s": 60, "score": 90, "played_at": "yesterday"})
    line = results("zz_ada")[second["id"]]
    check("without a usable time it counts from when it arrived, and the score is kept", (line["status"], line["score"]) == ("late", 90), line)
    with app.app_context():
        TrainingSession.query.filter_by(module=ROUTER).delete()
        db.session.get(VRAssignment, second["id"]).due_at = None
        db.session.commit()

    # ---- Leaving, coming back and archiving
    teacher.delete(f"/api/vr/classes/{room}/learners/zz_ada")
    check("someone taken out of the class has nothing assigned", ada.get("/api/vr/assignments").get_json()["assignments"] == [])
    r = teacher.get(f"/api/vr/classes/{room}/results")
    check("and is not in the results", [row["uid"] for row in r.get_json()["rows"]] == ["zz_bo"], said(r))
    r = teacher.get(f"/api/vr/classes/{room}")
    check("an assignment whose only learner left is not given to everyone", r.get_json()["class"]["assignments"][1]["learners"] == []
          and r.get_json()["class"]["assignments"][1]["whole_class"] is False and len(bo.get("/api/vr/assignments").get_json()["assignments"]) == 1, said(r))
    teacher.post(f"/api/vr/classes/{room}/learners", json={"uids": ["zz_ada"]})
    back = ada.get("/api/vr/assignments").get_json()["assignments"]
    check("coming back brings back their assignments and their result", [(line["mission_id"], line["status"]) for line in back] == [(SWITCH, "done"), (ROUTER, "todo")], back)
    teacher.delete(f"/api/vr/classes/{room}/learners/zz_ada")
    teacher.put(f"/api/vr/assignments/{second['id']}", json={"learners": ["zz_bo"]})
    teacher.post(f"/api/vr/classes/{room}/learners", json={"uids": ["zz_ada"]})
    check("but not one the teacher has since given to somebody else", [line["mission_id"] for line in ada.get("/api/vr/assignments").get_json()["assignments"]] == [SWITCH])
    teacher.put(f"/api/vr/assignments/{second['id']}", json={"learners": ["zz_ada"]})

    # ---- A double click: the other request saves the same thing between this one's read and its save
    with app.app_context():
        cy = User.query.filter_by(_uid="zz_cy").first().id
        db.session.remove()
    failures = []
    real_commit = db.session.commit

    def clash_once():
        """A commit that fails the way the database does when another request saved the same row first."""
        from sqlalchemy.exc import IntegrityError
        db.session.commit = real_commit
        db.session.rollback()
        db.session.execute(text(f"INSERT INTO vr_class_learners (class_id, user_id, added_at) VALUES ({room}, {cy}, '2027-01-01 00:00:00')"))
        real_commit()
        failures.append(1)
        raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))
    db.session.commit = clash_once
    try:
        r = teacher.post(f"/api/vr/classes/{room}/learners", json={"uids": ["zz_cy"]})
    finally:
        db.session.commit = real_commit
    check("adding a learner twice at the same moment: the second one says they are already in", failures == [1] and r.status_code == 200
          and r.get_json() == {"added": [], "already": ["zz_cy"], "refused": [], "open": []}, said(r))
    teacher.delete(f"/api/vr/classes/{room}/learners/zz_cy")

    with app.app_context():
        count = TrainingSession.query.count()
    r = teacher.delete(one)
    check("deleting an assignment", r.status_code == 200, said(r))
    check("it is gone for the learner and the teacher", [line["id"] for line in ada.get("/api/vr/assignments").get_json()["assignments"]] == [second["id"]]
          and set(results("zz_ada")) == {second["id"]})
    for method, body in (("PUT", {"note": "x"}), ("DELETE", None)):
        check(f"{method} on a deleted assignment: 404", teacher.open(one, method=method, json=body).status_code == 404)
    with app.app_context():
        check("its row and every score are still there", VRAssignment.query.count() == 2 and TrainingSession.query.count() == count)
    spare = teacher.post("/api/vr/classes", json={"name": "Spare"}).get_json()["class"]["id"]
    teacher.post(f"/api/vr/classes/{spare}/learners", json={"uids": ["zz_ada"]})
    teacher.post(f"/api/vr/classes/{spare}/assignments", json={"mission_id": SWITCH})
    check("the same mission from a second class counts the same runs only from when it was assigned",
          [line["class_name"] for line in ada.get("/api/vr/assignments").get_json()["assignments"]] == ["Period 2", "Spare"])
    teacher.delete(f"/api/vr/classes/{spare}")
    check("deleting a class takes its assignments from the learners", len(ada.get("/api/vr/assignments").get_json()["assignments"]) == 1)
    check("a deleted class is a 404 and not in the list", teacher.get(f"/api/vr/classes/{spare}").status_code == 404
          and len(teacher.get("/api/vr/classes").get_json()["classes"]) == 1)

    # ---- Limits
    limits = (vr_assignment.CLASSES_MAX, vr_assignment.LEARNERS_MAX, vr_assignment.ASSIGNMENTS_MAX)
    try:
        vr_assignment.CLASSES_MAX, vr_assignment.LEARNERS_MAX, vr_assignment.ASSIGNMENTS_MAX = 1, 2, 1
        check("one class too many: 400", teacher.post("/api/vr/classes", json={"name": "Another"}).status_code == 400)
        r = teacher.post(f"/api/vr/classes/{room}/learners", json={"uids": ["zz_cy"]})
        check("a learner too many is refused with the reason", r.get_json()["added"] == [] and "full" in r.get_json()["refused"][0]["reason"], said(r))
        check("one assignment too many: 400", teacher.post(url, json=good).status_code == 400)
    finally:
        vr_assignment.CLASSES_MAX, vr_assignment.LEARNERS_MAX, vr_assignment.ASSIGNMENTS_MAX = limits

    # ---- Backup and restore
    for name in ("vr_classes", "vr_assignments"):
        for uid, status in ((None, 401), ("zz_ada", 403), ("zz_teacher", 403)):
            client = client_for(uid)
            check(f"{uid or 'a signed-out visitor'} can't export or import {name} ({status})",
                  client.get(f"/api/export/{name}").status_code == status and client.post(f"/api/export/import/{name}", json={name: []}).status_code == status)
        r = admin.post(f"/api/export/import/{name}", data='{"%s": []}' % name, content_type="text/plain")
        check(f"importing {name} that isn't sent as JSON: 400", r.status_code == 400, said(r))
    everything = admin.get("/api/export/all").get_json()
    paged = {name: admin.get(f"/api/export/{name}").get_json()[name] for name in ("vr_classes", "vr_assignments")}
    check("export all and the paged exports carry the same classes and assignments", all(everything.get(name) == paged[name] for name in paged)
          and (len(paged["vr_classes"]), len(paged["vr_assignments"])) == (2, 3), {name: len(paged[name]) for name in paged})
    counts = admin.get("/api/export/counts").get_json()["counts"]
    check("the counts used to verify a migration include them", (counts.get("vr_classes"), counts.get("vr_assignments")) == (2, 3), counts)
    from db_utils import MIGRATED_TYPES, local_counts
    with app.app_context():
        check("and so do the scripts' own counts", {"vr_classes", "vr_assignments"} <= set(MIGRATED_TYPES)
              and (local_counts()["vr_classes"], local_counts()["vr_assignments"]) == (2, 3))
    r = admin.post("/api/export/import", json=paged)
    done = r.get_json()["results"]
    check("importing over the same data adds nothing", (done["vr_classes"]["skipped"], done["vr_assignments"]["skipped"]) == (2, 3)
          and done["vr_classes"]["imported"] == done["vr_assignments"]["imported"] == 0, done.get("vr_classes"))
    with app.app_context():
        sessions = training.export_sessions()
    lesson = ada.get("/api/vr/assignments").get_json()["assignments"]
    old = teacher.get(f"/api/vr/classes/{room}/results").get_json()

    new_database("restored.db")
    make_people((("zz_filler", "User"),) + tuple(reversed(PEOPLE)))  # other numeric ids than before
    with app.app_context():
        training.import_sessions(sessions)
    for turn in (1, 2):
        stats = [client_for("zz_admin").post(f"/api/export/import/{name}", json={name: paged[name]}).get_json()[name] for name in ("vr_classes", "vr_assignments")]
        check(f"restore {turn}: {'everything comes in' if turn == 1 else 'nothing is added twice'}",
              [(s["imported"], s["skipped"], s["failed"]) for s in stats] == ([(2, 0, 0), (3, 0, 0)] if turn == 1 else [(0, 2, 0), (0, 3, 0)]), stats)
    with app.app_context():
        check("what is exported after the restore is what went in", {"vr_classes": export_classes(), "vr_assignments": export_assignments()} == paged)
    restored = client_for("zz_ada").get("/api/vr/assignments").get_json()["assignments"]
    check("the learner has the same work with the same result", [{**line, "id": 0} for line in restored] == [{**line, "id": 0} for line in lesson], restored)
    with app.app_context():
        room = VRClass.query.filter_by(name="Period 2").first().id
    new = client_for("zz_teacher").get(f"/api/vr/classes/{room}/results").get_json()
    check("and the teacher the same table", [(row["uid"], [line["status"] for line in row["results"]]) for row in new["rows"]]
          == [(row["uid"], [line["status"] for line in row["results"]]) for row in old["rows"]], new["rows"])
    with app.app_context():
        stats = import_classes([{"uuid": "a", "name": "No owner", "owner": "gone", "created_at": "2027-01-01T00:00:00Z", "learners": [{"uid": "gone"}]}])
        check("a class whose owner and learner are gone still comes in, and says who is missing", stats["imported"] == 1 and len(stats["errors"]) == 1, stats)
        stats = import_assignments([{"uuid": "b", "class_uuid": "a", "mission_id": SWITCH, "created_at": "2027-01-01T00:00:00Z", "learners": ["gone"]},
                                    {"uuid": "c", "class_uuid": "none", "mission_id": SWITCH, "created_at": "2027-01-01T00:00:00Z"}])
        for label, rows in (("not a list", 5), ("a row that isn't one", [5]), ("a score that is text", [{"uuid": "d", "class_uuid": "a", "mission_id": SWITCH,
                            "created_at": "2027-01-01T00:00:00Z", "min_score": "high"}]),
                            ("a score of true", [{"uuid": "d", "class_uuid": "a", "mission_id": SWITCH, "min_score": True}]),
                            ("a note that is too long", [{"uuid": "d", "class_uuid": "a", "mission_id": SWITCH, "note": "x" * 281}]),
                            ("a mission that isn't written like one", [{"uuid": "d", "class_uuid": "a", "mission_id": "Add a switch"}]),
                            ("a mission that is a number", [{"uuid": "d", "class_uuid": "a", "mission_id": 7}])):
            bad = import_assignments(rows)
            check(f"importing {label} fails and saves nothing", (bad["imported"], bad["failed"]) == (0, 1), bad)
        check("an assignment that doesn't say it is for everyone isn't, and one with no class fails", stats["imported"] == 1 and stats["failed"] == 1
              and VRAssignment.query.filter_by(uuid="b").first().whole_class is False, stats)

    # ---- Deleted accounts
    boss = client_for("zz_admin")
    r = boss.get("/api/vr/classes")
    check("a class with no owner shows for an admin", r.status_code == 200 and [c["owner"] for c in r.get_json()["classes"] if c["name"] == "No owner"] == [None], said(r))
    with app.app_context():
        teacher_id = User.query.filter_by(_uid="zz_teacher").first().id
    r = boss.delete("/api/user", json={"uid": "zz_teacher"})
    with app.app_context():
        check("a teacher's account can be deleted, and their classes stay with no owner", User.query.filter_by(_uid="zz_teacher").first() is None
              and VRClass.query.count() == 3 and VRClass.query.filter_by(owner_id=teacher_id).count() == 0
              and VRAssignment.query.filter_by(created_by=teacher_id).count() == 0, said(r))
        fresh = User(name="New Teacher", uid="zz_new", password=PASSWORD, role="Teacher")
        fresh.id = teacher_id  # SQLite gives a freed id to the next account
        db.session.add(fresh)
        db.session.commit()
        fresh.activate()
    new_teacher = client_for("zz_new")
    check("a new account that gets the freed id has none of the old classes", new_teacher.get("/api/vr/classes").get_json() == {"classes": []}
          and new_teacher.get(f"/api/vr/classes/{room}").status_code == 404)
    check("an admin still opens the old class and its results", boss.get(f"/api/vr/classes/{room}").status_code == 200
          and boss.get(f"/api/vr/classes/{room}/results").status_code == 200)
    boss.delete("/api/user", json={"uid": "zz_ada"})
    with app.app_context():
        ids = {user.id for user in User.query}
        check("deleting a learner deletes their places and nothing else", {p.user_id for p in VRClassLearner.query} <= ids
              and {p.user_id for p in VRAssignmentLearner.query} <= ids and VRClass.query.count() == 3 and User.query.filter_by(_uid="zz_ada").first() is None)
        check("their class still opens", boss.get(f"/api/vr/classes/{room}/results").status_code == 200)

    from remove_user import remove_users
    with app.app_context():
        former = User.query.filter_by(_uid="zz_new").first()
        db.session.add(VRClass("Former teacher's", former.id))
        former._role = "User"
        db.session.commit()
        bo_id = User.query.filter_by(_uid="zz_bo").first().id
    lines = []
    code = remove_users(["zz_bo", "zz_new"], apply=True, also=("training_sessions", "vr_classes"), out=lines.append)
    with app.app_context():
        kept = VRClass.query.filter_by(name="Former teacher's").first()
        check("scripts/remove_user.py removes a learner's places, and keeps a former teacher's class with no owner", code == 0
              and VRClassLearner.query.filter_by(user_id=bo_id).count() == 0 and kept is not None and kept.owner_id is None, "\n".join(lines))

    # ---- An old database
    path = new_database("old.db")
    with app.app_context():
        db.create_all()
        for table in ("vr_assignment_learners", "vr_assignments", "vr_class_learners", "vr_classes"):
            db.session.execute(text(f"DROP TABLE {table}"))
        db.session.commit()
        db.session.remove()
        import db_schema
        to_create, missing, _, _ = db_schema.compare()
        check("db_upgrade finds four tables to create and no column to change", sorted(to_create) == ["vr_assignment_learners", "vr_assignments",
              "vr_class_learners", "vr_classes"] and not any(missing.values()), f"{to_create} {missing}")
        check("so it upgrades the database in place", db_schema.decide(to_create, db_schema.plan_columns(missing, {})) not in (db_schema.CURRENT, db_schema.REBUILD))

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)

    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
