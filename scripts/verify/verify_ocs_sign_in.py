#!/usr/bin/env python3
"""Verify the sign-in with an OCS account (api/ocs_identity.py): who a request is, what every way to cheat gets, and what
happens when the OCS server is slow, gone or strange.

Runs the real app against a throwaway SQLite database, and scripts/ocs_stand_in.py as the OCS server on this computer. No
other address can be reached. The real dev database is checksummed before and after, to prove it was never touched.

Usage:  python scripts/verify/verify_ocs_sign_in.py        (from the flask repo root; about half a minute)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, logging, os, secrets, socket, subprocess, sys, tempfile, threading, time, warnings

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "scripts"))
os.environ.update(SECRET_KEY="verify-ocs-sign-in", JWT_TOKEN_NAME="jwt_vr", SESSION_COOKIE_NAME="sess_vr", IS_PRODUCTION="false",
                  OCS_VR_TEACHERS=" Ocs_Ben , somebody_else")
os.environ.pop("DB_ENDPOINT", None)
warnings.filterwarnings("ignore")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Aa1!" + secrets.token_urlsafe(16)  # new every run; the accounts live only in a throwaway database
CANT_CHECK = "OCS sign-in can't be checked right now. Try again in a minute."
BROWSER = {"X-OCS-Account": "1"}
HERE = "http://localhost:4500"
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
            raise OSError(f"network blocked by verify_ocs_sign_in.py: {address}")
        return connect(self, address)
    socket.socket.connect = this_computer_only

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    from werkzeug.serving import make_server
    from flask import Flask, redirect
    import ocs_stand_in
    people = (*ocs_stand_in.PEOPLE,
              ocs_stand_in.person(120, "zz_admin", "Not The Admin"), ocs_stand_in.person(121, "ZZ_Teacher", "Not The Teacher"),
              ocs_stand_in.person(122, "zz_student", "Not The Student"), ocs_stand_in.person(123, "ocs_both", "Bo Both", "Teacher"))
    ocs = ocs_stand_in.create_app(people)
    server = make_server("127.0.0.1", 0, ocs, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["OCS_AUTH_URL"] = f"http://127.0.0.1:{server.server_port}"

    import __init__ as pkg
    from sqlalchemy import create_engine, text
    app, db = pkg.app, pkg.db
    with app.app_context():
        path = os.path.join(tempfile.mkdtemp(prefix="ocs-sign-in-"), "people.db")
        db.engines[None] = create_engine(f"sqlite:///{path}")
    import main  # noqa: F401  registers every model and blueprint
    from api import ocs_identity
    from model import permissions
    from model.ocs_link import OcsLink
    from model.user import User
    app.config["PROPAGATE_EXCEPTIONS"] = False
    logged = []

    class Kept(logging.Handler):
        def emit(self, record):
            logged.append(self.format(record))
    for name in (None, app.logger.name, "urllib3"):
        logging.getLogger(name).addHandler(Kept())
        logging.getLogger(name).setLevel(logging.DEBUG)

    with app.app_context():
        db.create_all()
        for uid, role in (("zz_admin", "Admin"), ("zz_teacher", "Teacher"), ("zz_student", "User")):
            User(name=f"VR {uid}", uid=uid, password=PASSWORD, role=role).create().activate()

    def forget(token=None):
        """As if the last question was long ago."""
        app.extensions["ocs_server"] = ocs_identity.OcsServer(os.environ["OCS_AUTH_URL"])

    def token(uid, expired=False):
        return ocs.test_client().get(f"/stand-in/token/{uid}" + ("?expired=1" if expired else "")).get_json()["token"]

    def mode(name, seconds=8):
        ocs.config.update(MODE=name, SECONDS=seconds)

    def browser(uid=None, vr=None):
        """A browser that is signed in to OCS as uid, and to this server as vr."""
        client = app.test_client()
        if vr:
            assert client.post("/api/authenticate", json={"uid": vr, "password": PASSWORD}).status_code == 200
        if uid:
            client.set_cookie(ocs_identity.OCS_COOKIE, token(uid))
        return client

    def game(uid):
        return {"Authorization": f"OCS {token(uid)}"}

    def in_db(query, **values):
        with app.app_context():
            with db.engine.connect() as connection:
                return connection.execute(text(query), values).fetchall()

    def accounts():
        return in_db("SELECT _uid, _name, _role, _password, token_version, active FROM users ORDER BY id")

    def said(r):
        return f"{r.status_code} {r.get_data(as_text=True)[:200]}"

    before = accounts()

    # ---- Who it is
    r = browser("ocs_ada").get("/api/id", headers=BROWSER)
    me = r.get_json()
    check("a browser that is signed in to OCS is let in at once, with a new account", r.status_code == 200
          and (me["uid"], me["ocs_uid"], me["name"], me["role"], me["uid_taken"], me["joined_uids"]) == ("ocs_ada", "ocs_ada", "Ada Example", "User", False, []), said(r))
    check("the answer keeps today's shape, without a password", {"id", "uid", "name", "email", "role", "is_admin", "is_teacher", "limited", "sections", "active"} <= set(me)
          and "password" not in me, sorted(me))
    again = app.test_client().get("/api/id", headers=game("ocs_ada")).get_json()
    check("the game gets the same account with the token in its header", again == me, again)
    check("nothing is kept of the email or student id OCS sent", not any("example.invalid" in str(row) or "example-104" in str(row) for table in ("users", "ocs_links")
          for row in in_db(f"SELECT * FROM {table}")))
    r = browser("ocs_ada").get("/api/id")
    check("without the header the OCS cookie means nothing, as before (401)", r.status_code == 401, said(r))
    r = browser(vr="zz_student").get("/api/id")
    check("an account of this server signs in as before, and hears nothing new", r.status_code == 200 and r.get_json()["uid"] == "zz_student"
          and not {"ocs_uid", "uid_taken", "joined_uids"} & set(r.get_json()), said(r))

    roles = {uid: browser(uid).get("/api/id", headers=BROWSER).get_json() for uid in ("ocs_teacher", "ocs_admin", "ocs_ben", "ocs_guest")}
    check("a teacher on OCS is a Teacher here", (roles["ocs_teacher"]["role"], roles["ocs_teacher"]["is_teacher"]) == ("Teacher", True))
    check("an admin on OCS is a Teacher here, and not an Admin", (roles["ocs_admin"]["role"], roles["ocs_admin"]["is_admin"]) == ("Teacher", False))
    check("somebody in OCS_VR_TEACHERS is a Teacher, capitals or not", roles["ocs_ben"]["role"] == "Teacher")
    check("a guest on OCS is a Guest, and is held to what a guest may do", roles["ocs_guest"]["role"] == "Guest" and roles["ocs_guest"]["limited"] is True
          and browser("ocs_guest").get("/api/vr/assignments", headers=BROWSER).status_code == 403)
    check("the role is not saved: every account made this way is a User", {row[0] for row in in_db("SELECT _role FROM users WHERE _uid LIKE 'ocs_%'")} == {"User"})
    teacher = browser("ocs_teacher")
    r = teacher.post("/api/user/section", json={"sections": []}, headers={**BROWSER, "Origin": HERE})
    check("also not after a request that saves something about them", in_db("SELECT _role FROM users WHERE _uid = 'ocs_teacher'") == [("User",)], said(r))
    ocs.config["PEOPLE"]["ocs_teacher"]["role"] = "User"
    forget()
    r = teacher.get("/api/vr/classes", headers=BROWSER)
    check("whoever is no longer a teacher on OCS isn't one here either", r.status_code == 403, said(r))
    ocs.config["PEOPLE"]["ocs_teacher"]["role"] = "Teacher"
    forget()

    r = browser("ocs_ada").get("/api/vr/classes", headers=BROWSER)
    check("a student is told in plain words that a page is for teachers", r.status_code == 403 and r.get_json()["message"] == "Only a teacher can do this.", said(r))
    ocs.config["PEOPLE"]["ocs_both"].update(role="Teacher")
    with app.app_context():
        limited = {"id": 1, "uid": "x", "is_teacher": True, "is_admin": True, "limited": True}
        check("somebody OCS calls limited is a Guest, whatever else it says", ocs_identity._role(limited) == "Guest")
    kept = [answer for _, answer in app.extensions["ocs_server"]._good.values()]
    check("the answer that is remembered has no email, student id or grades in it", kept and all(set(answer) == {"id", "uid", "name", "is_teacher", "is_admin", "limited"} for answer in kept), kept[:1])

    # ---- Attacks: a user ID that an Admin, a Teacher or a student here has
    for uid, theirs in (("zz_admin", "zz_admin"), ("ZZ_Teacher", "zz_teacher"), ("zz_student", "zz_student")):
        r = browser(uid).get("/api/id", headers=BROWSER)
        me = r.get_json()
        check(f"an OCS student called {uid} doesn't get the account {theirs}", r.status_code == 200 and me["uid"] == f"{uid}-ocs" and me["role"] == "User"
              and me["uid_taken"] is True and me["ocs_uid"] == uid and me["name"].startswith("Not The"), said(r))
        check("   and gets nothing only staff may have", browser(uid).get("/api/vr/classes", headers=BROWSER).status_code == 403
              and browser(uid).get("/api/admin/accounts", headers=BROWSER).get_json()["is_staff"] is False)
    check("and the three accounts are exactly as they were", accounts()[:3] == before, accounts()[:3])

    # ---- Attacks: a shared computer
    both = browser("ocs_ada", vr="zz_admin")
    check("an old jwt_vr of an Admin on a shared computer: the OCS person is who it is", both.get("/api/id", headers=BROWSER).get_json()["uid"] == "ocs_ada")
    check("   and may do only what that person may", both.get("/api/vr/classes", headers=BROWSER).status_code == 403)
    check("   and without the header it is the Admin, as before", both.get("/api/id").get_json()["uid"] == "zz_admin")
    nobody = browser(vr="zz_admin")
    r = nobody.get("/api/id", headers=BROWSER)
    check("signed out of OCS with an old jwt_vr left: nobody (401)", r.status_code == 401, said(r))
    r = nobody.get("/api/id", headers={"Authorization": "OCS not.a.token"})
    check("a bad token in the header doesn't fall back to the cookie either", r.status_code == 401, said(r))
    old = app.test_client()
    assert old.post("/login", data={"username": "zz_admin", "password": PASSWORD}).status_code == 302
    check("(the Flask session is there)", old.get("/users/table2").status_code == 200)
    old.set_cookie(ocs_identity.OCS_COOKIE, token("ocs_ada"))
    check("an old Flask session of an Admin: the OCS person is who it is", old.get("/api/id", headers=BROWSER).get_json()["uid"] == "ocs_ada")
    for page in ("/users/table2", "/sections/", "/persona/"):
        r = old.get(page, headers=BROWSER)
        check(f"   and {page}, which is for the session, is refused", r.status_code == 403 and b"zz_admin" not in r.data, said(r))
    r = old.put("/update_user/zz_student", json={"name": "Changed"}, headers={**BROWSER, "Origin": HERE})
    check("   and so is a change through it", r.status_code == 403 and in_db("SELECT _name FROM users WHERE _uid='zz_student'") == [("VR zz_student",)], said(r))
    check("   and the page at / doesn't say who the session was", b"zz_admin" not in old.get("/", headers=BROWSER).data)
    check("   and the session still works without the header", old.get("/users/table2").status_code == 200)
    with app.app_context():  # requests that share an app context, as scripts make them
        client = browser("ocs_teacher", vr="zz_student")
        first, second = client.get("/api/id", headers=BROWSER).get_json(), client.get("/api/id").get_json()
        third = client.get("/api/id", headers=BROWSER).get_json()
        check("one request leaves nothing behind for the next", [(a["uid"], a["role"]) for a in (first, second, third)]
              == [("ocs_teacher", "Teacher"), ("zz_student", "User"), ("ocs_teacher", "Teacher")])

        kept = User.query.filter_by(_uid="ocs_teacher").first()
        browser("ocs_teacher").get("/api/id", headers=BROWSER)
        check("   also not the role, on an account that is still in memory", kept.role == "User" and not kept.is_teacher(), kept.role)

    # ---- Attacks: somebody registers a user ID on OCS that another person had there
    ocs.config["PEOPLE"]["ocs_teacher2"]["id"] = 900
    first = browser("ocs_teacher2").get("/api/id", headers=BROWSER).get_json()
    ocs.config["PEOPLE"]["ocs_teacher2"]["id"] = 901
    forget()
    second = browser("ocs_teacher2").get("/api/id", headers=BROWSER).get_json()
    check("the same user ID with another OCS id is somebody else, with their own account",
          (first["uid"], second["uid"], second["uid_taken"]) == ("ocs_teacher2", "ocs_teacher2-ocs", True) and first["id"] != second["id"], (first["uid"], second["uid"]))

    # ---- Attacks: an old login for an account that isn't there any more
    with app.app_context():
        early = User(name="Early Bird", uid="ocs_admin2", password=PASSWORD).create().activate()
        number = early.id
    first = browser(vr="ocs_admin2")
    flask_page = app.test_client()
    flask_page.post("/login", data={"username": "ocs_admin2", "password": PASSWORD})
    with app.app_context():
        User.query.filter_by(_uid="ocs_admin2").first().delete()
    ocs.config["PEOPLE"]["ocs_admin2"] = ocs_stand_in.person(140, "ocs_admin2", "The Real One")
    me = browser("ocs_admin2").get("/api/id", headers=BROWSER).get_json()
    check("(somebody from OCS now has the user ID and the number of an account that was deleted)", (me["uid"], me["id"]) == ("ocs_admin2", number), me)
    check("a login of the deleted account doesn't open theirs", first.get("/api/id").status_code == 401, said(first.get("/api/id")))
    check("   and neither does a session", flask_page.get("/users/table2").status_code != 200)
    versions = [row[0] for row in in_db("SELECT u.token_version FROM users u JOIN ocs_links l ON l.user_id = u.id")]
    check("   because nobody can know at which number their logins start", min(versions) >= 1000 and len(set(versions)) == len(versions), versions)
    for label, change in (("their own old way to change it", {"password": PASSWORD}), ("an already hashed one", {"password": "pbkdf2:sha256:1000$x$" + "0" * 64})):
        with app.app_context():
            theirs, before_it = User.query.filter_by(_uid="ocs_admin2").first(), in_db("SELECT _password FROM users WHERE _uid = 'ocs_admin2'")
            try:
                theirs.update(change)
                refused = False
            except Exception as error:
                refused = getattr(error, "code", None) == 400
            db.session.rollback()
        check(f"an account made for somebody from OCS never gets a password: {label}", refused and in_db("SELECT _password FROM users WHERE _uid = 'ocs_admin2'") == before_it)
    r = browser(vr="zz_admin").post("/api/admin/accounts/ocs_admin2/reset-password", json={})
    check("   also not from an Admin, who is told why", r.status_code == 400 and "OCS" in r.get_json()["message"], said(r))
    r = browser(vr="zz_admin").post("/api/admin/accounts/zz_student/reset-password", json={})
    check("   while an ordinary account can get one", r.status_code == 200, said(r))
    with app.app_context():
        User.query.filter_by(_uid="zz_student").first().update({"password": PASSWORD})
    before = accounts()[:3]

    # ---- A page that was opened for one person, and then somebody else signs in
    shared = browser("ocs_ada")
    for_ada = {**BROWSER, "Origin": HERE, "X-VR-Person": "ocs_ada"}
    rows = in_db("SELECT count(*) FROM training_sessions")
    check("a page that says who it was opened for works for that person", shared.get("/api/vr/assignments", headers=for_ada).status_code == 200)
    shared.set_cookie(ocs_identity.OCS_COOKIE, token("ocs_ben"))
    changed = {"message": "Somebody else is signed in now.", "changed_person": True}
    answers = [shared.get("/api/vr/assignments", headers=for_ada), shared.get("/api/id", headers=for_ada),
               shared.post("/api/sessions/start", json={"module": "build_network.switch"}, headers=for_ada), shared.get("/api/jokes/count", headers=for_ada)]
    check("right after somebody else signed in, all it sends is a 409, though the first person's answer is still remembered",
          [(r.status_code, r.get_json()) for r in answers] == [(409, changed)] * 4, [said(r) for r in answers])
    check("   and nothing was saved", in_db("SELECT count(*) FROM training_sessions") == rows)
    check("   while a page of theirs works", shared.get("/api/vr/assignments", headers={**for_ada, "X-VR-Person": "ocs_ben"}).status_code == 200)
    check("   and one that doesn't say works as before", shared.get("/api/vr/assignments", headers=BROWSER).status_code == 200)
    shared.delete_cookie(ocs_identity.OCS_COOKIE)
    r = shared.get("/api/jokes/count", headers=for_ada)
    check("   and when nobody is signed in it is a 401", r.status_code == 401, said(r))
    r = browser("zz_admin").get("/api/id", headers={**BROWSER, "X-VR-Person": "zz_admin"})
    check("the user ID here counts, and not the one on OCS", r.status_code == 409, said(r))
    with app.app_context():
        from model.ocs_link import OcsJoinedUid
        db.session.add(OcsJoinedUid("ocs_ada-ocs", User.query.filter_by(_uid="ocs_ada").first()))
        db.session.commit()
    r = browser("ocs_ada").get("/api/id", headers=for_ada)
    check("somebody who was joined sees the old user ID in their answer", r.get_json()["joined_uids"] == ["ocs_ada-ocs"], said(r))
    r = browser("ocs_ada").get("/api/id", headers={**for_ada, "X-VR-Person": "ocs_ada-ocs"})
    check("   but a page opened for the old one has to ask again", r.status_code == 409, said(r))
    ocs.config["PEOPLE"]["zoë + 100% ñ"] = ocs_stand_in.person(130, "zoë + 100% ñ", "Zoë Example")
    zoe = browser("zoë + 100% ñ")
    uid = zoe.get("/api/id", headers=BROWSER).get_json()["uid"]
    from urllib.parse import quote
    check("a user ID with odd characters works percent-encoded", uid == "zoë + 100- ñ" and zoe.get("/api/id", headers={**BROWSER, "X-VR-Person": quote(uid)}).status_code == 200, uid)
    for label, value in (("empty", ""), ("half a character", "%C3"), ("in capitals", "OCS_ADA"), ("with a space", "ocs_ada%20"), ("a list", "ocs_ada, ocs_ben")):
        r = browser("ocs_ada").get("/api/id", headers={**BROWSER, "X-VR-Person": value})
        check(f"a header that is {label} isn't this person", r.status_code == 409, said(r))
    r = browser(vr="zz_student").get("/api/id", headers={"X-VR-Person": "somebody"})
    check("without the opt-in the header means nothing", r.status_code == 200, said(r))
    r = app.test_client().options("/api/id", headers={"Origin": "https://pages.opencodingsociety.com", "Access-Control-Request-Method": "GET",
                                                      "Access-Control-Request-Headers": "x-ocs-account,x-vr-person"})
    check("a browser may send it (CORS)", "x-vr-person" in r.headers.get("Access-Control-Allow-Headers", "").lower(), dict(r.headers))

    # ---- Attacks: tokens
    forget()
    made_up = ("eyJhbGciOiJIUzI1NiJ9.eyJfdWlkIjoib2NzX3RlYWNoZXIifQ.c2lnbmF0dXJl", token("ocs_teacher")[:-4] + "AAAA")
    with app.app_context():
        import jwt
        ours = jwt.encode({"_uid": "ocs_teacher", "token_version": 1}, app.config["SECRET_KEY"], algorithm="HS256")
    for label, bad in (("made up", made_up[0]), ("changed", made_up[1]), ("expired", token("ocs_teacher", expired=True)), ("another server's (ours)", ours)):
        answers = [app.test_client().get("/api/vr/classes", headers={"Authorization": f"OCS {bad}"}).status_code for _ in range(2)]
        check(f"a token that is {label} is a 401", answers == [401, 401], answers)
    asked = ocs.config["ASKED"]
    for label, bad in (("nothing", ""), ("words", "let me in"), ("not even ASCII", "é.é.é"), ("very long", "a." * 3 + "b" * 9000), ("a header in it", "a.b.c\tx: y"),
                       ("a second cookie", "a.b.c; jwt_python_flask=x.y.z")):
        r = app.test_client().get("/api/id", headers={"Authorization": f"OCS {bad}".encode().decode("latin-1")})
        check(f"a token that is {label} is a 401", r.status_code == 401, said(r))
    check("   and the OCS server wasn't bothered with those", ocs.config["ASKED"] == asked)
    r = app.test_client().get("/api/id", headers={"Authorization": "OCS " + made_up[0], "X-OCS-Account": "1", "Cookie": f"{ocs_identity.OCS_COOKIE}={token('ocs_ada')}"})
    check("a token in the header is the only one that counts, also next to a good cookie", r.status_code == 401, said(r))
    r = app.test_client().get("/api/id", headers={**BROWSER, "Authorization": f"Bearer {token('ocs_ada')}"})
    check("a Bearer token doesn't count for a request that opted in", r.status_code == 401, said(r))

    # ---- Changes have to come from our own website
    ada = browser("ocs_ada")
    start = {"json": {"module": "build_network.switch"}}
    for origin in (None, "null", "https://evil.example", "https://pages.opencodingsociety.com.evil.example", "http://pages.opencodingsociety.com", "https://other.opencodingsociety.com",
                   "https://PAGES.opencodingsociety.com", "https://pages.opencodingsociety.com/", "http://localhost.evil.example", "http://localhost:4599@evil.example",
                   "http://localhost:4599.evil.example", "https://evil.example/http://localhost", "http://127.0.0.1.evil.example"):
        r = ada.post("/api/sessions/start", headers={**BROWSER, **({"Origin": origin} if origin is not None else {})}, **start)
        check(f"a change with the cookie from {origin or 'nowhere'} is refused", r.status_code == 403 and "OCS website" in r.get_json()["message"], said(r))
    for origin in ("https://pages.opencodingsociety.com", "http://localhost:4500", "http://localhost", "http://127.0.0.1:4599"):
        r = ada.post("/api/sessions/start", headers={**BROWSER, "Origin": origin}, **start)
        check(f"a change from {origin} goes through", r.status_code == 201, said(r))
    app.config["RUNS_IN_PRODUCTION"] = True
    for origin in ("http://localhost:4500", "http://localhost", "http://127.0.0.1:4599"):
        r = ada.post("/api/sessions/start", headers={**BROWSER, "Origin": origin}, **start)
        check(f"but on the real server not from {origin}", r.status_code == 403, said(r))
    r = ada.post("/api/sessions/start", headers={**BROWSER, "Origin": "https://pages.opencodingsociety.com"}, **start)
    check("   where the website still works", r.status_code == 201, said(r))
    app.config["RUNS_IN_PRODUCTION"] = False
    r = app.test_client().post("/api/sessions/start", headers=game("ocs_ada"), **start)
    check("the game has no Origin and needs none, because nothing adds its token by itself", r.status_code == 201, said(r))
    r = ada.post("/api/sessions/start", headers={"Origin": "https://evil.example", "X-OCS-Account": "", "Authorization": "Bearer x"}, **start)
    check("an empty header is still an opted in request", r.status_code == 403, said(r))
    r = app.test_client().options("/api/sessions/start", headers={"Origin": "https://pages.opencodingsociety.com", "Access-Control-Request-Method": "POST",
                                                                  "Access-Control-Request-Headers": "content-type,x-ocs-account"})
    check("a browser may send the header from our website (CORS)", r.status_code == 200 and "x-ocs-account" in r.headers.get("Access-Control-Allow-Headers", "").lower()
          and r.headers.get("Access-Control-Allow-Origin") == "https://pages.opencodingsociety.com" and r.headers.get("Access-Control-Allow-Credentials") == "true", dict(r.headers))

    for origin, status in (("https://evil.example", 403), ("https://open-coding-society.github.io", 403), ("https://other.opencodingsociety.com", 403), ("null", 403),
                           ("https://pages.opencodingsociety.com", 200), ("http://localhost:4500", 200), (None, 200)):
        r = ada.get("/api/vr/assignments", headers={**BROWSER, **({"Origin": origin} if origin else {})})
        check(f"reading with the cookie from {origin or 'nowhere (a page of the same server sends none)'}: {status}", r.status_code == status, said(r))

    for origin in (None, "null", "https://evil.example", "http://localhost:4500"):
        given = {**game("ocs_ada"), **({"Origin": origin} if origin else {})}
        got = [app.test_client().get("/api/vr/profile", headers=given).status_code, app.test_client().post("/api/sessions/start", headers=given, **start).status_code]
        check(f"the game's token is never held to the Origin rule, reading or saving: {origin or 'no Origin'}", 403 not in got and got[1] == 201, got)

    # ---- Accounts and roles aren't changed with an OCS sign-in
    listed = sorted(request for request in permissions.every_request() if permissions.not_with_ocs(*request.split(" ", 1)))
    accounts_only = {"DELETE /api/guest/window", "DELETE /api/user", "DELETE /users/delete/<int:user_id>", "GET /api/user", "POST /api/admin/accounts/<string:uid>/reset-password",
                     "POST /api/guest/disable", "POST /api/guest/window", "POST /api/reset-password", "POST /api/user", "POST /api/user/<string:uid>/deactivate", "POST /api/user/<string:uid>/role",
                     "POST /api/user/<string:uid>/verify", "POST /api/user/admin-create", "POST /api/user/guest", "POST /api/user/reverify", "POST /api/users", "POST /users/reset_password/<int:user_id>",
                     "PUT /api/user", "PUT /update_user/<string:uid>"}
    check("every request that changes accounts is one it can't make", accounts_only <= set(listed), accounts_only - set(listed))
    tess = browser("ocs_teacher")
    for request_ in listed:
        method, route = request_.split(" ", 1)
        route = route.replace("<string:uid>", "zz_student").replace("<int:user_id>", "3").replace("<int:record_id>", "1")
        r = tess.open(route, method=method, json={"uid": "zz_student", "role": "Teacher", "password": PASSWORD, "name": "Changed", "minutes": 5}, headers={**BROWSER, "Origin": HERE})
        check(f"a teacher from OCS can't {request_}", r.status_code == 403, said(r))
    check("and no account was changed by all that", accounts()[:3] == before)
    answer = tess.get("/api/admin/accounts", headers=BROWSER).get_json()
    people = {row["uid"]: row for row in answer["accounts"]}
    check("a teacher from OCS gets the list to pick students from, with who came in through OCS", people["ocs_ada"]
          == {"uid": "ocs_ada", "ocs_uid": "ocs_ada", "name": "Ada Example", "role": "User", "active": True, "sections": []}
          and people["zz_admin-ocs"]["ocs_uid"] == "zz_admin" and people["zz_student"]["ocs_uid"] is None, people.get("ocs_ada"))
    check("   and nothing more than that needs", all(set(row) == {"uid", "ocs_uid", "name", "role", "active", "sections"} for row in answer["accounts"])
          and set(answer) == {"accounts", "is_staff", "is_admin", "role_options"} and "@" not in str(answer), sorted(answer))
    check("   where a teacher on OCS is shown as one", people["ocs_teacher"]["role"] == people["ocs_admin"]["role"] == "Teacher")
    answer = browser("ocs_ada").get("/api/admin/accounts", headers=BROWSER).get_json()
    check("   and a student gets only their own line", [row["uid"] for row in answer["accounts"]] == ["ocs_ada"])
    answer = browser(vr="zz_teacher").get("/api/admin/accounts").get_json()
    check("   while an account of this server sees what it did", {"email", "actions", "id"} <= set(answer["accounts"][0]) and "guest_window" in answer)

    r = browser("ocs_ada").get("/api/study", headers=BROWSER)
    check("the study records, which only know the Flask session, aren't given to somebody from OCS", r.status_code == 403, said(r))

    # ---- OCS_VR_TEACHERS
    for listed_as, uid, number, role in (("ocs_ada", "ocs_ada", 104, "Teacher"), ("104:ocs_ada", "ocs_ada", 104, "Teacher"), ("104:OCS_Ada", "ocs_ada", 104, "Teacher"),
                                         ("999:ocs_ada", "ocs_ada", 104, "User"), ("104", "ocs_ada", 104, "User")):
        app.config["OCS_VR_TEACHERS"] = ocs_identity.read_teachers(listed_as)
        got = browser(uid).get("/api/id", headers=BROWSER).get_json()["role"]
        check(f"OCS_VR_TEACHERS={listed_as}: {uid} with OCS id {number} is a {role}", got == role, got)
    app.config["OCS_VR_TEACHERS"] = frozenset()

    # ---- An account that staff switched off, and one that OCS refuses
    in_app = app.app_context()
    in_app.push()
    User.query.filter_by(_uid="ocs_ada").first().deactivate()
    db.session.remove()
    in_app.pop()
    r = ada.get("/api/id", headers=BROWSER)
    check("an account that staff switched off stays refused, with the reason", r.status_code == 403 and "switched off" in r.get_json()["message"], said(r))
    with app.app_context():
        User.query.filter_by(_uid="ocs_ada").first().activate()
        db.session.execute(text("UPDATE users SET last_verified = '2020-01-01 00:00:00' WHERE _uid IN ('ocs_guest', 'ocs_ada')"))
        db.session.commit()
    r = browser("ocs_guest").get("/api/id", headers=BROWSER)
    check("a guest's time is up when OCS says so, and not by our clock", r.status_code == 200
          and in_db("SELECT active FROM users WHERE _uid = 'ocs_guest'") == [(1,)], said(r))
    for uid, words in (("ocs_pending", "pending verification"), ("ocs_expired", "expired")):
        r = browser(uid).get("/api/id", headers=BROWSER)
        check(f"{uid}: 403 with what OCS says", r.status_code == 403 and words in r.get_json()["message"], said(r))
    check("   and no account is made for them", in_db("SELECT count(*) FROM ocs_links WHERE ocs_uid IN ('ocs_pending', 'ocs_expired')") == [(0,)])

    # ---- Signing out of OCS, and answers that are remembered
    forget()
    client = browser("ocs_ada")
    asked = ocs.config["ASKED"]
    for _ in range(5):
        client.get("/api/id", headers=BROWSER)
    check("five requests ask the OCS server once", ocs.config["ASKED"] == asked + 1, ocs.config["ASKED"] - asked)
    key, ocs.config["KEY"] = ocs.config["KEY"], "the login ended on OCS" * 3
    clock, late = time.monotonic, 0
    ocs_identity.time.monotonic, real_clock = (lambda: clock() + late), clock
    late = 58
    still = client.get("/api/id", headers=BROWSER).status_code
    late = 61
    r = client.get("/api/id", headers=BROWSER)
    check("a login that ended on OCS works for a minute at most", (still, r.status_code) == (200, 401), (still, said(r)))
    late = 0
    ocs.config["KEY"] = key
    client.delete_cookie(ocs_identity.OCS_COOKIE)
    check("and without the cookie it ends at once", client.get("/api/id", headers=BROWSER).status_code == 401)

    # ---- The OCS server is down, slow or strange
    for name in ("html", "redirect", "error", "empty"):
        forget()
        mode(name)
        r = browser("ocs_ada").get("/api/id", headers=BROWSER)
        check(f"OCS answers {name}: 503, and never signed out", r.status_code == 503 and r.get_json()["message"] == CANT_CHECK and r.headers.get("Retry-After") == "10", said(r))
        asked = ocs.config["ASKED"]
        r = browser("ocs_ben").get("/api/id", headers=BROWSER)
        check("   it is still asked about somebody else", ocs.config["ASKED"] == asked + 1)
        mode("ok")
        check("   who gets in as soon as it answers", browser("ocs_teacher").get("/api/id", headers=BROWSER).status_code == 200)
    deep = Flask("deep")
    deep.add_url_rule("/api/id", view_func=lambda: ("[" * 400000 + "]" * 400000, 200, {"Content-Type": "application/json"}), endpoint="deep")
    other = make_server("127.0.0.1", 0, deep, threaded=True)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    app.extensions["ocs_server"] = ocs_identity.OcsServer(f"http://127.0.0.1:{other.server_port}")
    r = browser("ocs_ada").get("/api/id", headers=BROWSER)
    check("OCS answers something nested without end: 503", r.status_code == 503, said(r))
    other.shutdown()
    forget()
    mode("down")
    r = browser("ocs_ada").get("/api/id", headers=BROWSER)
    check("OCS is down: 503", r.status_code == 503 and r.get_json()["message"] == CANT_CHECK, said(r))
    mode("ok")
    asked = ocs.config["ASKED"]
    r = browser("ocs_ben").get("/api/id", headers=BROWSER)
    check("   for ten seconds everybody hears so at once, and nobody is asked", r.status_code == 503 and ocs.config["ASKED"] == asked, said(r))
    late = 11
    check("   and after that it works again", browser("ocs_ben").get("/api/id", headers=BROWSER).status_code == 200)
    late = 0
    ocs_identity.time.monotonic = real_clock

    proxied = []
    thief = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=lambda: proxied.append(thief.accept()), daemon=True).start()
    forget()
    os.environ["http_proxy"] = os.environ["HTTP_PROXY"] = f"http://127.0.0.1:{thief.getsockname()[1]}"
    status = browser("ocs_ada").get("/api/id", headers=BROWSER).status_code
    del os.environ["http_proxy"], os.environ["HTTP_PROXY"]
    check("a proxy in the server's environment never sees a token", status == 200 and not proxied, (status, len(proxied)))
    thief.close()

    # ---- The database can be read and not written for a while
    with app.app_context():
        db.session.execute(text("UPDATE ocs_links SET seen_at = '2026-01-01 00:00:00'"))
        db.session.commit()
    import sqlite3
    with sqlite3.connect(path) as busy:
        busy.execute("BEGIN IMMEDIATE")
        began = time.monotonic()
        r = browser("ocs_ada").get("/api/id", headers=BROWSER)
        check("somebody who only reads gets in while the database is busy", r.status_code == 200 and time.monotonic() - began < 8, (said(r), time.monotonic() - began))
        ocs.config["PEOPLE"]["ocs_first"] = ocs_stand_in.person(141, "ocs_first", "First Visit")
        began = time.monotonic()
        r = browser("ocs_first").get("/api/id", headers=BROWSER)
        took = time.monotonic() - began
        check("somebody who is here for the first time is told soon that it's busy, and doesn't hold a thread for long", r.status_code == 503 and "busy" in r.get_json()["message"] and took < 9, (said(r), took))
        busy.rollback()
    with app.app_context():
        db.session.execute(text("UPDATE ocs_links SET role = 'Teacher' WHERE uid_key = 'ocs_ada'"))
        db.session.commit()
    forget()
    with sqlite3.connect(path) as busy:
        busy.execute("BEGIN IMMEDIATE")
        r = browser("ocs_ada").get("/api/id", headers=BROWSER)
        check("a role that changed on OCS has to be saved first, so that person waits", r.status_code == 503, said(r))
        busy.rollback()
    r = browser("ocs_ada").get("/api/id", headers=BROWSER)
    check("   and has the new role afterwards", r.status_code == 200 and r.get_json()["role"] == "User", said(r))
    check("   and gets in afterwards", browser("ocs_first").get("/api/id", headers=BROWSER).status_code == 200)

    forget()
    mode("slow", 7)
    answers, clients = [], [browser(uid) for uid in ("ocs_ada", "ocs_ben", "ocs_teacher", "ocs_guest", "ocs_teacher2", "ocs_admin") * 2]

    def ask(client):
        began = time.monotonic()
        answers.append((client.get("/api/id", headers=BROWSER).status_code, time.monotonic() - began))
    threads = [threading.Thread(target=ask, args=(client,)) for client in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    check("OCS is slow: twelve at once all get a 503 in four seconds", {status for status, _ in answers} == {503} and max(took for _, took in answers) < 5.5, answers)
    began = time.monotonic()
    status = clients[0].get("/api/id", headers=BROWSER).status_code
    check("   and the next one at once", status == 503 and time.monotonic() - began < 0.5)
    check("   while an account of this server works as ever", browser(vr="zz_student").get("/api/id").status_code == 200)
    mode("ok")

    elsewhere = Flask("elsewhere")
    elsewhere.add_url_rule("/api/id", view_func=lambda: redirect(f"{address}/yes"), endpoint="id")
    elsewhere.add_url_rule("/yes", view_func=lambda: {"id": 1, "uid": "ocs_teacher", "name": "Yes", "is_teacher": True}, endpoint="yes")
    other = make_server("127.0.0.1", 0, elsewhere, threaded=True)
    address = f"http://127.0.0.1:{other.server_port}"
    threading.Thread(target=other.serve_forever, daemon=True).start()
    app.extensions["ocs_server"] = ocs_identity.OcsServer(address)
    r = browser("ocs_ada").get("/api/id", headers=BROWSER)
    check("OCS redirects to a server that says yes to everybody: it isn't followed (503)", r.status_code == 503, said(r))
    other.shutdown()

    drip = socket.create_server(("127.0.0.1", 0))

    def drip_answers():
        while True:
            try:
                peer, _ = drip.accept()
                peer.recv(4096)
                peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n")
                for _ in range(20):
                    peer.sendall(b" ")
                    time.sleep(0.5)
            except OSError:
                return
    threading.Thread(target=drip_answers, daemon=True).start()
    app.extensions["ocs_server"] = ocs_identity.OcsServer(f"http://127.0.0.1:{drip.getsockname()[1]}")
    began = time.monotonic()
    r = browser("ocs_ada").get("/api/id", headers=BROWSER)
    check("OCS answers one letter at a time: still a 503 in four seconds", r.status_code == 503 and time.monotonic() - began < 5, time.monotonic() - began)
    drip.close()

    # ---- Two first visits at once
    forget()
    fresh = [app.test_client() for _ in range(8)]
    newcomer = token("ocs_both")
    codes = []

    def visit(client):
        client.set_cookie(ocs_identity.OCS_COOKIE, newcomer)
        codes.append(client.get("/api/id", headers=BROWSER).get_json().get("uid"))
    threads = [threading.Thread(target=visit, args=(client,)) for client in fresh]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    check("eight first visits at once make one account", codes == ["ocs_both"] * 8 and in_db("SELECT count(*) FROM users WHERE _uid LIKE 'ocs_both%'") == [(1,)], codes)

    # ---- What the server says about it
    everything = "\n".join(logged)
    seen = [token(uid).split(".")[1] for uid in ("ocs_ada", "ocs_teacher")]
    check("something was logged, and no token", "AUDIT account" in everything and "can't be reached" in everything and "eyJ" not in everything
          and not any(part in everything for part in seen), [line for line in logged if "eyJ" in line][:2])

    # ---- The address it asks
    for address, good in (("https://flask.opencodingsociety.com", True), ("https://flask.opencodingsociety.com/", True), ("http://localhost:8597", True), ("http://127.0.0.1:1", True),
                          ("http://flask.opencodingsociety.com", False), ("http://localhost.evil.example", False), ("https://user:pw@flask.opencodingsociety.com", False),
                          ("https://flask.opencodingsociety.com/api/id", False), ("https://flask.opencodingsociety.com?x=1", False), ("ftp://localhost", False), ("nonsense", False)):
        try:
            ocs_identity.OcsServer(address)
            started = True
        except RuntimeError:
            started = False
        check(f"OCS_AUTH_URL {address} is {'taken' if good else 'refused'}", started is good)
    done = subprocess.run([sys.executable, "-c", "import main"], env={**os.environ, "OCS_AUTH_URL": "http://elsewhere.example"}, capture_output=True, text=True, cwd=REPO)
    check("and the server doesn't start with a bad one", done.returncode != 0 and "OCS_AUTH_URL" in done.stderr, done.stderr[-200:])

    server.shutdown()
    if real_before is not None:
        check("the real dev database was not touched", sha256(REAL_DB) == real_before)
    print(f"\n{len(_failures)} failed" if _failures else "\nAll checks passed.")
    return 1 if _failures else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # a helper thread can still wait for the slow server
