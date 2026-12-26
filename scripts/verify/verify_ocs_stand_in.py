#!/usr/bin/env python3
"""Verify scripts/ocs_stand_in.py, the stand-in for the OCS sign-in: that it answers the way OCS Flask does, that every
way it can misbehave does what it says, and that it refuses to run on a server.

Usage:  python scripts/verify/verify_ocs_stand_in.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import http.client, json, os, subprocess, sys, threading, time

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(REPO, "scripts"))
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        _failures.append(label)


def main():
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    from werkzeug.serving import make_server
    import ocs_stand_in
    server = make_server("127.0.0.1", 0, ocs_stand_in.create_app(), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def ask(method, path, body=None, cookie=None, origin=None):
        """(status, headers, text), or (None, {}, the error's name) when nothing was answered."""
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if cookie is not None:
            headers["Cookie"] = f"jwt_python_flask={cookie}"
        if origin:
            headers["Origin"] = origin
        try:
            connection.request(method, path, None if body is None else json.dumps(body), headers)
            answer = connection.getresponse()
            return answer.status, dict(answer.getheaders()), answer.read().decode()
        except (OSError, http.client.HTTPException) as error:
            return None, {}, type(error).__name__
        finally:
            connection.close()

    def sign_in(uid, password="anything"):
        return ask("POST", "/api/authenticate", {"uid": uid, "password": password})

    def token(uid, expired=False):
        return json.loads(ask("GET", f"/stand-in/token/{uid}{'?expired=1' if expired else ''}")[2])["token"]

    status, headers, _ = sign_in("ocs_ada")
    cookie = headers.get("Set-Cookie", "")
    check("signing in answers 200 with the token in the cookie OCS uses", status == 200 and cookie.startswith("jwt_python_flask=ey") and "HttpOnly" in cookie, cookie[:40])
    status, _, text = ask("GET", "/api/id", cookie=cookie.split(";")[0].split("=", 1)[1])
    who = json.loads(text)
    check("and that cookie is Ada", status == 200 and (who["uid"], who["role"], who["is_teacher"], who["limited"]) == ("ocs_ada", "User", False, False), text[:120])
    check("a wrong password is a 401", sign_in("ocs_ada", "wrong")[0] == 401)
    check("somebody who isn't there is a 401", sign_in("nobody")[0] == 401)
    check("a uid that is a list is a 401", sign_in(["ocs_ada"])[0] == 401)
    check("an account that has expired is a 403", sign_in("ocs_expired")[0] == 403 and ask("GET", "/api/id", cookie=token("ocs_expired"))[0] == 403)
    status, _, text = ask("GET", "/api/id", cookie=token("ocs_pending"))
    check("an account nobody has verified gets a cookie, and a 403 with the reason", sign_in("ocs_pending")[0] == 200 and status == 403 and "pending" in text, text)
    for label, bad in (("no token", None), ("a made up one", "made.up.token"), ("one that is over", token("ocs_ada", expired=True))):
        check(f"{label} is a 401", ask("GET", "/api/id", cookie=bad)[0] == 401)
    teacher, guest = (json.loads(ask("GET", "/api/id", cookie=token(uid))[2]) for uid in ("ocs_teacher", "ocs_guest"))
    check("a teacher and a guest are told apart", teacher["is_teacher"] is True and guest["limited"] is True)
    check("signing out drops the cookie", "Max-Age=0" in ask("DELETE", "/api/authenticate")[1].get("Set-Cookie", ""))

    ada = token("ocs_ada")
    seen = {}
    for mode in ("down", "html", "redirect", "error", "empty"):
        ask("POST", "/stand-in/mode", {"mode": mode})
        seen[mode] = ask("GET", "/api/id", cookie=ada)
    check("down hangs up without an answer", seen["down"][0] is None, seen["down"])
    check("html is a page with a 200", seen["html"][0] == 200 and "<html" in seen["html"][2].lower() or seen["html"][2].startswith("<!doctype"), seen["html"])
    check("redirect sends you to /login", seen["redirect"][0] == 302 and seen["redirect"][1].get("Location") == "/login", seen["redirect"][:1])
    check("error is a 500, and empty names nobody", seen["error"][0] == 500 and json.loads(seen["empty"][2]) == {})
    ask("POST", "/stand-in/mode", {"mode": "slow", "seconds": 0.6})
    began = time.monotonic()
    status = ask("GET", "/api/id", cookie=ada)[0]
    check("slow waits, and then answers", status == 200 and time.monotonic() - began >= 0.6)
    check("a mode it doesn't know is a 400", ask("POST", "/stand-in/mode", {"mode": "sideways"})[0] == 400)
    ask("POST", "/stand-in/mode", {"mode": "ok"})
    check("and ok is ok again", ask("GET", "/api/id", cookie=ada)[0] == 200)

    status, headers, _ = ask("GET", "/stand-in/sign-in/ocs_ben?next=http://localhost:4500/vrexperience/")
    check("a browser can be signed in and sent on", status == 302 and headers["Location"] == "http://localhost:4500/vrexperience/" and "jwt_python_flask=" in headers["Set-Cookie"])
    check("but only on this computer", ask("GET", "/stand-in/sign-in/ocs_ben?next=https://elsewhere.example/")[0] == 404)
    check("only pages on this computer may read its answers",
          ask("GET", "/api/id", cookie=ada, origin="http://localhost:4500")[1].get("Access-Control-Allow-Origin") == "http://localhost:4500"
          and "Access-Control-Allow-Origin" not in ask("GET", "/api/id", cookie=ada, origin="http://localhost.elsewhere.example")[1])
    server.shutdown()

    for setting, value in (("IS_PRODUCTION", "true"), ("IS_PRODUCTION", "1"), ("DB_ENDPOINT", "db.example")):
        try:
            done = subprocess.run([sys.executable, os.path.join(REPO, "scripts", "ocs_stand_in.py"), "--port", "0"], env={**os.environ, setting: value},
                                  capture_output=True, text=True, timeout=15)
            refused = done.returncode == 2 and "real server" in done.stderr
        except subprocess.TimeoutExpired:
            refused = False
        check(f"it refuses to run where {setting} is {value}", refused)

    print(f"\n{len(_failures)} failed" if _failures else "\nAll checks passed.")
    return 1 if _failures else 0


if __name__ == "__main__":
    sys.exit(main())
