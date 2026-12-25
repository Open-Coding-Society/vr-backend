#!/usr/bin/env python3
"""Verify that nobody but staff can read another person's account details.

GET /api/user answers with every account, so permissions.json keeps it to Teachers and Admins. This checks that a
student, a mentor, a guest and a signed-out visitor are refused, and that what they do need still works: signing up,
signing in, reading their own account and changing it.
Signing up with a user ID that is taken (POST /api/user and /api/user/guest) must say so and nothing else about that
account, also in an Admin's bulk sign-up. Every other route that reads a user ID from what it is sent is tried with the
classmate's: it may show none of those details and change nothing.
Then it asks every route that can be read, as each of them, about a classmate who has posted, scored and studied, and
looks in each answer for that classmate's email, student ID, grades, exam scores, section or password. It also checks that
opening the home page, signing in and editing an account write no such details to the log.

Runs against a throwaway SQLite DB with the network off, and checksums the real dev DB before and after.

Usage:  python scripts/verify/verify_account_privacy.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import contextlib, hashlib, inspect, io, logging, os, re, secrets, socket, sys, tempfile, warnings

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
os.environ.setdefault("SECRET_KEY", "verify-account-privacy")
warnings.filterwarnings("ignore")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Aa1!" + secrets.token_urlsafe(16)  # new every run; the accounts live only in a throwaway database
PEOPLE = (("zz_admin", "Admin"), ("zz_teacher", "Teacher"), ("zz_student", "User"), ("zz_classmate", "User"),
          ("zz_mentor", "Mentor"), ("zz_guest", "Guest"))
NOT_STAFF = ("zz_student", "zz_mentor", "zz_guest", None)
# The classmate's details, each a word found nowhere else.
SECTION = "ZZSECTION"
SECRETS = {"email": "zzmail@example.invalid", "student ID": "zzsid4711", "grades": "zzgrades", "exam scores": "zzexam"}
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        _failures.append(label)


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def no_network(*_args, **_kwargs):
    raise OSError("the network is off in this check")


def found_in(body, secret_words):
    return [name for name, word in secret_words.items() if word in body]


def main():
    real_before = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    import __init__ as pkg
    from sqlalchemy import create_engine
    app, db = pkg.app, pkg.db
    scratch = tempfile.mkdtemp(prefix="privacy-")
    app.config["GUEST_WINDOW_FILE"] = os.path.join(scratch, "guest_window.json")  # opening the window here opens no real one
    app.config["UPLOAD_FOLDER"] = os.path.join(scratch, "uploads")
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(scratch, 'new.db')}")
    import main  # noqa: F401  registers every model and blueprint
    from model.user import Section, User
    app.config["TESTING"] = True
    app.config["PROPAGATE_EXCEPTIONS"] = False  # a route that breaks answers 500, as on the server
    logging.disable(logging.CRITICAL)
    socket.socket.connect = socket.create_connection = socket.getaddrinfo = no_network

    with app.app_context():
        db.create_all()
        for uid, role in PEOPLE:
            db.session.add(User(name=f"Name {uid}", uid=uid, password=PASSWORD, role=role))
        db.session.commit()
        for account in User.query.all():
            account.activate()
        classmate = User.query.filter_by(_uid="zz_classmate").first()
        classmate.update({"email": SECRETS["email"], "sid": SECRETS["student ID"], "grade_data": {"grade": SECRETS["grades"]},
                          "ap_exam": {"predicted_score": SECRETS["exam scores"]}})
        db.session.add(Section(name="A section only the classmate is in", abbreviation=SECTION))
        db.session.add(Section(name="A section for the bulk sign-up", abbreviation="ZZBULK"))
        db.session.commit()
        classmate.add_section(Section.query.filter_by(_abbreviation=SECTION).first())
        ids = {account.uid: account.id for account in User.query.all()}
        secret_words = {**SECRETS, "password": classmate._password, "section": SECTION}

    def client_for(uid):
        client = app.test_client()
        if uid is not None:
            status = client.post("/api/authenticate", json={"uid": uid, "password": PASSWORD}).status_code
            assert status == 200, f"could not sign in as {uid}: {status}"
        return client

    # ---- The list of accounts
    for uid in ("zz_teacher", "zz_admin"):
        r = client_for(uid).get("/api/user")
        check(f"{uid} reads the list of accounts", r.status_code == 200 and len(r.get_json()) == len(PEOPLE), r.status_code)
        check(f"{uid}'s list has no password", secret_words["password"] not in r.get_data(as_text=True))
    for uid in NOT_STAFF:
        client, who = client_for(uid), uid or "a signed-out visitor"
        for url in ("/api/user", "/api/user?page=1", "/api/user?page=1&per_page=200", "/api/user?uid=zz_classmate"):
            r = client.get(url)
            check(f"{who} is refused GET {url}", r.status_code == (403 if uid else 401) and "zz_classmate" not in r.get_data(as_text=True),
                  f"{r.status_code} {r.get_data(as_text=True)[:80]}")

    # ---- What everyone still needs
    student = client_for("zz_student")
    r = student.get("/api/id")
    check("a student reads their own account", r.status_code == 200 and r.get_json()["uid"] == "zz_student", r.status_code)
    r = student.put("/api/user", json={"name": "New Name", "grade_data": {"grade": "A"}, "ap_exam": {"last_updated": "2027-01-01"}, "role": "Admin"})
    check("a student changes their own account", r.status_code == 200 and r.get_json()["name"] == "New Name", r.status_code)
    own = student.get("/api/id").get_json()
    check("and reads the saved grades and exam scores back", (own["grade_data"], own["ap_exam"]) == ({"grade": "A"}, {"last_updated": "2027-01-01"}), own)
    check("but can't change their own role", own["role"] == "User", own["role"])
    r = student.put("/api/user", json={"uid": "zz_classmate", "name": "Changed"})
    with app.app_context():
        check("nor anybody else's account", User.query.filter_by(_uid="zz_classmate").first().name == "Name zz_classmate", r.status_code)
        db.session.remove()
    from unittest import mock
    with mock.patch("api.user.GitHubUser") as github:
        github.return_value.get.return_value = ({}, 200)
        r = app.test_client().post("/api/user", json={"name": "Fresh Face", "uid": "zz_new", "password": PASSWORD, "email": "new@example.invalid",
                                                     "sid": "12345", "school": "Unknown"})
    check("a new account can sign up", r.status_code == 200 and r.get_json()["uid"] == "zz_new", f"{r.status_code} {r.get_data(as_text=True)[:120]}")

    # ---- Signing up with somebody else's user ID
    def account(uid):
        with app.app_context():
            user = User.query.filter_by(_uid=uid).first()
            details = None if user is None else (user.name, user.email, user.sid, user._password, user.role, str(user.grade_data),
                                                 str(user.ap_exam), sorted(section.abbreviation for section in user.sections))
            people = User.query.count()
            db.session.remove()
            return details, people

    before = account("zz_classmate")
    taken = {"name": "Somebody Else", "uid": "zz_classmate", "password": PASSWORD}
    tries = {"a plain sign-up": taken, "a sign-up with every field": {**taken, "email": "other@example.invalid", "sid": "1", "school": "Unknown", "class": ["CSP"]},
             "a guest's sign-up": {**taken, "accountType": "guest"}, "a mentor's sign-up": {**taken, "accountType": "mentor"},
             "a sign-up with a user ID and nothing else": {"uid": "zz_classmate"}}
    with mock.patch("api.user.GitHubUser") as github:
        github.return_value.get.return_value = ({}, 200)
        for uid in NOT_STAFF:
            client = client_for(uid)
            for what, body in tries.items():
                r = client.post("/api/user", json=body, headers={"X-Bulk": "1", "Referer": "http://localhost/api/users"})
                text = r.get_data(as_text=True)
                check(f"{what} with a taken user ID by {uid or 'a signed-out visitor'}: refused, with nothing about the account",
                      r.status_code in (400, 403, 409) and set(r.get_json()) == {"message"} and not found_in(text, {**secret_words, "name": before[0][0]}),
                      f"{r.status_code} {text[:120]}")
        teacher = client_for("zz_teacher")
        check("a Teacher opens the Guest Window", teacher.post("/api/guest/window", json={"minutes": 60}).status_code == 200)
        r = app.test_client().post("/api/user", json={**taken, "accountType": "guest"})
        check("while the Guest Window is open, a guest's sign-up with a taken user ID shows nothing about the account either",
              r.status_code == 409 and not found_in(r.get_data(as_text=True), secret_words), f"{r.status_code} {r.get_data(as_text=True)[:120]}")
        r = app.test_client().post("/api/user", json={**taken, "accountType": ["guest"]})
        check("nor does one with an account type that isn't text", r.status_code >= 400 and not found_in(r.get_data(as_text=True), secret_words), r.status_code)
        r = app.test_client().post("/api/user", json=taken)
        check("it says the user ID is taken (409)", r.status_code == 409 and r.get_json() == {"message": "User ID zz_classmate already exists. Log in with it to come back."}, r.get_json())
        check("the account is as it was, and no account was added", account("zz_classmate") == before)
        for label, body in (("no user ID", {"name": "No One", "password": PASSWORD}), ("a user ID that is a list", {**taken, "uid": ["zz_classmate"]}),
                            ("a user ID that is a number", {**taken, "uid": 5}), ("a list", [taken]), ("nothing", None)):
            r = app.test_client().post("/api/user", json=body)
            check(f"a sign-up with {label} is refused and shows nothing", r.status_code >= 400 and not found_in(r.get_data(as_text=True), secret_words), r.status_code)

        # An Admin's bulk sign-up makes the new accounts, and says which user IDs were taken
        people = [{"name": "Name zz_classmate", "uid": "zz_classmate", "sections": [{"abbreviation": "ZZBULK", "year": 2027}]},
                  {"name": "Bulk Person", "uid": "zz_bulk", "sections": [{"abbreviation": "ZZBULK", "year": 2027}]}]
        with contextlib.redirect_stdout(io.StringIO()):
            r = client_for("zz_admin").post("/api/users", json=people)
        check("an Admin's bulk sign-up names the user ID that is taken, and nothing about its account",
              r.status_code == 200 and r.get_json() == {"errors": [{"message": "User ID zz_classmate already exists. Log in with it to come back."}]}, r.get_data(as_text=True)[:160])
        check("that account is as it was", account("zz_classmate")[0] == before[0], account("zz_classmate")[0][-1])
        check("and the account that is new is made, with its section", (account("zz_bulk")[0] or ("",))[-1] == ["ZZBULK"], account("zz_bulk")[0])
        for uid in NOT_STAFF:
            r = client_for(uid).post("/api/users", json=people)
            check(f"{uid or 'a signed-out visitor'} can't use the bulk sign-up", r.status_code == (403 if uid else 401), r.status_code)
        check("after a bulk sign-up a taken user ID is refused again", app.test_client().post("/api/user", json=taken).status_code == 409)

    # ---- The guest sign-up has a route of its own
    before = account("zz_classmate")
    for uid in ("zz_teacher", "zz_admin", *NOT_STAFF):
        client = client_for(uid)
        for what, body in (("a user ID and a password", {"uid": "zz_classmate", "password": PASSWORD}), ("every field", {**taken, "email": "x@example.invalid", "class": ["CSP"]})):
            r = client.post("/api/user/guest", json=body)
            check(f"a guest sign-up with {what}, with a taken user ID, by {uid or 'a signed-out visitor'}: 409 and nothing about the account",
                  r.status_code == 409 and r.get_json() == {"message": "User ID zz_classmate already exists. Log in with it to come back."},
                  f"{r.status_code} {r.get_data(as_text=True)[:120]}")
    check("the account is as it was, and no account was added by a guest sign-up", account("zz_classmate") == before)

    # ---- Every other route that can be read
    writer = client_for("zz_classmate")
    made = {
        "a microblog post": writer.post("/api/microblog", json={"content": "Hello from a classmate", "topicPath": "/fake-test/privacy"}),
        "a post": writer.post("/api/post", json={"content": "A post by a classmate", "pageUrl": "/fake-test/privacy", "pageTitle": "ZZ"}),
        "a leaderboard score": writer.post("/api/dynamic/leaderboard", json={"payload": {"user": "zz_classmate", "score": 5}}),
        "a mission score": writer.post("/api/sessions/complete", json={"module": "build_network.switch", "attempts": 1, "duration_s": 5, "score": 80}),
    }
    for what, r in made.items():
        check(f"the classmate made {what}", r.status_code in (200, 201), f"{r.status_code} {r.get_data(as_text=True)[:120]}")

    def address(rule):
        """The rule with the classmate in it: their ID in the text parts and the numbers named for a user, else the first row."""
        def fill(match):
            kind, _, name = match.group(1).rpartition(":")
            if kind == "int":
                return str(ids["zz_classmate"]) if "user" in name or "student" in name else "1"
            return "zz_classmate"
        return re.sub(r"<([^>]+)>", fill, rule)

    rules = sorted({str(rule) for rule in app.url_map.iter_rules() if "GET" in rule.methods} - {"/logout"})
    asked = answered = 0
    seen_classmate = False
    for uid in NOT_STAFF:
        client, leaks = client_for(uid), []
        for rule in rules:
            for query in ("", f"?userId={ids['zz_classmate']}&uid=zz_classmate&page=1&pagePath=/fake-test/privacy"):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    try:
                        r = client.get(address(rule) + query)
                        body = r.get_data(as_text=True)
                    except Exception:  # a route that needs the network, or a file that isn't there
                        continue
                asked += 1
                answered += r.status_code == 200
                seen_classmate = seen_classmate or (r.status_code == 200 and "zz_classmate" in body)
                # The list of all sections is open to everyone, for the sign-up page. It doesn't say who is in them.
                words = {name: word for name, word in secret_words.items() if not (rule == "/api/section" and name == "section")}
                leaks += [f"{rule}{' with a query' if query else ''}: {name}" for name in found_in(body, words)]
        check(f"no route shows {uid or 'a signed-out visitor'} the classmate's email, student ID, grades, exam scores, section or password",
              not leaks, "; ".join(leaks))
    check("the routes were found, asked and some of them answered", len(rules) > 100 and asked > 600 and answered > 100, (len(rules), asked, answered))
    check("and some answers were about the classmate, so there was something to find", seen_classmate)

    # ---- Every route that reads a user ID from what it is sent
    reads_an_id = re.compile(r"""['"](uid|user_id|userId|username|user|github_id)['"]""")

    def handler(rule, method):
        view = app.view_functions[rule.endpoint]
        view = getattr(view, "view_class", None) and getattr(view.view_class, method.lower(), None) or view
        return inspect.getsource(inspect.unwrap(view))

    writes = sorted({(str(rule), method) for rule in app.url_map.iter_rules() for method in rule.methods & {"POST", "PUT", "PATCH"}
                     if reads_an_id.search(handler(rule, method))})
    who_is_it = {"uid": "zz_classmate", "username": "zz_classmate", "user": "zz_classmate", "github_id": "zz_classmate",
                 "user_id": ids["zz_classmate"], "userId": ids["zz_classmate"], "id": ids["zz_classmate"]}
    bodies = ({"uid": "zz_classmate"}, {"uid": "zz_classmate", "password": PASSWORD + "x"}, {"user_id": ids["zz_classmate"]},
              {**who_is_it, "name": "Somebody Else", "email": "other@example.invalid", "password": PASSWORD + "x", "role": "Admin"})
    before = account("zz_classmate")[0]
    for uid in NOT_STAFF:
        leaks, changes = [], []
        for rule, method in writes:
            client = client_for(uid)  # a new sign-in each time, because one of these signs people out
            for number, body in enumerate(bodies, 1):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    try:
                        text = client.open(address(rule), method=method, json=body).get_data(as_text=True)
                    except Exception:  # a route that needs the network
                        continue
                leaks += [f"{method} {rule} (body {number}): {name}" for name in found_in(text, secret_words)]
            if account("zz_classmate")[0] != before:
                changes.append(f"{method} {rule}")
                before = account("zz_classmate")[0]
        check(f"no route that takes a user ID shows {uid or 'a signed-out visitor'} the classmate's details", not leaks, "; ".join(leaks))
        check("or changes the classmate's account", not changes, "; ".join(changes))
    check("those routes were found, both sign-ups among them",
          len(writes) > 10 and {("/api/user", "POST"), ("/api/user/guest", "POST")} <= set(writes), writes)

    # ---- The log
    admin, log = app.test_client(), io.StringIO()
    admin.post("/login", data={"username": "zz_admin", "password": PASSWORD})  # the server's own pages have their own sign-in
    with app.app_context():
        own_hash = User.query.filter_by(_uid="zz_admin").first()._password
        db.session.remove()
    changed = "Bb2!" + secrets.token_urlsafe(12)
    with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        home = admin.get("/").status_code
        edit = admin.put("/update_user/zz_classmate", json={"name": "Name zz_classmate", "password": changed}).status_code
    signing_in = io.StringIO()
    with contextlib.redirect_stdout(signing_in), contextlib.redirect_stderr(signing_in):
        r = app.test_client().post("/api/authenticate", json={"uid": "zz_student", "password": PASSWORD})
    cookie = next((h for h in r.headers.getlist("Set-Cookie") if h.startswith(app.config["JWT_TOKEN_NAME"] + "=")), "")
    token = cookie.partition("=")[2].split(";")[0]
    check("signing in sets the login token as a cookie", r.status_code == 200 and token.count(".") == 2, r.status_code)
    check("signing in writes neither that token, nor a part of it, nor the password to the log",
          not any(part in signing_in.getvalue() for part in (*token.split("."), PASSWORD)), f"{len(signing_in.getvalue())} characters written")
    check("the home page and editing an account answer", (home, edit) == (200, 200), (home, edit))
    check("opening the home page doesn't write the visitor's password to the log", own_hash not in log.getvalue())
    check("editing an account doesn't write the new password to the log", changed not in log.getvalue())

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)

    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
