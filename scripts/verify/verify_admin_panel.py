#!/usr/bin/env python3
"""Verify the admin panel API (api/admin_panel_api.py) and the section edit route (PUT /api/section).

  * A Teacher or Admin gets every account; anyone else gets only their own, with no action allowed.
  * For every pair of caller and account, the actions listed are the buttons Flask's own User Management
    page (/users/table2) draws, so the website's panel and that page can't drift apart.
  * Only an Admin resets a password. It becomes the default one, and the account's old sign-in stops working.
    Another website's form can't reset one with an Admin's cookie.
  * Only an Admin edits a section, and a missing, short or repeated value is refused.

Runs against a throwaway SQLite DB, and checksums the real dev DB before and after to prove it was never touched.

Usage:  python scripts/verify/verify_admin_panel.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, logging, os, re, secrets, sys, tempfile, warnings

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
os.environ.setdefault("SECRET_KEY", "verify-admin-panel")
warnings.filterwarnings("ignore")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Aa1!" + secrets.token_urlsafe(16)  # new every run; the accounts live only in a throwaway database
PEOPLE = (("zz_admin", "Admin"), ("zz_admin2", "Admin"), ("zz_teacher", "Teacher"), ("zz_student", "User"),
          ("zz_mentor", "Mentor"), ("zz_idle", "User"))
# The class each of the Flask page's buttons has, and the action it stands for.
BUTTONS = {"edit-btn": "change_role", "delete-btn": "delete", "reset-password-btn": "reset_password",
           'data-action="verify"': "verify", 'data-action="deactivate"': "deactivate"}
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
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='admin-panel-'), 'new.db')}")
    import main  # noqa: F401  registers every model and blueprint
    from model.user import Section, User
    app.config["TESTING"] = True
    logging.disable(logging.CRITICAL)

    with app.app_context():
        db.create_all()
        for uid, role in PEOPLE:
            db.session.add(User(name=f"Name {uid}", uid=uid, password=PASSWORD, role=role))
        db.session.add(Section(name="Computer Science Principles", abbreviation="CSP"))
        db.session.add(Section(name="Computer Science A", abbreviation="CSA"))
        db.session.commit()
        for account in User.query.filter(User._uid != "zz_idle"):
            account.activate()
        User.query.filter_by(_uid="zz_idle").first().deactivate()
        csp = Section.query.filter_by(_abbreviation="CSP").first().id

    def signed_in(uid, password=PASSWORD):
        """A client signed in as the website signs in: with the token in a cookie, and no Flask session."""
        c = app.test_client()
        return c, c.post("/api/authenticate", json={"uid": uid, "password": password}).status_code

    def flask_page_actions(uid):
        """{account uid: the actions its row on /users/table2 has a button for} for one signed-in caller."""
        c = app.test_client()
        c.post("/login", data={"username": uid, "password": PASSWORD})
        rows = re.findall(r'<tr id="user-\d+".*?</tr>', c.get("/users/table2").get_data(as_text=True), re.S)
        return {re.findall(r"<td>(.*?)</td>", row, re.S)[1]: {action for mark, action in BUTTONS.items() if mark in row} for row in rows}

    # ---- who sees what
    check("accounts: a caller with no account is refused with 401", app.test_client().get("/api/admin/accounts").status_code == 401)
    for uid, role in PEOPLE[:5]:
        c, _ = signed_in(uid)
        body = c.get("/api/admin/accounts").get_json()
        shown = {row["uid"]: {name for name, allowed in row["actions"].items() if allowed and name != "verify_prompt_days"}
                 for row in body["accounts"]}
        check(f"accounts: {uid} ({role}) sees the rows and actions Flask's own page shows", shown == flask_page_actions(uid),
              f"{shown} != {flask_page_actions(uid)}")
        expected = len(PEOPLE) if role in ("Admin", "Teacher") else 1
        check(f"accounts: {uid} sees {expected}", len(shown) == expected, str(len(shown)))
        check(f"accounts: no password is sent to {uid}", "password" not in str([list(row) for row in body["accounts"]]))
    c, _ = signed_in("zz_teacher")
    check("roles: a Teacher cannot give the Admin role", "Admin" not in c.get("/api/admin/accounts").get_json()["role_options"])
    c, _ = signed_in("zz_admin")
    check("roles: an Admin can", "Admin" in c.get("/api/admin/accounts").get_json()["role_options"])
    check("guest window: closed, with the longest it may open for",
          c.get("/api/admin/accounts").get_json()["guest_window"] == {"closes_at": None, "max_minutes": 180})

    # ---- resetting a password
    for uid in ("zz_teacher", "zz_student"):
        c, _ = signed_in(uid)
        check(f"reset: {uid} is refused with 403", c.post("/api/admin/accounts/zz_mentor/reset-password", json={}).status_code == 403)
    mentor, _ = signed_in("zz_mentor")
    admin, _ = signed_in("zz_admin")
    check("reset: an account that does not exist is 404", admin.post("/api/admin/accounts/zz_nobody/reset-password", json={}).status_code == 404)
    check("reset: a form sent by another website is refused with 415, even with an Admin's cookie",
          admin.post("/api/admin/accounts/zz_mentor/reset-password", data={"a": "b"}).status_code == 415
          and signed_in("zz_mentor")[1] == 200)
    check("reset: an Admin resets a password", admin.post("/api/admin/accounts/zz_mentor/reset-password", json={}).status_code == 200)
    check("reset: the old password no longer works", signed_in("zz_mentor")[1] == 401)
    check("reset: the default one does", signed_in("zz_mentor", app.config["DEFAULT_PASSWORD"])[1] == 200)
    check("reset: and the account's earlier sign-in is refused", mentor.get("/api/id").status_code == 401)

    # ---- editing a section
    good = {"id": csp, "name": "AP CSP", "abbreviation": "APCSP"}
    check("section: a caller with no account is refused with 401", app.test_client().put("/api/section", json=good).status_code == 401)
    teacher, _ = signed_in("zz_teacher")
    check("section: a Teacher is refused with 403", teacher.put("/api/section", json=good).status_code == 403)
    for label, change, status in (("an id that does not exist", {"id": 999}, 404), ("no id", {"id": None}, 404), ("an id of true", {"id": True}, 404),
                                  ("a one-letter name", {"name": "A"}, 400), ("no abbreviation", {"abbreviation": None}, 400),
                                  ("another section's abbreviation", {"abbreviation": "CSA"}, 400)):
        r = admin.put("/api/section", json={**good, **change})
        check(f"section: {label} is refused with {status}", r.status_code == status, str(r.status_code))
    r = admin.put("/api/section", json=good)
    check("section: an Admin edits its name and abbreviation", r.status_code == 200 and r.get_json() == good, str(r.get_json()))
    check("section: and the change is saved", good in admin.get("/api/section").get_json())

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)
    print(f"\n{len(_failures)} failed" if _failures else "\nall checks passed")
    sys.exit(1 if _failures else 0)


main()
