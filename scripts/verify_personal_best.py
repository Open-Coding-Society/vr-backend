#!/usr/bin/env python3
# This code was generated using Claude (Anthropic).
"""Verify the Personal Best backend (api/personal_best_api.py, model/personal_best.py): signing in,
the mission menu, the checks on a request, and that each learner only sees their own runs.

Part 1 (plumbing) uses a small fake best_by_mission, so it passes without the student's code.
Part 2 runs the student's real best_by_mission on the expected cases. While best_by_mission is not
written it prints TODO for each case; those are not failures. They fail the run only when
best_by_mission exists and gives a wrong answer.

Runs the real app against a throwaway SQLite database with the network blocked, and checksums the
real dev DB before and after to prove it was never touched.

Usage:  python scripts/verify_personal_best.py        (from the flask repo root)
Exit:   0 all plumbing checks passed (and the student cases, if written, are right), 1 otherwise.
"""
import copy, hashlib, logging, os, socket, sys, tempfile
from datetime import timedelta

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(REPO)
sys.path.insert(0, REPO)
os.environ.setdefault("SECRET_KEY", "verify-personal-best")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Verify1!pass"
RAM, CPU, GPU = "build_computer.install_ram", "build_computer.install_cpu", "build_computer.install_gpu"
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        _failures.append(label)


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def fake_best_by_mission(attempts, mission_id):
    """Fixed answer for the plumbing checks: only counts the runs, so the API's wiring is tested
    without giving the student's procedure away."""
    return {"mission": mission_id, "runs": sum(1 for a in attempts if a["mission"] == mission_id),
            "best_score": None, "fastest_s": None, "improvement": 0}


def attempt(mission, score, duration_s, tries=1):
    return {"mission": mission, "score": score, "duration_s": duration_s, "tries": tries,
            "finished_at": "2026-12-09T18:00:00Z"}


# Oldest first, three missions mixed together, like attempts_for gives them.
ATTEMPTS = [
    attempt(RAM, 70, 120, 2),
    attempt(CPU, 90, 60),
    attempt(RAM, 95, 75),
    attempt(RAM, 80, 60, 3),
    attempt(GPU, 50, 200, 4),
]


def main():
    real_before = sha256(REAL_DB) if os.path.exists(REAL_DB) else None

    def no_network(*_args, **_kwargs):
        raise OSError("network blocked by verify_personal_best.py")
    socket.socket.connect = no_network

    from sqlalchemy import create_engine
    from main import app, db  # registers every model and blueprint
    from model.user import User
    from model.training import utcnow
    from model import personal_best
    import api.personal_best_api as personal_best_api
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='personalbest-'), 'new.db')}")
        db.create_all()
    app.config["TESTING"] = True
    app.config["PROPAGATE_EXCEPTIONS"] = False
    logging.disable(logging.CRITICAL)

    real_best_by_mission = personal_best.best_by_mission

    def client_for(uid, role="User"):
        with app.app_context():
            user = User.query.filter_by(_uid=uid).first()
            if user is None:
                user = User(name=f"{uid.title()} Person", uid=uid, password=PASSWORD, role=role).create()
            user.active, user.last_verified = True, utcnow()
            db.session.commit()
        client = app.test_client()
        r = client.post("/api/authenticate", json={"uid": uid, "password": PASSWORD})
        assert r.status_code == 200, f"could not sign in as {uid}: {r.status_code}"
        return client

    def finish(client, mission, score, duration_s, tries=1):
        r = client.post("/api/sessions/complete", json={"module": mission, "attempts": tries,
                                                       "duration_s": duration_s, "score": score})
        assert r.status_code == 201, f"could not finish {mission}: {r.status_code} {r.get_data(as_text=True)[:100]}"

    def said(r, text):
        return text in ((r.get_json() or {}).get("message") or "")

    ada, bob = client_for("ada"), client_for("bob")

    # ── Part 1: plumbing, with a fake best_by_mission ─────────────────────────────────────────
    print("Plumbing (uses a fake best_by_mission)")
    personal_best.best_by_mission = personal_best_api.best_by_mission = fake_best_by_mission

    anonymous = app.test_client()
    for url in ("/api/personalbest/missions", f"/api/personalbest/{RAM}"):
        check(f"GET {url} without signing in is a 401", anonymous.get(url).status_code == 401)

    guest = client_for("visitor", role="Guest")
    check("a guest account is refused (403)", guest.get(f"/api/personalbest/{RAM}").status_code == 403)
    check("a guest cannot list missions either", guest.get("/api/personalbest/missions").status_code == 403)

    r = ada.get("/api/personalbest/missions")
    check("with nothing finished, the mission menu is empty", r.status_code == 200 and r.get_json() == {"missions": []}, r.get_data(as_text=True)[:100])

    for item in ATTEMPTS:
        finish(ada, item["mission"], item["score"], item["duration_s"], item["tries"])
    finish(bob, GPU, 100, 30)
    started = ada.post("/api/sessions/start", json={"module": "build_computer.diagnose_failure"})
    check("(setup) an unfinished session was started", started.status_code == 201, started.status_code)

    r = ada.get("/api/personalbest/missions")
    check("the mission menu lists each finished mission once, sorted, and not the unfinished one",
          r.status_code == 200 and r.get_json() == {"missions": [CPU, GPU, RAM]}, r.get_data(as_text=True)[:200])
    check("bob's menu has only his own mission", bob.get("/api/personalbest/missions").get_json() == {"missions": [GPU]})

    with app.app_context():
        ada_id = User.query.filter_by(_uid="ada").first().id
        listed = personal_best.attempts_for(ada_id)
    check("attempts_for gives ada's five finished runs, oldest first, as plain dicts",
          [{k: a[k] for k in ("mission", "score", "duration_s", "tries")} for a in listed]
          == [{k: a[k] for k in ("mission", "score", "duration_s", "tries")} for a in ATTEMPTS], listed)
    check("each attempt has a finished_at time", all((a.get("finished_at") or "").endswith("Z") for a in listed))

    r = ada.get(f"/api/personalbest/{RAM}")
    check("GET /api/personalbest/<mission> hands the learner's attempts to best_by_mission (200)",
          r.status_code == 200 and (r.get_json() or {}).get("runs") == 3 and (r.get_json() or {}).get("mission") == RAM,
          r.get_data(as_text=True)[:200])
    r = bob.get(f"/api/personalbest/{RAM}")
    check("bob's request only sees bob's runs", r.status_code == 200 and (r.get_json() or {}).get("runs") == 0, r.get_data(as_text=True)[:200])
    for bad in ("Install_RAM", "install ram", "ram!", "a..b", "x" * 129):
        r = ada.get(f"/api/personalbest/{bad}")
        check(f"a mission name like {bad[:20]!r} is a 400", r.status_code == 400 and said(r, "lesson must be"), f"{r.status_code} {r.get_data(as_text=True)[:100]}")

    # while the student's procedure is a stub, the API says so instead of crashing
    personal_best.best_by_mission = personal_best_api.best_by_mission = real_best_by_mission
    try:
        real_best_by_mission([], RAM)
        written = True
    except NotImplementedError:
        written = False
    r = ada.get(f"/api/personalbest/{RAM}")
    if not written:
        check("while best_by_mission is not written the API answers 501",
              r.status_code == 501 and said(r, "best_by_mission is not written yet"), f"{r.status_code} {r.get_data(as_text=True)[:100]}")
    else:
        body = r.get_json() or {}
        check("with the real best_by_mission ada's RAM best is 3 runs, 95, 60 s, +25",
              r.status_code == 200 and (body.get("runs"), body.get("best_score"), body.get("fastest_s"), body.get("improvement")) == (3, 95, 60, 25),
              f"{r.status_code} {r.get_data(as_text=True)[:160]}")

    # A run played offline arrives after a newer one: the list still goes by when they were played.
    cat = client_for("cat")
    def stamp(ago):
        return (utcnow() - ago).strftime("%Y-%m-%dT%H:%M:%SZ")
    finish(cat, RAM, 90, 60)
    r = cat.post("/api/sessions/complete", json={"module": RAM, "attempts": 1, "duration_s": 60, "score": 20,
                                                 "played_at": stamp(timedelta(days=3)), "sent_at": stamp(timedelta(0))})
    with app.app_context():
        runs = personal_best.attempts_for(User.query.filter_by(_uid="cat").first().id)
    check("a run played three days ago that arrives today is the first run, dated when it was played",
          [a["score"] for a in runs] == [20, 90] and runs[0]["finished_at"] == r.get_json()["played_at"], runs)
    if written:
        r = cat.get(f"/api/personalbest/{RAM}")
        check("so the improvement from it is 70, not 0", (r.get_json() or {}).get("improvement") == 70, r.get_data(as_text=True)[:160])

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)

    # ── Part 2: the student's best_by_mission ─────────────────────────────────────────────────
    print("\nbest_by_mission (written by the student)")
    todo = 0

    def student(label, attempts, mission_id, **expected):
        nonlocal todo
        before = copy.deepcopy(attempts)
        try:
            result = real_best_by_mission(attempts, mission_id)
        except NotImplementedError:
            todo += 1
            print(f"TODO  best_by_mission is not written yet   ({label})")
            return
        except Exception as e:  # the student's code crashed: that is a wrong answer
            check(label, False, f"{type(e).__name__}: {e}")
            return
        ok = isinstance(result, dict) and result.get("mission") == mission_id
        ok = ok and all(result.get(key) == want for key, want in expected.items())
        ok = ok and attempts == before  # reading the list must not change it
        check(label, ok, result)

    student("(a) RAM: three runs, best 95, fastest 60 s (not the best run), improved by 25",
            ATTEMPTS, RAM, runs=3, best_score=95, fastest_s=60, improvement=25)
    student("(b) CPU: one run, so it is the first and the best: improvement 0",
            ATTEMPTS, CPU, runs=1, best_score=90, fastest_s=60, improvement=0)
    student("(c) a mission never played: 0 runs, no best, no fastest, improvement 0",
            ATTEMPTS, "build_computer.diagnose_failure", runs=0, best_score=None, fastest_s=None, improvement=0)
    student("(d) an empty list: 0 runs", [], RAM, runs=0, best_score=None, fastest_s=None, improvement=0)
    student("(e) getting worse: first 100, then 40, best 100, improvement 0",
            [attempt(GPU, 100, 90), attempt(GPU, 40, 50)], GPU, runs=2, best_score=100, fastest_s=50, improvement=0)
    student("(f) a score of 0 still counts as a run and as the first score",
            [attempt(CPU, 0, 300), attempt(CPU, 60, 200)], CPU, runs=2, best_score=60, fastest_s=200, improvement=60)
    if todo:
        print(f"({todo} student cases waiting for best_by_mission; they do not count as failures)")

    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
