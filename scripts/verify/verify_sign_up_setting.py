#!/usr/bin/env python3
"""Verify api/sign_up_setting.py (VR_SIGN_UP): closed stops public sign-up and changing one's own user ID and nothing
else, staff can still make accounts, no request from outside can look like the server's own, and a setting that is
neither open nor closed stops the start.

Runs the real app against a throwaway SQLite database with the network blocked, and checksums the real dev DB before
and after to prove it was never touched.

Usage:  python scripts/verify/verify_sign_up_setting.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, logging, os, socket, subprocess, sys, tempfile, threading, warnings
from unittest.mock import patch

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
os.environ.setdefault("SECRET_KEY", "verify-sign-up-setting-0123456789")
os.environ.pop("VR_SIGN_UP", None)
warnings.filterwarnings("ignore")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Aa1!TestPass9"
CLOSED = "OCS VR uses your OCS account. Sign in with that."
START = "import main\nfrom api import sign_up_setting\nif 'VR_SIGN_UP' not in main.app.config: sign_up_setting.init_app(main.app)\nprint('STARTED', main.app.config['VR_SIGN_UP'])"
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""), flush=True)
    if not cond:
        _failures.append(label)


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def no_network(*_args, **_kwargs):
    raise OSError("network blocked by verify_sign_up_setting.py")


def main():
    real_before = sha256(REAL_DB) if os.path.exists(REAL_DB) else None

    # ---- the start
    for value, started in ((None, "open"), ("open", "open"), ("closed", "closed"), ("Closed", None), ("", None), ("off", None)):
        env = {**os.environ, **({} if value is None else {"VR_SIGN_UP": value})}
        r = subprocess.run([sys.executable, "-c", START], cwd=REPO, env=env, capture_output=True, text=True)
        good = r.returncode == 0 and f"STARTED {started}" in r.stdout if started else r.returncode != 0 and "VR_SIGN_UP is" in r.stderr and '"open" or "closed"' in r.stderr
        check(f"VR_SIGN_UP {'not set' if value is None else repr(value)}: {'the app starts, ' + started if started else 'the app does not start, and says why'}", good, r.stderr[-200:])

    socket.socket.connect = no_network
    from sqlalchemy import create_engine
    from main import app, db  # registers every model and blueprint
    from api import sign_up_setting
    from model.user import User
    if "VR_SIGN_UP" not in app.config:  # main.py calls it, once it has the line
        sign_up_setting.init_app(app)
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='sign-up-'), 'new.db')}")
        db.create_all()
    app.config.update(TESTING=True, PROPAGATE_EXCEPTIONS=False, GITHUB_TOKEN=None)
    logging.disable(logging.CRITICAL)
    with app.app_context():
        for uid, role in (("boss", "Admin"), ("teach", "Teacher"), ("sam", "User")):
            User(name=f"{uid} name", uid=uid, password=PASSWORD, role=role).create().activate()

    def client_for(uid):
        client = app.test_client()
        assert client.post("/api/authenticate", json={"uid": uid, "password": PASSWORD}).status_code == 200, uid
        return client

    def uids():
        with app.app_context():
            return {uid for (uid,) in db.session.query(User._uid)}

    def new(uid, **more):
        return {"name": "Some Name", "uid": uid, "password": PASSWORD, **more}

    def closed(r):
        return r.status_code == 403 and r.get_json() == {"message": CLOSED}
    boss, teach, sam = client_for("boss"), client_for("teach"), client_for("sam")

    # ---- open: as it always was
    app.config["VR_SIGN_UP"] = "open"
    check("open: anybody can sign up, as a guest account too", app.test_client().post("/api/user", json=new("first")).status_code == 200
          and app.test_client().post("/api/user/guest", json={"uid": "second", "password": PASSWORD}).status_code == 200)
    check("open: somebody can change their own user ID", sam.put("/api/user", json={"uid": "sammy"}).status_code == 200 and "sammy" in uids())
    sam = client_for("sammy")

    # ---- closed
    app.config["VR_SIGN_UP"] = "closed"
    before = uids()
    for who, client in (("a visitor", app.test_client()), ("a learner", sam), ("a teacher", teach), ("an Admin", boss)):
        for path, body in (("/api/user", new("extra")), ("/api/user", new("extra", accountType="guest")), ("/api/user/guest", {"uid": "extra", "password": PASSWORD})):
            r = client.post(path, json=body)
            check(f"closed: {who} can't sign somebody up with {path}{' as a guest' if 'accountType' in body else ''}", closed(r), f"{r.status_code} {r.get_data(as_text=True)[:80]}")
    for who, client in (("a learner", sam), ("a teacher", teach)):
        r = client.put("/api/user", json={"uid": "extra", "name": "Changed"})
        check(f"closed: {who} can't change their own user ID", closed(r), f"{r.status_code} {r.get_data(as_text=True)[:80]}")
    r = sam.put("/api/user", data='{"uid": "extra"}', content_type="application/vnd.api+json")
    check("closed: nor with another kind of JSON", closed(r), r.status_code)
    r = sam.put("/api/user", data='{"uid": "sammy", "uid": "extra"}', content_type="application/json")
    check("closed: nor with the user ID twice in it", closed(r), r.status_code)
    check("closed: nobody was made or renamed", uids() == before, uids() ^ before)
    r = sam.put("/api/user", json={"uid": "sammy", "name": "Sam New"})
    check("closed: the rest of one's own account can still be changed, with one's own user ID in it", r.status_code == 200 and r.get_json()["name"] == "Sam New", r.status_code)
    check("closed: and without it", sam.put("/api/user", json={"name": "Sam Newer"}).status_code == 200)
    check("closed: a visitor still gets the 401 for changing an account", app.test_client().put("/api/user", json={"uid": "extra"}).status_code == 401)
    r = boss.put("/api/user", json={"uid": "sammy", "name": "By The Admin"})
    check("closed: an Admin can change somebody else", r.status_code == 200 and r.get_json()["uid"] == "sammy", r.status_code)
    check("closed: and their user ID", boss.post("/login", data={"username": "boss", "password": PASSWORD}).status_code in (200, 302)
          and boss.put("/update_user/sammy", json={"uid": "samuel"}).status_code == 200 and "samuel" in uids())
    check("closed: signing in works", client_for("samuel").get("/api/id").status_code == 200)

    # ---- closed: what staff do
    r = teach.post("/api/user/admin-create", json=new("mentor1", accountType="mentor"))
    check("closed: a teacher can make an account", r.status_code == 200 and "mentor1" in uids(), r.get_data(as_text=True)[:100])
    r = boss.post("/api/users", json=[new("many1"), new("many2")])
    check("closed: an Admin can make many at once", r.status_code == 200 and r.get_json() == {"errors": []} and {"many1", "many2"} <= uids(), r.get_data(as_text=True)[:200])
    check("closed: right after it, sign-up is closed again", closed(app.test_client().post("/api/user", json=new("extra"))) and closed(boss.post("/api/user", json=new("extra"))))
    for who, client, status in (("a visitor", app.test_client(), 401), ("a learner", client_for("samuel"), 403), ("a teacher", teach, 403)):
        check(f"closed: {who} can't make many: {status}", client.post("/api/users", json=[new("extra")]).status_code == status)
        check("  and sign-up isn't open after it", closed(client.post("/api/user", json=new("extra"))))
    check("closed: a list that breaks the route leaves it closed too", boss.post("/api/users", json=[5]).status_code == 500 and closed(boss.post("/api/user", json=new("extra"))))

    # ---- closed: pretending to be the server
    fakes = [{"headers": {name: "1"}} for name in ("X-Making-Many", "Making-Many-Accounts", "X-Forwarded-For", "X-Internal", "X-Origin")]
    fakes += [{"headers": {"User-Agent": "werkzeug/3.1"}}, {"headers": {"X-Original-URL": "/api/users", "Referer": "http://localhost/api/users"}}, {"headers": {"X-HTTP-Method-Override": "PUT"}},
              {"query_string": {"making_many_accounts": "true"}}, {"environ_overrides": {"REMOTE_ADDR": "127.0.0.1"}}]
    answers = [app.test_client().post("/api/user", json=new("extra", making_many=True), **fake).status_code for fake in fakes]
    check("closed: nothing a request says opens it", answers == [403] * len(fakes), answers)

    inside, go_on, seen = threading.Event(), threading.Event(), []

    class SlowGitHub:
        def get(self, _uid):
            inside.set()
            go_on.wait(20)
            return {}, 200
    with patch("api.user.GitHubUser", SlowGitHub):
        admin = threading.Thread(target=lambda: seen.append(boss.post("/api/users", json=[new("slow")]).get_json()))
        admin.start()
        check("closed: while an Admin is making many, a sign-up from outside is still refused", inside.wait(20) and closed(app.test_client().post("/api/user", json=new("extra")))
              and closed(app.test_client().post("/api/user/guest", json={"uid": "extra", "password": PASSWORD})))
        go_on.set()
        admin.join()
    check("and the Admin's goes on", seen == [{"errors": []}] and "slow" in uids(), seen)
    check("closed: nobody got in", "extra" not in uids())

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)
    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
