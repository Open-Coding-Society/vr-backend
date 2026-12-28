#!/usr/bin/env python3
"""Verify what a page of the OCS website reads when it asks "did this person finish that lesson in the game?":
GET /api/personalbest/<lesson id> with the person's OCS sign-in (api/personal_best_api.py, model/personal_best.py).

It checks every answer the page can get, and that a student has no way to another student's result.

Runs the real app against a throwaway SQLite database, and scripts/ocs_stand_in.py as the OCS server on this computer, with
made up people. No other address can be reached. The real dev database is checksummed before and after.

Usage:  python scripts/verify/verify_lesson_result.py        (from the flask repo root; about ten seconds)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, logging, os, socket, sys, tempfile, threading, warnings
from datetime import timedelta

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "scripts"))
# As on the real server, so that only the website's own address may ask.
os.environ.update(SECRET_KEY="verify-lesson-result", JWT_TOKEN_NAME="jwt_vr", SESSION_COOKIE_NAME="sess_vr", IS_PRODUCTION="true")
os.environ.pop("DB_ENDPOINT", None)
warnings.filterwarnings("ignore")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PC, RAM = "build_computer.assemble_system", "build_computer.install_ram"
PAGE = {"X-OCS-Account": "1", "Origin": "https://pages.opencodingsociety.com"}
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail != "" and not cond else ""))
    if not cond:
        _failures.append(label)


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def main():
    real_before = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    connect = socket.socket.connect

    def this_computer_only(self, address):
        if self.family != socket.AF_UNIX and address[0] not in ("127.0.0.1", "::1"):
            raise OSError(f"network blocked by verify_lesson_result.py: {address}")
        return connect(self, address)
    socket.socket.connect = this_computer_only

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    from werkzeug.serving import make_server
    import ocs_stand_in
    ocs = ocs_stand_in.create_app(ocs_stand_in.PEOPLE)
    server = make_server("127.0.0.1", 0, ocs, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["OCS_AUTH_URL"] = f"http://127.0.0.1:{server.server_port}"

    import __init__ as pkg
    from sqlalchemy import create_engine
    app, db = pkg.app, pkg.db
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='lesson-result-'), 'new.db')}")
    import main  # noqa: F401  registers every model and blueprint
    from api import ocs_identity
    from model.training import TrainingSession, utcnow
    from model.user import User
    app.config["PROPAGATE_EXCEPTIONS"] = False
    logging.disable(logging.CRITICAL)
    with app.app_context():
        db.create_all()

    def token(uid):
        return ocs.test_client().get(f"/stand-in/token/{uid}").get_json()["token"]

    def browser(uid=None):
        """A browser on the website, signed in to OCS as uid."""
        client = app.test_client()
        if uid:
            client.set_cookie(ocs_identity.OCS_COOKIE, token(uid))
        return client

    def ask(client, lesson=PC, query="", **headers):
        return client.get(f"/api/personalbest/{lesson}{query}", headers={**PAGE, **headers})

    def play(uid, lesson, score, duration_s=300, **more):
        """The game sends a finished run."""
        r = app.test_client().post("/api/sessions/complete", headers={"Authorization": f"OCS {token(uid)}"},
                                   json={"module": lesson, "attempts": 1, "duration_s": duration_s, "score": score, **more})
        assert r.status_code == 201, said(r)
        return r.get_json()

    def stamp(ago):
        return (utcnow() - ago).strftime("%Y-%m-%dT%H:%M:%SZ")

    def said(r):
        return f"{r.status_code} {r.get_data(as_text=True)[:200]}"

    def one_line(r):
        return r.status_code, (r.get_json(silent=True) or {}).get("message")

    ada, ben = browser("ocs_ada"), browser("ocs_ben")
    nothing = {"mission": PC, "title": "Assemble the system", "finished": False, "first_finished_at": None,
               "best_score": None, "runs": 0, "fastest_s": None, "improvement": 0}

    # ---- Not finished
    r = ask(ada)
    check("not finished: 200, the lesson's id and title, and finished is false", r.status_code == 200 and r.get_json() == nothing, said(r))
    r = app.test_client().post("/api/sessions/start", headers={"Authorization": f"OCS {token('ocs_ada')}"}, json={"module": PC})
    check("(ada has started it)", r.status_code == 201, said(r))
    play("ocs_ada", RAM, 100)
    r = ask(ada)
    check("started but not finished, or another lesson finished, is still not finished", r.get_json() == nothing, said(r))

    # ---- Finished
    first = play("ocs_ada", PC, 70, 400)
    r = ask(ada)
    check("finished: 200 with when it was first finished and the best score", r.status_code == 200 and r.get_json() == {
        "mission": PC, "title": "Assemble the system", "finished": True, "first_finished_at": first["completed_at"],
        "best_score": 70, "runs": 1, "fastest_s": 400, "improvement": 0}, said(r))
    play("ocs_ada", PC, 95, 300)
    play("ocs_ada", PC, 40, 500)
    r = ask(ada).get_json()
    check("more runs: the best score is the highest one, and the first time stays",
          (r["finished"], r["first_finished_at"], r["best_score"], r["runs"]) == (True, first["completed_at"], 95, 3), r)
    earlier = play("ocs_ada", PC, 10, 600, played_at=stamp(timedelta(days=2)), sent_at=stamp(timedelta(0)))
    r = ask(ada).get_json()
    check("a run played offline two days ago that arrives now is the first time", r["first_finished_at"] == earlier["played_at"] != first["completed_at"]
          and r["best_score"] == 95, r)
    play("ocs_ben", RAM, 0)
    r = ask(ben, RAM).get_json()
    check("finished with a score of 0 is finished", (r["finished"], r["best_score"]) == (True, 0), r)
    r = ask(ada, "build_computer.no_such_lesson")
    check("an id the game doesn't have: no title, and not finished", r.status_code == 200 and (r.get_json()["title"], r.get_json()["finished"]) == (None, False), said(r))
    r = ask(ada, "Assemble_System")
    check("an id that isn't written like one: 400 that says how", r.status_code == 400 and one_line(r)[1].startswith("lesson must be"), said(r))
    theo = browser("ocs_teacher2")
    ask(theo)  # the first visit makes the account
    with app.app_context():  # from an old backup, which may have no time in it
        number = User.query.filter_by(_uid="ocs_teacher2").first().id
        old = TrainingSession(user_id=number, module=PC)
        old.set_result(1, 100, 60)
        old.completed_at = None
        old.create()
        dated = TrainingSession.completed_now(number, PC, 1, 90, 80).read()["completed_at"]
    r = ask(theo)
    check("a run without a time doesn't stop the answer: finished, with the first time that is known", r.status_code == 200 and
          [r.get_json()[name] for name in ("finished", "first_finished_at", "best_score")] == [True, dated, 80], said(r))

    # ---- One student can't read another's result
    r = ask(ben)
    check("ben, who hasn't finished it, gets his own answer and nothing of ada's", r.status_code == 200 and r.get_json() == nothing, said(r))
    for query in ("?uid=ocs_ada", "?learner_id=ocs_ada", "?user_id=1", "?user=ocs_ada"):
        r = ask(ben, query=query)
        check(f"   also when he adds {query}", r.get_json() == nothing, said(r))
    r = ben.get(f"/api/personalbest/{PC}", headers=PAGE, json={"uid": "ocs_ada", "learner_id": "ocs_ada"})
    check("   also when he names ada in the body", r.get_json() == nothing, said(r))
    r = ask(ben, **{"X-VR-Person": "ocs_ada"})
    check("   and saying the page was opened for ada is a 409 with no result in it", r.status_code == 409
          and r.get_json() == {"message": "Somebody else is signed in now.", "changed_person": True}, said(r))
    r = ben.get("/api/learners/ocs_ada/progress", headers=PAGE)
    check("   and so is the other route that has results: 403", one_line(r) == (403, "You can only see your own progress"), said(r))
    r = ask(browser("ocs_teacher"))
    check("a teacher gets their own answer here too, never a student's", r.status_code == 200 and r.get_json() == nothing, said(r))
    r = ask(ada, **{"X-VR-Person": "ocs_ada"})
    check("(ada's own page still gets hers)", r.status_code == 200 and r.get_json()["best_score"] == 95, said(r))

    # ---- Not signed in, or not allowed
    r = ask(browser())
    check("not signed in to OCS: 401", one_line(r) == (401, "You aren't signed in to OCS."), said(r))
    bad = browser()
    bad.set_cookie(ocs_identity.OCS_COOKIE, "made.up.token")
    r = ask(bad)
    check("a sign-in that isn't real: 401", one_line(r) == (401, "You aren't signed in to OCS."), said(r))
    r = ask(ada, Origin="https://example.com")
    check("asked from another website: 403 and no result", one_line(r) == (403, "This has to come from the OCS website."), said(r))
    r = ask(browser("ocs_guest"))
    check("a guest account: 403", r.status_code == 403 and one_line(r)[1], said(r))
    with app.app_context():
        User.query.filter_by(_uid="ocs_ben").first().deactivate()
    r = ask(ben)
    check("an account that staff switched off: 403 with the reason", one_line(r) == (403, "Your OCS VR account is switched off. Ask your teacher."), said(r))

    # ---- Server busy
    app.extensions["ocs_server"] = ocs_identity.OcsServer(os.environ["OCS_AUTH_URL"])
    ocs.config["MODE"] = "down"
    r = ask(ada)
    check("the sign-in can't be checked right now: 503 that says to try again, and never 'not finished'",
          one_line(r) == (503, "OCS sign-in can't be checked right now. Try again in a minute.") and r.headers["Retry-After"] == "10"
          and "finished" not in r.get_json(), said(r))
    ocs.config["MODE"] = "ok"
    app.extensions["ocs_server"] = ocs_identity.OcsServer(os.environ["OCS_AUTH_URL"])
    check("and a minute later the answer is there again", ask(ada).get_json()["finished"] is True)

    # ---- The page is allowed to ask, in a browser
    r = app.test_client().options(f"/api/personalbest/{PC}", headers={"Origin": PAGE["Origin"], "Access-Control-Request-Method": "GET",
                                                                    "Access-Control-Request-Headers": "x-ocs-account,x-vr-person"})
    allowed = {name.strip().lower() for name in r.headers.get("Access-Control-Allow-Headers", "").split(",")}
    check("the browser may send both headers and the cookie from the website", r.status_code == 200 and {"x-ocs-account", "x-vr-person"} <= allowed
          and r.headers.get("Access-Control-Allow-Origin") == PAGE["Origin"] and r.headers.get("Access-Control-Allow-Credentials") == "true", dict(r.headers))

    server.shutdown()
    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)
    print(f"\n{'All checks passed.' if not _failures else str(len(_failures)) + ' FAILED: ' + '; '.join(_failures)}")
    return 1 if _failures else 0


if __name__ == "__main__":
    sys.exit(main())
