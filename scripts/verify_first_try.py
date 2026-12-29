#!/usr/bin/env python3
# This code was generated using Claude (Anthropic).
"""Verify the first-try predictor (model/first_try.py, api/first_try_api.py, templates/first_try.html).

- The data: at least 50 rows, two number inputs and a 0/1 label, and the generator rebuilds the same file.
- The model: 20% of the rows hidden as a test set, no row in both sets, both accuracies reported and better
  than guessing, and predictions that move the right way (more practice up, more steps down).
- The API: good input gives a chance and a decision; missing, wrong-type, out-of-range and non-JSON input
  are 400s, never a crash; the stats and the page answer without signing in.

Runs the real app against a throwaway SQLite database with the network blocked, and checksums the real
dev DB before and after to prove it was never touched. Needs PyTorch installed.

Usage:  python scripts/verify_first_try.py        (from the flask repo root)
Exit:   0 every check passed, 1 otherwise.
"""
import hashlib
import logging
import os
import re
import socket
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(REPO)
sys.path.insert(0, REPO)
os.environ.setdefault("SECRET_KEY", "verify-first-try")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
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

    from model import first_try

    # ── The data ─────────────────────────────────────────────────────────────────────────────
    print("Data")
    rows = first_try.load_rows()
    check("at least 50 rows", len(rows) >= 50, len(rows))
    check("two number inputs and a 0/1 label in every row",
          all(len(inputs) == 2 and label in (0.0, 1.0) for inputs, label in rows))
    check("both answers appear (some first tries, some not)", {label for _, label in rows} == {0.0, 1.0})
    before = sha256(first_try.DATA)
    subprocess.run([sys.executable, "scripts/make_first_try_data.py"], check=True, capture_output=True)
    check("scripts/make_first_try_data.py rebuilds exactly the same file", sha256(first_try.DATA) == before)

    # ── The model ────────────────────────────────────────────────────────────────────────────
    print("\nModel")
    train_rows, test_rows = first_try.split(rows)
    check("20% of the rows are hidden as the test set", len(test_rows) == round(len(rows) * 0.2), len(test_rows))
    check("every row is in exactly one set", len(train_rows) + len(test_rows) == len(rows))
    check("the split is the same every run", first_try.split(rows) == (train_rows, test_rows))

    model = first_try.FirstTryModel(rows)
    stats = model.stats()
    check("stats report train and test accuracy and the row counts",
          {"train_accuracy", "test_accuracy", "train_rows", "test_rows"} <= set(stats), stats)
    check("train accuracy is better than guessing (over 60%)", model.train_accuracy > 0.6, model.train_accuracy)
    check("test accuracy is better than guessing (over 60%)", model.test_accuracy > 0.6, model.test_accuracy)
    check("the model is the same every run (same seed)",
          abs(first_try.FirstTryModel(rows).predict(3, 7)[0] - model.predict(3, 7)[0]) < 1e-6)
    check("more missions done raises the chance", model.predict(10, 7)[0] > model.predict(1, 7)[0])
    check("more steps lowers the chance", model.predict(5, 12)[0] < model.predict(5, 3)[0])
    chance, decision = model.predict(5, 6)
    check("a chance is between 0 and 1 and the decision follows the 0.5 threshold",
          0 <= chance <= 1 and decision == (chance >= 0.5), (chance, decision))

    # ── The API ──────────────────────────────────────────────────────────────────────────────
    print("\nAPI")

    def no_network(*_args, **_kwargs):
        raise OSError("network blocked by verify_first_try.py")
    socket.socket.connect = no_network

    from sqlalchemy import create_engine
    from main import app, db
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='first-try-'), 'new.db')}")
        db.create_all()
    app.config["TESTING"] = True
    app.config["PROPAGATE_EXCEPTIONS"] = False
    logging.disable(logging.CRITICAL)
    client = app.test_client()  # never signed in: these routes are public

    r = client.post("/api/first-try/predict", json={"missions_done": 10, "steps": 4})
    body = r.get_json() or {}
    check("a good request is a 200 with a chance, a yes/no decision and what it means",
          r.status_code == 200 and 0 <= body.get("chance", -1) <= 1 and isinstance(body.get("first_try"), bool)
          and "chance of a first try" in body.get("meaning", ""), f"{r.status_code} {body}")
    low = client.post("/api/first-try/predict", json={"missions_done": 0, "steps": 12}).get_json() or {}
    check("a new learner on a long mission gets 'offer hints'",
          low.get("first_try") is False and "hints" in low.get("meaning", ""), low)
    check("what it means is said with the word lesson", "finish the lesson" in body.get("meaning", "") and "before the lesson" in low.get("meaning", ""), (body, low))
    check("a whole number sent as 4.0 is accepted",
          client.post("/api/first-try/predict", json={"missions_done": 4.0, "steps": 6}).status_code == 200)

    bad = [
        ("missing missions_done", {"steps": 5}),
        ("missing steps", {"missions_done": 5}),
        ("missions_done as text", {"missions_done": "five", "steps": 5}),
        ("steps as true", {"missions_done": 5, "steps": True}),
        ("a fraction", {"missions_done": 2.5, "steps": 5}),
        ("negative missions_done", {"missions_done": -1, "steps": 5}),
        ("steps of 0", {"missions_done": 5, "steps": 0}),
        ("steps over 50", {"missions_done": 5, "steps": 51}),
        ("missions_done over 100", {"missions_done": 101, "steps": 5}),
        ("null", {"missions_done": None, "steps": 5}),
    ]
    for label, payload in bad:
        r = client.post("/api/first-try/predict", json=payload)
        check(f"{label} is a 400 with a message", r.status_code == 400 and (r.get_json() or {}).get("message"),
              f"{r.status_code} {r.get_data(as_text=True)[:120]}")
    r = client.post("/api/first-try/predict", data='{"missions_done": NaN, "steps": 5}', content_type="application/json")
    check("NaN is a 400, not a crash", r.status_code == 400, r.status_code)
    r = client.post("/api/first-try/predict", data="not json", content_type="application/json")
    check("a body that isn't JSON is a 400", r.status_code == 400, r.status_code)
    r = client.post("/api/first-try/predict", json=[1, 2])
    check("a JSON list instead of an object is a 400", r.status_code == 400, r.status_code)

    r = client.get("/api/first-try/stats")
    body = r.get_json() or {}
    check("GET /api/first-try/stats works without signing in and says the data is practice data",
          r.status_code == 200 and body.get("practice_data") is True and "test_accuracy" in body, f"{r.status_code} {body}")
    r = client.get("/first-try")
    page = r.get_data(as_text=True)
    check("GET /first-try serves the page, which says the data is practice data",
          r.status_code == 200 and "Practice data" in page and "first-try-form" in page, r.status_code)
    words = re.sub(r"<script.*?</script>|<[^>]*>", " ", page, flags=re.S).lower()
    check("the page calls them lessons and nothing else", "lesson" in words and "mission" not in words, words[:200])

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)

    print(f"\nTrain accuracy {model.train_accuracy:.1%} on {model.train_rows} rows, "
          f"test accuracy {model.test_accuracy:.1%} on {model.test_rows} hidden rows")
    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
