#!/usr/bin/env python3
"""Verify who may use the class routes (api/classroom_api.py): Teachers and Admins only.

Those routes answer with the names of a class's students, so permissions.json keeps them to staff. Making a class
is the one that stays under signed_in there: the route itself already refused everyone else.
A student, a mentor, a guest and a signed-out visitor are refused by each route, also when the student is in the class.
A Teacher can still make a class, add a student and read the class.

Runs against a throwaway SQLite DB, and checksums the real dev DB before and after to prove it was never touched.

Usage:  python scripts/verify/verify_classroom_access.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, logging, os, secrets, sys, tempfile, warnings

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
os.environ.setdefault("SECRET_KEY", "verify-classroom-access")
warnings.filterwarnings("ignore")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Aa1!" + secrets.token_urlsafe(16)  # new every run; the accounts live only in a throwaway database
PEOPLE = (("zz_admin", "Admin"), ("zz_teacher", "Teacher"), ("zz_student", "User"), ("zz_classmate", "User"), ("zz_mentor", "Mentor"),
          ("zz_guest", "Guest"))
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
    import __init__ as pkg
    from sqlalchemy import create_engine
    app, db = pkg.app, pkg.db
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='classrooms-'), 'new.db')}")
    import main  # noqa: F401  registers every model and blueprint
    from model.user import User
    app.config["TESTING"] = True
    logging.disable(logging.CRITICAL)

    with app.app_context():
        db.create_all()
        for uid, role in PEOPLE:
            db.session.add(User(name=f"Name {uid}", uid=uid, password=PASSWORD, role=role))
        db.session.commit()
        for account in User.query.all():
            account.activate()
        ids = {account.uid: account.id for account in User.query.all()}

    def client_for(uid):
        client = app.test_client()
        if uid is not None:
            status = client.post("/api/authenticate", json={"uid": uid, "password": PASSWORD}).status_code
            assert status == 200, f"could not sign in as {uid}: {status}"
        return client

    teacher = client_for("zz_teacher")
    r = teacher.post("/api/classrooms/", json={"name": "Period 1"})
    check("a Teacher makes a class (201)", r.status_code == 201, r.status_code)
    room = (r.get_json() or {}).get("id")
    for uid in ("zz_student", "zz_classmate"):
        r = teacher.post(f"/api/classrooms/{room}/students/{ids[uid]}")
        check(f"a Teacher adds {uid} (201)", r.status_code == 201, r.status_code)
    r = teacher.get(f"/api/classrooms/{room}/students")
    check("a Teacher reads the class's students", r.status_code == 200 and len(r.get_json()) == 2, r.status_code)
    r = client_for("zz_admin").get("/api/classrooms/")
    check("an Admin lists the classes", r.status_code == 200 and len(r.get_json()) == 1, r.status_code)

    routes = [(method, str(rule), str(rule).replace("<int:id>", str(room)).replace("<int:student_id>", str(ids["zz_classmate"])))
              for rule in app.url_map.iter_rules() if str(rule).startswith("/api/classrooms/")
              for method in sorted(rule.methods - {"HEAD", "OPTIONS"})]
    check("the class routes were found", len(routes) == 9, len(routes))
    for uid, status in (("zz_student", 403), ("zz_mentor", 403), ("zz_guest", 403), (None, 401)):
        client = client_for(uid)
        for method, route, url in routes:
            r = client.open(url, method=method, json=None if method == "GET" else {"name": "Changed"})
            body = r.get_data(as_text=True)
            check(f"{uid or 'a signed-out visitor'} is refused {method} {route} ({status})",
                  r.status_code == status and "zz_classmate" not in body, f"{r.status_code} {body[:80]}")
    r = teacher.get(f"/api/classrooms/{room}")
    check("the class is as it was after those requests",
          r.status_code == 200 and r.get_json()["name"] == "Period 1" and len(r.get_json()["students"]) == 2, r.get_data(as_text=True)[:100])

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)

    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
