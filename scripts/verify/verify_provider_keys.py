#!/usr/bin/env python3
"""Verify that the Gemini key is sent in a header, and is never in an address, an answer or the log: when Gemini answers,
when it refuses, and when it can't be reached. And that an error of the database doesn't show what was being saved.

Gemini is a small server on this computer, the key is made up, and the accounts live in a throwaway database.

Usage:  python scripts/verify/verify_provider_keys.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import logging, os, secrets, sys, tempfile, threading, warnings

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
KEY = "made-up-" + secrets.token_hex(12)
# As on the real server: elsewhere some of these routes are open to anybody and stop before they ask Gemini.
os.environ.update(SECRET_KEY=secrets.token_hex(32), DEFAULT_PASSWORD="Aa1!" + secrets.token_urlsafe(16), GEMINI_API_KEY=f" {KEY}\n", GROQ_API_KEY=f"{KEY}\n", GITHUB_TOKEN=f"{KEY}\r\n", IS_PRODUCTION="true")
os.environ.pop("DB_ENDPOINT", None)
os.environ["GROQ_SERVER"] = "http://127.0.0.1:9/groq"  # nobody listens there
warnings.filterwarnings("ignore")
PASSWORD = "Aa1!" + secrets.token_urlsafe(16)
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        _failures.append(label)


def main():
    from flask import Flask, jsonify, request
    from werkzeug.serving import make_server
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    asked, status = [], {"code": 200}
    gemini = Flask("gemini")

    @gemini.post("/model")
    def model():
        asked.append((request.full_path, request.headers.get("x-goog-api-key")))
        return jsonify({"candidates": [{"content": {"parts": [{"text": '{"summary": "fine"}'}]}}]}), status["code"]
    server = make_server("127.0.0.1", 0, gemini, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["GEMINI_SERVER"] = f"http://127.0.0.1:{server.server_port}/model"

    import __init__ as pkg
    from sqlalchemy import create_engine, text
    app, db = pkg.app, pkg.db
    check("a space or a line break around a key in .env doesn't count", {app.config[name] for name in ("GEMINI_API_KEY", "GROQ_API_KEY", "GITHUB_TOKEN")} == {KEY} == {os.environ["GITHUB_TOKEN"]})
    with app.app_context():
        said, hidden = "", db.engine.hide_parameters
        try:
            create_engine("sqlite://", hide_parameters=hidden).connect().execute(text("SELECT * FROM no_such_table WHERE x = :x"), {"x": "a-saved-value"})
        except Exception as error:
            said = str(error)
        check("an error of the database doesn't show the values it was given", hidden and "no_such_table" in said and "a-saved-value" not in said, said[:200])
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='provider-keys-'), 'new.db')}")
    import main  # noqa: F401  registers every model and blueprint
    from api import gemini_api
    from model.user import User
    gemini_api.time.sleep = lambda _seconds: None  # its waits between two tries
    logged = []

    class Kept(logging.Handler):
        def emit(self, record):
            logged.append(self.format(record))
    app.logger.handlers = [Kept()]
    app.logger.setLevel(logging.DEBUG)
    with app.app_context():
        db.create_all()
        User(name="Z", uid="zz_teacher", password=PASSWORD, role="Teacher").create().activate()
    client = app.test_client()
    r = client.post("/api/authenticate", base_url="https://localhost", json={"uid": "zz_teacher", "password": PASSWORD})
    # The real server's cookie is only for its own domain, so the test carries it over by itself.
    name, value = r.headers["Set-Cookie"].split(";")[0].split("=", 1)
    client.set_cookie(name, value, domain="localhost")
    assert client.get("/api/id", base_url="https://localhost").status_code == 200, "could not sign in"

    calls = (("POST", "/api/gemini", {"text": "hello"}), ("POST", "/api/gemini/analyze-log", {"log": "a line", "text": "a line"}), ("GET", "/api/gemini/health", None),
             ("POST", "/api/gemini/debug", {"text": "hello"}), ("POST", "/api/ainpc/prompt", {"prompt": "hello", "session_id": "s", "npc_type": "helper"}))
    for state, code in (("answers", 200), ("refuses", 400), ("is too busy", 503), ("can't be reached", None)):
        status["code"] = code or 200
        app.config["GEMINI_SERVER"] = "http://127.0.0.1:9/model" if code is None else os.environ["GEMINI_SERVER"]
        for method, path, body in calls:
            before = len(asked)
            answer = client.open(path, method=method, json=body, base_url="https://localhost")
            sent = asked[before:]
            if code is not None:
                check(f"{method} {path}, Gemini {state}: the key goes in the header and not in the address",
                      bool(sent) and all(key == KEY and KEY not in address for address, key in sent), f"{answer.status_code} {[(a.replace(KEY, '<key>'), k == KEY) for a, k in sent]}")
            check(f"{method} {path}, Gemini {state}: the answer has no key in it", KEY not in answer.get_data(as_text=True))
    check("something was logged, and never the key", len(logged) > 5 and not any(KEY in line for line in logged), [line.replace(KEY, "<key>")[:120] for line in logged if KEY in line][:3])
    server.shutdown()
    print(f"\n{len(_failures)} failed" if _failures else "\nAll checks passed.")
    return 1 if _failures else 0


if __name__ == "__main__":
    sys.exit(main())
