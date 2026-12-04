#!/usr/bin/env python3
# This code was generated using Claude (Anthropic).
"""Verify the PC Build Checker backend (api/pc_build_api.py, model/pc_build.py): the parts list, the
checks on a request, saving, listing and deleting builds, and the backup export and import.

Part 1 (plumbing) uses a small fake check_build, so it passes without the student's code.
Part 2 runs the student's real check_build on the expected cases. While check_build is not written
it prints TODO for each case; those are not failures. They fail the run only when check_build
exists and gives a wrong answer.

Runs the real app against a throwaway SQLite database with the network blocked, and checksums the
real dev DB before and after to prove it was never touched.

Usage:  python scripts/verify_pc_build.py        (from the flask repo root)
Exit:   0 all plumbing checks passed (and the student cases, if written, are right), 1 otherwise.
"""
import hashlib, logging, os, socket, sys, tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(REPO)
sys.path.insert(0, REPO)
os.environ.setdefault("SECRET_KEY", "verify-pc-build")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Verify1!pass"
STARTER = ["cpu_starter", "board_starter", "ram_starter", "gpu_starter", "storage_starter", "psu_starter"]
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        _failures.append(label)


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def fake_check_build(parts):
    """Fixed answer for the plumbing checks: the score is 100 less 20 per part missing from six."""
    problems = [f"Missing part {n}." for n in range(6 - len(parts))]
    return {"score": max(0, 100 - 20 * len(problems)), "compatible": not problems,
            "problems": problems, "watts_needed": 400}


def main():
    real_before = sha256(REAL_DB) if os.path.exists(REAL_DB) else None

    def no_network(*_args, **_kwargs):
        raise OSError("network blocked by verify_pc_build.py")
    socket.socket.connect = no_network

    from sqlalchemy import create_engine
    from main import app, db  # registers every model and blueprint
    from model.user import User
    from model import pc_build
    from model.pc_build import PcBuild, utcnow
    import api.pc_build_api as pc_build_api
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='pcbuild-'), 'new.db')}")
        db.create_all()
    app.config["TESTING"] = True
    app.config["PROPAGATE_EXCEPTIONS"] = False
    logging.disable(logging.CRITICAL)

    real_check_build = pc_build.check_build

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

    def rows(uid=None):
        with app.app_context():
            query = PcBuild.query
            if uid:
                query = query.filter_by(user_id=User.query.filter_by(_uid=uid).first().id)
            return query.count()

    def said(r, text):
        return text in ((r.get_json() or {}).get("message") or "")

    ada, bob = client_for("ada"), client_for("bob")

    # ── Part 1: plumbing, with a fake check_build ─────────────────────────────────────────────
    print("Plumbing (uses a fake check_build)")
    pc_build.check_build = pc_build_api.check_build = fake_check_build

    anonymous = app.test_client()
    for method, url in (("GET", "/api/pcbuild/parts"), ("POST", "/api/pcbuild/check"),
                        ("GET", "/api/pcbuild"), ("DELETE", "/api/pcbuild/1")):
        r = anonymous.open(url, method=method, json={"name": "x", "parts": STARTER})
        check(f"{method} {url} without signing in is a 401", r.status_code == 401, r.status_code)

    guest = client_for("visitor", role="Guest")
    r = guest.post("/api/pcbuild/check", json={"name": "Guest PC", "parts": STARTER})
    check("a guest account is refused (403) and nothing is saved", r.status_code == 403 and rows() == 0, f"{r.status_code} {rows()}")
    check("a guest cannot list parts either", guest.get("/api/pcbuild/parts").status_code == 403)

    r = ada.get("/api/pcbuild/parts")
    data = r.get_json() or {}
    parts = data.get("parts", [])
    check("GET /parts lists the six types", r.status_code == 200 and data.get("types") == ["cpu", "motherboard", "ram", "gpu", "storage", "psu"], data.get("types"))
    check("GET /parts lists 18 parts, three of each type, each with an id",
          len(parts) == 18 and all(p.get("id") for p in parts)
          and all(sum(1 for p in parts if p["type"] == t) == 3 for t in data.get("types", [])), len(parts))
    check("each part has id, type, name and tier", all({"id", "type", "name", "tier"} <= set(p) for p in parts))
    check("parts_from_ids returns the parts and raises ValueError on an unknown id",
          [p["id"] for p in pc_build.parts_from_ids(["gpu_high", "cpu_mid"])] == ["gpu_high", "cpu_mid"]
          and _raises(ValueError, pc_build.parts_from_ids, ["nope"]))

    bad = (("a missing name", {"parts": STARTER}, "name"),
           ("an empty name", {"name": "", "parts": STARTER}, "name"),
           ("a blank name", {"name": "   ", "parts": STARTER}, "name"),
           ("a name of 61 characters", {"name": "n" * 61, "parts": STARTER}, "name"),
           ("a name that is a number", {"name": 5, "parts": STARTER}, "name"),
           ("no parts", {"name": "PC"}, "parts"),
           ("parts that is not a list", {"name": "PC", "parts": "cpu_starter"}, "parts"),
           ("an empty list of parts", {"name": "PC", "parts": []}, "parts"),
           ("seven parts", {"name": "PC", "parts": STARTER + ["cpu_mid"]}, "parts"),
           ("an unknown part id", {"name": "PC", "parts": ["cpu_starter", "cpu_ultra"]}, "parts"),
           ("a part id that is a number", {"name": "PC", "parts": [3]}, "parts"),
           ("a duplicate part id", {"name": "PC", "parts": ["cpu_starter", "cpu_starter"]}, "parts"))
    for label, body, field in bad:
        r = ada.post("/api/pcbuild/check", json=body)
        check(f"checking with {label} is a 400 naming {field}", r.status_code == 400 and said(r, field), f"{r.status_code} {r.get_data(as_text=True)[:100]}")
    check("the refused requests saved nothing", rows() == 0, rows())

    r = ada.post("/api/pcbuild/check", json={"name": "  Starter PC  ", "parts": STARTER})
    saved = r.get_json() or {}
    check("a good build is a 201 with the fake result stored",
          r.status_code == 201 and saved.get("name") == "Starter PC" and saved.get("parts") == STARTER and saved.get("score") == 100
          and saved.get("compatible") is True and saved.get("problems") == [] and saved.get("uid") == "ada" and saved.get("id"),
          r.get_data(as_text=True)[:200])
    check("created_at is set by the server", (saved.get("created_at") or "").endswith("Z"), saved.get("created_at"))
    r = ada.post("/api/pcbuild/check", json={"name": "Half PC", "parts": STARTER[:4]})
    half = r.get_json() or {}
    check("a build with problems is saved with them", r.status_code == 201 and half.get("score") == 60 and half.get("compatible") is False and len(half.get("problems", [])) == 2, r.get_data(as_text=True)[:200])
    bob.post("/api/pcbuild/check", json={"name": "Bob PC", "parts": STARTER})

    r = ada.get("/api/pcbuild")
    listed = r.get_json()
    check("GET /api/pcbuild lists only your own builds, newest first",
          r.status_code == 200 and [b["name"] for b in listed] == ["Half PC", "Starter PC"], listed)
    check("bob sees only his own", [b["name"] for b in bob.get("/api/pcbuild").get_json()] == ["Bob PC"])

    r = bob.delete(f"/api/pcbuild/{saved['id']}")
    check("deleting someone else's build is a 403 and it stays", r.status_code == 403 and rows("ada") == 2, f"{r.status_code} {rows('ada')}")
    r = ada.delete("/api/pcbuild/99999")
    check("deleting a build that does not exist is a 404", r.status_code == 404, r.status_code)
    r = ada.delete(f"/api/pcbuild/{saved['id']}")
    check("deleting your own build works (200)", r.status_code == 200 and rows("ada") == 1, f"{r.status_code} {rows('ada')}")

    # the real stub raises, so the API answers 501
    pc_build.check_build = pc_build_api.check_build = real_check_build
    try:
        real_check_build([])
        written = True
    except NotImplementedError:
        written = False
    if not written:
        before = rows()
        r = ada.post("/api/pcbuild/check", json={"name": "Real PC", "parts": STARTER})
        check("while check_build is not written the API answers 501 and saves nothing",
              r.status_code == 501 and (r.get_json() or {}).get("message") == "check_build is not written yet" and rows() == before, f"{r.status_code} {r.get_data(as_text=True)[:100]}")
    else:
        print("SKIP  the 501 check: check_build is written now")
    pc_build.check_build = pc_build_api.check_build = fake_check_build

    # migration: counted, exported and imported like every other table (README, "Adding a new model?")
    admin = client_for("boss", role="Admin")
    r = admin.get("/api/export/counts")
    check("/api/export/counts includes pc_builds", (r.get_json() or {}).get("counts", {}).get("pc_builds") == 2, r.get_data(as_text=True)[:160])
    r = ada.get("/api/export/pc_builds")
    check("exporting builds needs an Admin (403 for a user)", r.status_code == 403, r.status_code)
    r = admin.get("/api/export/pc_builds")
    exported = (r.get_json() or {}).get("pc_builds", [])
    check("an Admin exports every build with its owner's uid", r.status_code == 200 and len(exported) == 2 and {b["uid"] for b in exported} == {"ada", "bob"}, r.get_data(as_text=True)[:160])
    check("/api/export/all carries them too", len((admin.get("/api/export/all").get_json() or {}).get("pc_builds", [])) == 2)
    r = admin.post("/api/export/import/pc_builds", json={"pc_builds": exported})
    stats = (r.get_json() or {}).get("pc_builds", {})
    check("importing builds that are already here skips them all", (stats.get("imported"), stats.get("skipped"), stats.get("failed")) == (0, 2, 0) and rows() == 2, stats)
    with app.app_context():
        PcBuild.query.delete()
        db.session.commit()
    orphan = {**exported[0], "uid": "gone"}
    r = admin.post("/api/export/import/pc_builds", json={"pc_builds": exported + [orphan]})
    stats = (r.get_json() or {}).get("pc_builds", {})
    check("importing into an empty table restores every build; one whose owner is gone is reported as failed",
          (stats.get("imported"), stats.get("skipped"), stats.get("failed")) == (2, 0, 1) and rows() == 2, stats)
    r = admin.get("/api/export/pc_builds")
    strip = lambda rows_: sorted(({k: v for k, v in b.items() if k != "id"} for b in rows_), key=lambda b: b["name"])
    check("the restored builds equal the exported ones, times included",
          strip((r.get_json() or {}).get("pc_builds", [])) == strip(exported))
    r = admin.post("/api/export/import/pc_builds", json={"pc_builds": exported})
    check("importing the same rows again still skips them", ((r.get_json() or {}).get("pc_builds", {}).get("skipped")) == 2 and rows() == 2)
    r = admin.post("/api/export/import", json={"pc_builds": exported})
    check("/api/export/import takes them as well (all skipped here)", ((r.get_json() or {}).get("results", {}).get("pc_builds", {}).get("skipped")) == 2, r.get_data(as_text=True)[:200])
    r = ada.post("/api/export/import/pc_builds", json={"pc_builds": exported})
    check("importing needs an Admin (403 for a user)", r.status_code == 403, r.status_code)

    with app.app_context():
        User.query.filter_by(_uid="ada").first().delete()
        check("deleting an account deletes its builds", PcBuild.query.filter_by(name="Starter PC").count() + PcBuild.query.filter_by(name="Half PC").count() == 0)

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)

    # ── Part 2: the student's check_build ─────────────────────────────────────────────────────
    print("\ncheck_build (written by the student)")
    pc_build.check_build = real_check_build
    todo = 0

    def student(label, ids, **expected):
        nonlocal todo
        try:
            result = pc_build.check_build(pc_build.parts_from_ids(ids))
        except NotImplementedError:
            todo += 1
            print(f"TODO  check_build is not written yet   ({label})")
            return
        except Exception as e:  # the student's code crashed: that is a wrong answer
            check(label, False, f"{type(e).__name__}: {e}")
            return
        problems = result.get("problems", []) if isinstance(result, dict) else []
        ok = isinstance(result, dict)
        for key, want in expected.items():
            if key == "problem_count":
                ok = ok and len(problems) == want
            elif key == "missing":
                ok = ok and sum(1 for p in problems if str(p).startswith("Missing a ")) == want
            else:
                ok = ok and result.get(key) == want
        check(label, ok, result)

    student("(a) the starter build is fine: 100, compatible, no problems, 400 watts", STARTER,
            score=100, compatible=True, problem_count=0, watts_needed=400)
    student("(b) cpu_mid on board_starter: one socket problem, score 80",
            ["cpu_mid"] + STARTER[1:], problem_count=1, score=80, compatible=False)
    student("(c) ram_mid (DDR5) on board_starter: one RAM problem, score 80",
            ["cpu_starter", "board_starter", "ram_mid", "gpu_starter", "storage_starter", "psu_starter"],
            problem_count=1, score=80)
    student("(d) gpu_high with psu_mid: plug and watts problems, score 60, 950 watts",
            ["cpu_starter", "board_starter", "ram_starter", "gpu_high", "storage_starter", "psu_mid"],
            problem_count=2, score=60, watts_needed=950)
    student("(e) only cpu_starter: five Missing problems, score 0", ["cpu_starter"], problem_count=5, missing=5, score=0)
    student("(f) the high build: score 100, 1100 watts",
            ["cpu_high", "board_high", "ram_high", "gpu_high", "storage_high", "psu_high"], score=100, watts_needed=1100)
    if todo:
        print(f"({todo} student cases waiting for check_build; they do not count as failures)")

    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


def _raises(error, func, *args):
    try:
        func(*args)
    except error:
        return True
    return False


if __name__ == "__main__":
    main()
