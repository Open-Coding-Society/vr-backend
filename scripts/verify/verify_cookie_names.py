#!/usr/bin/env python3
"""Verify that this server can have its own login cookies, apart from the other OCS servers'.

Every OCS Flask names its login cookie jwt_python_flask and sets it for all of opencodingsociety.com, so signing in to
one signs you out of another. Our server's .env sets JWT_TOKEN_NAME and SESSION_COOKIE_NAME, and nginx_vr_backend.conf
narrows the cookie to our own server. This checks that both names come from the environment, that signing in sets and
signing out clears that name, that a login under the old name is ignored, that the game's Bearer header still works, and
that nginx_vr_backend.conf has the line for the domain the app really uses.

Runs against a throwaway SQLite DB with the network off, and checksums the real dev DB before and after.

Usage:  python scripts/verify/verify_cookie_names.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, logging, os, re, secrets, socket, subprocess, sys, tempfile, warnings

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
OLD_JWT, OLD_SESSION = "jwt_python_flask", "sess_python_flask"
NEW_JWT, NEW_SESSION = "jwt_vr", "sess_vr"
os.environ.update(JWT_TOKEN_NAME=NEW_JWT, SESSION_COOKIE_NAME=NEW_SESSION)  # as in the server's .env
os.environ.setdefault("SECRET_KEY", "verify-cookie-names")
warnings.filterwarnings("ignore")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
CONF = os.path.join(REPO, "nginx_vr_backend.conf")
PASSWORD = "Aa1!" + secrets.token_urlsafe(16)  # new every run; the account lives only in a throwaway database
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


def names_with(jwt_name, session_name):
    """The two names an app started with these variables uses. Empty is the same as not set, also when a local .env sets them."""
    env = {**os.environ, "JWT_TOKEN_NAME": jwt_name, "SESSION_COOKIE_NAME": session_name}
    code = "from __init__ import app; print(app.config['JWT_TOKEN_NAME'], app.config['SESSION_COOKIE_NAME'])"
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True).stdout.split()
    return tuple(out[-2:])


def cookies_set(response):
    """{name: (value, {attribute: its value})} for each Set-Cookie of an answer."""
    found = {}
    for header in response.headers.getlist("Set-Cookie"):
        first, *rest = [part.strip() for part in header.split(";")]
        name, _, value = first.partition("=")
        found[name] = (value, {k.lower(): v for k, _, v in (part.partition("=") for part in rest)})
    return found


def main():
    real_before = sha256(REAL_DB) if os.path.exists(REAL_DB) else None

    # ---- The names come from the environment
    check("both names come from the environment", names_with("jwt_abc", "sess_abc") == ("jwt_abc", "sess_abc"))
    check("with neither set, the shared OCS names are used", names_with("", "") == (OLD_JWT, OLD_SESSION))

    import __init__ as pkg
    from sqlalchemy import create_engine
    app, db = pkg.app, pkg.db
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='cookies-'), 'new.db')}")
    import main  # noqa: F401  registers every model and blueprint
    from model.user import User
    app.config["TESTING"] = True
    logging.disable(logging.CRITICAL)
    socket.socket.connect = socket.create_connection = socket.getaddrinfo = no_network
    with app.app_context():
        db.create_all()
        db.session.add(User(name="Name zz_student", uid="zz_student", password=PASSWORD, role="User"))
        db.session.commit()
        User.query.filter_by(_uid="zz_student").first().activate()

    def who(**headers):
        r = app.test_client(use_cookies=False).get("/api/id", headers=headers)  # or the client drops our Cookie header
        return r.status_code, (r.get_json(silent=True) or {}).get("uid")

    # ---- Signing in and out, on a laptop and as on the server (where the cookie also gets a domain)
    wide = ""
    for place, production in (("on localhost", "false"), ("as on the server", "true")):
        os.environ["IS_PRODUCTION"] = production  # api/user.py reads it at each sign-in
        client = app.test_client(use_cookies=False)
        signed_in = client.post("/api/authenticate", json={"uid": "zz_student", "password": PASSWORD})
        cookies = cookies_set(signed_in)
        token, given = cookies.get(NEW_JWT, ("", {}))
        check(f"{place}: signing in sets {NEW_JWT}", signed_in.status_code == 200 and token.count(".") == 2, signed_in.status_code)
        check(f"{place}: and doesn't set {OLD_JWT}", OLD_JWT not in cookies, list(cookies))
        check(f"{place}: the login works under {NEW_JWT}", who(Cookie=f"{NEW_JWT}={token}") == (200, "zz_student"))
        check(f"{place}: the same login under {OLD_JWT} is ignored", who(Cookie=f"{OLD_JWT}={token}")[0] == 401)
        check(f"{place}: another server's {OLD_JWT} next to ours changes nothing",
              who(Cookie=f"{OLD_JWT}=someone.elses.login; {NEW_JWT}={token}") == (200, "zz_student"))
        check(f"{place}: and the game's Bearer header works", who(Authorization=f"Bearer {token}") == (200, "zz_student"))
        signed_out = client.delete("/api/authenticate", json={}, headers={"Cookie": f"{NEW_JWT}={token}"})
        _, cleared = cookies_set(signed_out).get(NEW_JWT, ("", {}))
        check(f"{place}: signing out clears {NEW_JWT}", signed_out.status_code == 200 and cleared.get("max-age") == "0", signed_out.status_code)
        # A browser removes a cookie only when the domain and path are those it was set with
        check(f"{place}: for the same domain and path", bool(cleared) and all(cleared.get(k) == given.get(k) for k in ("domain", "path")),
              (cleared.get("domain"), given.get("domain")))
        wide = given.get("domain", "").lstrip(".")
    check("on the server the cookie can be used from our websites (Secure, HttpOnly, SameSite=None)",
          "secure" in given and "httponly" in given and given.get("samesite") == "None", given)
    page = app.test_client().post("/login", data={"username": "zz_student", "password": PASSWORD})
    check(f"signing in on the server's own pages sets {NEW_SESSION}, not {OLD_SESSION}",
          NEW_SESSION in cookies_set(page) and OLD_SESSION not in cookies_set(page), list(cookies_set(page)))

    # ---- nginx narrows the cookie to our own server
    with open(CONF) as fh:
        conf = "\n".join(line.split("#", 1)[0] for line in fh)
    server_name = re.search(r"^\s*server_name\s+(\S+);", conf, re.M).group(1)
    block = re.search(r"location / \{(.*?)\}", conf, re.S).group(1)
    line = re.search(r"^\s*proxy_cookie_domain\s+(\S+)\s+(\S+);", block, re.M)
    check("nginx_vr_backend.conf has the proxy_cookie_domain line in location /", line is not None)
    check("it replaces the domain that the app gives its cookie", bool(line and wide) and line.group(1).lstrip(".") == wide, (line and line.group(1), wide))
    check("with our own server's name", line is not None and line.group(2) == server_name, (line and line.group(2), server_name))

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)

    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
