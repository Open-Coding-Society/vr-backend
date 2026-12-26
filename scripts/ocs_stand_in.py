#!/usr/bin/env python3
"""ocs_stand_in.py
A stand-in for the OCS Flask server's sign-in, for running OCS VR on one computer. Everybody in it is invented.

  python scripts/ocs_stand_in.py                    only the stand-in, on http://localhost:8597
  python scripts/ocs_stand_in.py --with-backend     the stand-in, and this backend on http://localhost:8587 asking it.
                                                    The backend gets a new throwaway database every time; --keep keeps it
  python scripts/ocs_stand_in.py --join people.csv  scripts/ocs_accounts.py's join on that database, while the two run or
                                                    after. A dry run without --apply

It answers like OCS Flask (api/user.py there):

  POST   /api/authenticate   {uid, password} -> the token in Set-Cookie: jwt_python_flask. Any password will do, except
                             the word "wrong", which is a 401. An account that has expired is a 403
  DELETE /api/authenticate   drops the cookie. The token itself stays good, as it does on OCS
  GET    /api/id             who the cookie belongs to: 200, 401 or 403

And it has what a test needs:

  GET  /stand-in                       everybody in it, and how it answers now
  POST /stand-in/mode  {"mode": M}     how /api/id and /api/authenticate answer from now on: ok, slow (add "seconds"),
                                       down (hangs up), html, redirect, error (500), empty (200 that says nobody)
  GET  /stand-in/token/<uid>           {"token"} for this person; ?expired=1 gives one that is over
  GET  /stand-in/sign-in/<uid>?next=U  sets the cookie and goes to U on this computer: a sign-in for a browser test

It listens on this computer only. Never run it on a server: it lets anybody in as anybody.
"""
import argparse
import os
import secrets
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from socket import SHUT_RDWR
from urllib.parse import urlparse

import jwt
from flask import Flask, jsonify, make_response, redirect, request
from flask_cors import CORS

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
COOKIE = "jwt_python_flask"
MODES = ("ok", "slow", "down", "html", "redirect", "error", "empty")
LOCAL = ("localhost", "127.0.0.1")
WRONG_PASSWORD = "wrong"


def person(number, uid, name, role="User", state="active"):
    return {"id": number, "uid": uid, "name": name, "role": role, "state": state}


# state: active, pending (nobody has verified the account yet) or expired
PEOPLE = (
    person(101, "ocs_teacher", "Tess Teacherson", "Teacher"),
    person(102, "ocs_teacher2", "Theo Teacherson", "Teacher"),
    person(103, "ocs_admin", "Alma Adminson", "Admin"),
    person(104, "ocs_ada", "Ada Example"),
    person(105, "ocs_ben", "Ben Example"),
    person(106, "ocs_guest", "Gus Guestson", "Guest"),
    person(107, "ocs_pending", "Pia Pending", state="pending"),
    person(108, "ocs_expired", "Eli Expired", "Guest", state="expired"),
    # Students on OCS whose user ID another person already has on OCS VR (VR_ACCOUNTS): a student, a Teacher, an Admin.
    person(109, "user", "Uma Taken"),
    person(110, "teacher", "Tom Taken"),
    person(111, "admin", "Ann Taken"),
    person(112, "old/uid?", "Olga Oldname"),  # characters a VR user ID can't have
    # Somebody whose old VR account was joined to their OCS one. --with-backend sets that up: her VR user ID is ana, and the
    # account made for her on her first visit, ana-ocs, went into it.
    person(113, "ana", "Ana Joined"),
    # A teacher on OCS whose user ID an old VR account has: "mr_old-ocs" on OCS VR
    person(114, "mr_old", "Milo Oldacre", "Teacher"),
)
# The accounts --with-backend starts with: (uid, name, role)
VR_ACCOUNTS = (("admin", "VR Admin", "Admin"), ("teacher", "VR Teacher", "Teacher"), ("user", "VR Student", "User"),
               ("mr_old", "VR Old Teacher", "Teacher"))


def create_app(people=PEOPLE):
    app = Flask("ocs_stand_in")
    app.config.update(PEOPLE={p["uid"]: dict(p) for p in people}, KEY=secrets.token_hex(32), MODE="ok", SECONDS=8.0, ASKED=0)
    CORS(app, supports_credentials=True, origins=[r"http://(localhost|127\.0\.0\.1)(:\d+)?$"])

    def refusal(status, message, error="Unauthorized"):
        return jsonify({"message": message, "data": None, "error": error}), status

    def token_for(uid, expired=False):
        ends = datetime.now(timezone.utc) + (timedelta(minutes=-5) if expired else timedelta(days=7))
        return jwt.encode({"_uid": uid, "token_version": 1, "exp": ends}, app.config["KEY"], algorithm="HS256")

    def with_cookie(answer, token, seconds=604800):
        answer.set_cookie(COOKIE, token, max_age=seconds, httponly=True, path="/", samesite="Lax")
        return answer

    @app.before_request
    def misbehave():
        """The mode, for the routes OCS has. The stand-in's own routes always answer."""
        if request.method == "OPTIONS" or request.path.startswith("/stand-in"):
            return None
        app.config["ASKED"] += 1
        mode = app.config["MODE"]
        if mode == "slow":
            time.sleep(app.config["SECONDS"])
        elif mode == "down":
            connection = request.environ.get("werkzeug.socket")
            if connection is not None:
                connection.shutdown(SHUT_RDWR)
            return "", 502
        elif mode == "html":
            return "<!doctype html><title>Maintenance</title><p>Back soon.</p>"
        elif mode == "redirect":
            return redirect("/login")
        elif mode == "error":
            return refusal(500, "Something went wrong!")
        elif mode == "empty":
            return jsonify({})
        return None

    @app.post("/api/authenticate")
    def sign_in():
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        if not body:
            return refusal(400, "Please provide user details", "Bad request")
        if body.get("uid") is None:
            return jsonify({"message": "User ID is missing"}), 401
        if not body.get("password"):
            return jsonify({"message": "Password is missing"}), 401
        who = app.config["PEOPLE"].get(body["uid"]) if isinstance(body["uid"], str) else None
        if who is None or body["password"] == WRONG_PASSWORD:
            return jsonify({"message": "Invalid user id or password"}), 401
        if who["state"] == "expired":
            return jsonify({"message": "This account has expired"}), 403
        return with_cookie(jsonify({"message": f"Authentication for {who['uid']} successful", "user": {
            "uid": who["uid"], "name": who["name"], "role": who["role"], "class": [], "active": who["state"] == "active",
            "limited": who["role"] == "Guest"}}), token_for(who["uid"]))

    @app.delete("/api/authenticate")
    def sign_out():
        return with_cookie(make_response("Token invalidated successfully"), "", 0)

    @app.get("/api/id")
    def who_is_it():
        token = request.cookies.get(COOKIE) or request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if not token:
            return refusal(401, "Authentication required. No session or token found.")
        try:
            who = app.config["PEOPLE"].get(jwt.decode(token, app.config["KEY"], algorithms=["HS256"]).get("_uid"))
        except jwt.ExpiredSignatureError:
            return refusal(401, "Token has expired!")
        except jwt.InvalidTokenError:
            return refusal(401, "Invalid token!")
        if who is None:
            return refusal(401, "Invalid Authentication token!")
        if who["state"] == "expired":
            return refusal(403, "This account has expired.", "Forbidden")
        if who["state"] == "pending":
            return refusal(403, "Account pending verification.", "Forbidden")
        return jsonify({
            "id": who["id"], "uid": who["uid"], "name": who["name"], "role": who["role"],
            "is_admin": who["role"] == "Admin", "is_teacher": who["role"] == "Teacher", "limited": who["role"] == "Guest",
            # OCS sends these too. OCS VR must not keep them
            "email": f"{who['id']}@example.invalid", "sid": f"example-{who['id']}", "active": True, "class": [],
            "grade_data": {}, "ap_exam": {}, "school": "Example High", "sections": [], "personas": [], "pfp": None})

    @app.get("/stand-in")
    def about():
        return jsonify({"mode": app.config["MODE"], "seconds": app.config["SECONDS"], "asked": app.config["ASKED"],
                        "modes": MODES, "people": list(app.config["PEOPLE"].values())})

    @app.post("/stand-in/mode")
    def set_mode():
        body = request.get_json(silent=True) or {}
        seconds = body.get("seconds", app.config["SECONDS"])
        if body.get("mode") not in MODES or isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0 <= seconds <= 60:
            return jsonify({"message": f"mode must be one of {', '.join(MODES)}, and seconds 0 to 60"}), 400
        app.config.update(MODE=body["mode"], SECONDS=float(seconds))
        return jsonify({"mode": app.config["MODE"], "seconds": app.config["SECONDS"]})

    @app.get("/stand-in/token/<path:uid>")
    def give_token(uid):
        if uid not in app.config["PEOPLE"]:
            return jsonify({"message": f"Nobody here is called {uid}"}), 404
        return jsonify({"token": token_for(uid, expired=request.args.get("expired") == "1")})

    @app.get("/stand-in/sign-in/<path:uid>")
    def sign_in_browser(uid):
        after = request.args.get("next") or "/stand-in"
        if uid not in app.config["PEOPLE"] or urlparse(after).hostname not in (None, *LOCAL):
            return jsonify({"message": "Nobody here has that user ID, or next is not on this computer"}), 404
        return with_cookie(redirect(after), token_for(uid))

    return app


def backend_app(port, stand_in_port, fresh):
    """This backend's app with its own cookie names, asking the stand-in, on the throwaway database of its port."""
    os.environ.update({"OCS_AUTH_URL": f"http://localhost:{stand_in_port}", "JWT_TOKEN_NAME": "jwt_vr", "SESSION_COOKIE_NAME": "sess_vr",
                       "SECRET_KEY": secrets.token_hex(32), "IS_PRODUCTION": "false", "DB_ENDPOINT": "", "FLASK_PORT": str(port)})
    os.chdir(REPO)
    sys.path.insert(0, REPO)
    path = os.path.join(REPO, "instance", "volumes", f"ocs_stand_in_{port}.db")  # two of them can run at once
    if os.path.exists(path) and fresh:
        os.remove(path)
    import __init__ as package
    from sqlalchemy import create_engine
    with package.app.app_context():
        package.db.engines[None] = create_engine(f"sqlite:///{path}")
    return package.app, package.db


def join(port, stand_in_port, file, apply):
    app, _ = backend_app(port, stand_in_port, fresh=False)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import ocs_accounts
    sys.argv = ["ocs_accounts.py", "join", file] + (["--apply"] if apply else [])
    return ocs_accounts.main()


def run_backend(port, stand_in_port, keep):
    app, db = backend_app(port, stand_in_port, fresh=not keep)
    with app.app_context():
        import main  # noqa: F401  registers every model and route
        from model.ocs_link import OcsJoinedUid, OcsLink, OcsPerson
        from model.user import User
        db.create_all()
        password = os.environ.get("STAND_IN_PASSWORD") or "Aa1!" + secrets.token_urlsafe(16)  # for the VR accounts; see --help
        for uid, name, role in VR_ACCOUNTS:
            if not User.query.filter_by(_uid=uid).first():
                User(name=name, uid=uid, password=password, role=role).create().activate()
        if not User.query.filter_by(_uid="ana").first():
            ana = User(name="Ana Joined", uid="ana", password=password).create().activate()
            db.session.add_all([OcsLink(OcsPerson(113, "ana", "Ana Joined", "User"), ana, made=False), OcsJoinedUid("ana-ocs", ana)])
            db.session.commit()
    app.run(host="localhost", port=port, debug=False, threaded=True)


def main():
    parser = argparse.ArgumentParser(description="A stand-in for the OCS sign-in, with invented people.",
                                     epilog="Set STAND_IN_PASSWORD to choose the password of the VR accounts --with-backend makes.")
    parser.add_argument("--port", type=int, default=8597)
    parser.add_argument("--with-backend", action="store_true", help="start this backend too")
    parser.add_argument("--backend-port", type=int, default=8587)
    parser.add_argument("--keep", action="store_true", help="keep the backend's database from the last time")
    parser.add_argument("--join", metavar="FILE", help="join old accounts in the backend's database (see scripts/ocs_accounts.py)")
    parser.add_argument("--apply", action="store_true", help="with --join: really do it")
    parser.add_argument("--mode", choices=MODES, default="ok")
    parser.add_argument("--only-backend", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if os.environ.get("IS_PRODUCTION", "").lower() not in ("", "false", "0", "no") or (os.environ.get("DB_ENDPOINT") and not args.only_backend):
        parser.error("this lets anybody in as anybody, so it doesn't run on a real server (IS_PRODUCTION or DB_ENDPOINT is set)")
    if args.only_backend:
        return run_backend(args.backend_port, args.port, args.keep)
    if args.join:
        return join(args.backend_port, args.port, os.path.abspath(args.join), args.apply)
    app = create_app()
    app.config["MODE"] = args.mode
    print(f"OCS stand-in: http://localhost:{args.port}/stand-in", flush=True)
    backend = None
    if args.with_backend:
        command = [sys.executable, os.path.abspath(__file__), "--only-backend", "--port", str(args.port), "--backend-port", str(args.backend_port)]
        backend = subprocess.Popen(command + (["--keep"] if args.keep else []), cwd=REPO)
        print(f"OCS VR backend: http://localhost:{args.backend_port}", flush=True)
    try:
        app.run(host="localhost", port=args.port, debug=False, threaded=True)
    finally:
        if backend:
            backend.terminate()
            backend.wait()


if __name__ == "__main__":
    sys.exit(main())
