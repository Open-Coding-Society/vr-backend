#!/usr/bin/env python3
# This code was generated using Claude (Anthropic).
"""Verify the VR game's mission list (model/vr_missions.py, api/vr_missions_api.py,
scripts/make_vr_missions.py): the list itself, the functions other code uses, who may read it, and that
a damaged list stops the app at startup.

Runs the real app against a throwaway SQLite database with the network blocked, and checksums the real dev DB before
and after to prove it was never touched. `python scripts/make_vr_missions.py --check <path to vr-game>` compares the
list with the game.

Usage:  python scripts/verify/verify_vr_missions.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, logging, os, socket, sys, tempfile

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
os.environ.setdefault("SECRET_KEY", "verify-vr-missions")
REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Verify1!pass"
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
        raise OSError("network blocked by verify_vr_missions.py")
    socket.socket.connect = no_network

    from sqlalchemy import create_engine
    from main import app, db
    from model import vr_missions
    from model.user import User
    from model.training import utcnow
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='vr-missions-'), 'new.db')}")
        db.create_all()
    app.config["TESTING"] = True
    logging.disable(logging.CRITICAL)

    missions = vr_missions.get_missions()
    ids = [m["id"] for m in missions]
    # These counts are the game's today: when it gains or loses a mission, change them with the list.
    check("the game has 30 missions", len(ids) == 30 and len(set(ids)) == 30, len(ids))
    check("every id is its module's id and a name", all(m["id"].startswith(m["module"] + ".") for m in missions))
    check("every mission has a title, a description and a module title", all(m["title"] and m["description"] and m["module_title"] for m in missions))
    check("chapter is irl, cloud or empty", {m["chapter"] for m in missions} == {"irl", "cloud", ""}, {m["chapter"] for m in missions})
    check("22 missions are in IRL and 5 in Cloud", [sum(m["chapter"] == c for m in missions) for c in ("irl", "cloud")] == [22, 5])

    check("is_mission knows one", vr_missions.is_mission("build_network.switch"))
    for wrong in ("build_network.introduce_switch", "", None, 7, ["build_network.switch"], {"id": 1}, "BUILD_NETWORK.SWITCH"):
        check(f"is_mission says no to {wrong!r}", vr_missions.is_mission(wrong) is False and vr_missions.find(wrong) is None and vr_missions.title_of(wrong) is None)
    check("title_of gives the game's title", vr_missions.title_of("setup_pc.unbox") == next(m["title"] for m in missions if m["id"] == "setup_pc.unbox"))
    missions[0]["title"] = "changed"
    vr_missions.find(ids[1])["title"] = "changed"
    check("a caller can't change the list", vr_missions.get_missions()[0]["title"] != "changed" and vr_missions.title_of(ids[1]) != "changed")

    good = vr_missions.get_missions()
    broken = {"an id twice": good + [dict(good[0])], "no missions": [], "not a list": {}, "a missing field": [{k: v for k, v in good[0].items() if k != "topic"}],
              "a bad id": [{**good[0], "id": "Build Network"}], "no title": [{**good[0], "title": ""}], "a title of spaces": [{**good[0], "title": "  "}],
              "an id ending in a new line": [{**good[0], "id": good[0]["id"] + "\n"}], "another module's id": [{**good[0], "module": "cloud"}], "text for a mission": ["x"]}
    for label, data in broken.items():
        try:
            vr_missions._check({"missions": data})
            stopped = ""
        except ValueError as why:
            stopped = str(why)
        check(f"a list with {label} stops the app, naming the file", stopped.startswith("vr_missions.json"), stopped)

    for label, data in (("a file with no missions in it", {"game_commit": "x"}), ("a file that is a list", good)):
        try:
            vr_missions._check(data)
            stopped = ""
        except ValueError as why:
            stopped = str(why)
        check(f"{label} stops the app, naming the file", stopped.startswith("vr_missions.json"), stopped)

    anonymous = app.test_client()
    r = anonymous.get("/api/vr/missions")
    check("signed out it is a 401", r.status_code == 401, r.status_code)
    for uid, role in (("ada", "User"), ("teach", "Teacher"), ("boss", "Admin")):
        with app.app_context():
            user = User(name=uid.title(), uid=uid, password=PASSWORD, role=role).create()
            user.active, user.last_verified = True, utcnow()
            db.session.commit()
        client = app.test_client()
        client.post("/api/authenticate", json={"uid": uid, "password": PASSWORD})
        r = client.get("/api/vr/missions")
        body = r.get_json()
        check(f"a signed-in {role} gets the list, inside an object and in the game's order",
              r.status_code == 200 and isinstance(body, dict) and [m["id"] for m in body["missions"]] == ids, r.status_code)
    r = client.post("/api/vr/missions", json={})
    check("it can only be read", r.status_code == 405, r.status_code)

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)

    print("\n" + ("ALL PASSED" if not _failures else f"{len(_failures)} FAILED"))
    return 1 if _failures else 0


if __name__ == "__main__":
    sys.exit(main())
