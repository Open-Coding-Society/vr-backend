#!/usr/bin/env python3
# This code was generated using Claude (Anthropic).
"""Verify the OCS VR game profile API (api/vr_profile_api.py, model/vr_profile.py): saving and reading
the signed-in learner's game, the checks on a save, that nobody reaches somebody else's, the newer-copy
conflict (409), and backup export and import.

Runs the real app against a throwaway SQLite database with the network blocked, and checksums the
real dev DB before and after to prove it was never touched.

Usage:  python scripts/verify/verify_vr_profile.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, logging, os, socket, sys, tempfile, time

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
sys.path.insert(0, REPO)
os.environ.setdefault("SECRET_KEY", "verify-vr-profile")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Verify1!pass"
# A save in the game's shape (vr-game scripts/save/save_service.gd, schema 2).
SAVE = {"schema_version": 2, "learner_uid": None, "free_play": {"build_computer.install_ram": {"best_score": 90}},
        "story": {"irl": {"current": "setup_pc.unbox", "completed": ["setup_pc.unbox"], "results": {}}},
        "open_world": {"layout": [], "unlocked_items": []}, "settings": {"input": "controllers"}}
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

    def no_network(*_args, **_kwargs):
        raise OSError("network blocked by verify_vr_profile.py")
    socket.socket.connect = no_network

    from sqlalchemy import create_engine
    from main import app, db  # registers every model and blueprint
    from model.user import User
    from model.vr_profile import VRProfile, DATA_MAX_BYTES, export_profiles, import_profiles, utcnow
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='vr-profile-'), 'new.db')}")
        db.create_all()
    app.config["TESTING"] = True
    app.config["PROPAGATE_EXCEPTIONS"] = False
    logging.disable(logging.CRITICAL)

    def client_for(uid, role="User"):
        with app.app_context():
            user = User.query.filter_by(_uid=uid).first()
            if user is None:
                user = User(name=f"{uid.title()} Person", uid=uid, password=PASSWORD, role=role).create()
            user.active, user.last_verified = True, utcnow()
            db.session.commit()
        client = app.test_client()
        r = client.post("/api/authenticate", json={"uid": uid, "password": PASSWORD})
        assert r.status_code == 200, f"could not sign in as {uid}: {r.status_code}"
        return client

    def count():
        with app.app_context():
            return VRProfile.query.count()

    def said(r, text):
        return text in ((r.get_json() or {}).get("message") or "")

    ada, bob, admin = client_for("ada"), client_for("bob"), client_for("boss", role="Admin")

    # nobody signed in
    anonymous = app.test_client()
    for method in ("GET", "PUT"):
        r = anonymous.open("/api/vr/profile", method=method, json={"schema_version": 2, "data": SAVE})
        check(f"{method} /api/vr/profile without signing in is a 401", r.status_code == 401, r.status_code)
    check("nothing was saved without a sign-in", count() == 0, count())

    # first save
    r = ada.get("/api/vr/profile")
    check("a learner with no save yet gets a 404", r.status_code == 404, r.status_code)
    r = ada.put("/api/vr/profile", json={"schema_version": 2, "data": SAVE})
    saved = r.get_json() or {}
    check("saving is a 200 with the save, the learner and when", r.status_code == 200 and saved.get("data") == SAVE
          and saved.get("learner_id") == "ada" and saved.get("schema_version") == 2 and str(saved.get("updated_at", "")).endswith("Z"),
          r.get_data(as_text=True)[:160])
    r = ada.get("/api/vr/profile")
    check("reading it back gives the same save", r.status_code == 200 and r.get_json() == saved, r.get_data(as_text=True)[:160])

    # the checks on a save
    for label, body, field in (("no schema_version", {"data": SAVE}, "schema_version"),
                               ("schema_version as text", {"schema_version": "2", "data": SAVE}, "schema_version"),
                               ("schema_version true", {"schema_version": True, "data": SAVE}, "schema_version"),
                               ("schema_version 0", {"schema_version": 0, "data": SAVE}, "schema_version"),
                               ("no data", {"schema_version": 2}, "data"),
                               ("data that is a list", {"schema_version": 2, "data": [1, 2]}, "data"),
                               ("data that is text", {"schema_version": 2, "data": "{}"}, "data"),
                               ("data over the size limit", {"schema_version": 2, "data": {"big": "x" * (DATA_MAX_BYTES + 1)}}, "data"),
                               ("an updated_at that isn't a time", {"schema_version": 2, "data": SAVE, "updated_at": "soon"}, "updated_at")):
        r = ada.put("/api/vr/profile", json=body)
        check(f"saving with {label} is a 400 naming {field}", r.status_code == 400 and said(r, field), f"{r.status_code} {r.get_data(as_text=True)[:100]}")
    r = ada.get("/api/vr/profile")
    check("the refused saves changed nothing", (r.get_json() or {}).get("data") == SAVE)

    # only your own
    r = bob.get("/api/vr/profile")
    check("another learner doesn't see it: they get their own (none yet, 404)", r.status_code == 404, r.status_code)
    r = bob.put("/api/vr/profile", json={"schema_version": 2, "data": {"settings": {"input": "hands"}}, "learner_id": "ada"})
    check("a save always goes to the signed-in account, whatever the body says", r.status_code == 200
          and (r.get_json() or {}).get("learner_id") == "bob" and (ada.get("/api/vr/profile").get_json() or {}).get("data") == SAVE)
    check("one profile each", count() == 2, count())

    # a newer save from another device
    seen = saved["updated_at"]
    time.sleep(1.1)
    newer = dict(SAVE, settings={"input": "hands"})
    r = ada.put("/api/vr/profile", json={"schema_version": 2, "data": newer, "updated_at": seen})
    check("saving on top of the copy you have is a 200", r.status_code == 200, r.status_code)
    r = ada.put("/api/vr/profile", json={"schema_version": 2, "data": SAVE, "updated_at": seen})
    body = r.get_json() or {}
    check("saving from an older copy is a 409 with the newer save, which is kept", r.status_code == 409
          and body.get("data") == newer and said(r, "newer") and (ada.get("/api/vr/profile").get_json() or {}).get("data") == newer,
          r.get_data(as_text=True)[:160])
    r = ada.put("/api/vr/profile", json={"schema_version": 2, "data": SAVE})
    check("a save without updated_at replaces it (last save wins)", r.status_code == 200
          and (ada.get("/api/vr/profile").get_json() or {}).get("data") == SAVE)

    # backup
    with app.app_context():
        exported = export_profiles()
    check("export gives each learner's profile by uid", sorted(p["learner_id"] for p in exported) == ["ada", "bob"], exported)
    r = admin.get("/api/export/vr_profiles")
    check("/api/export/vr_profiles gives them to an Admin", r.status_code == 200 and (r.get_json() or {}).get("total") == 2, r.get_data(as_text=True)[:160])
    r = ada.get("/api/export/vr_profiles")
    check("exporting needs an Admin (403 for a learner)", r.status_code == 403, r.status_code)
    with app.app_context():
        stats = import_profiles(exported)
        check("importing over the same data skips both (never overwrites newer progress)", stats["skipped"] == 2 and stats["imported"] == 0, stats)
        VRProfile.query.delete()
        db.session.commit()
        stats = import_profiles(exported + [{"learner_id": "nobody", "schema_version": 2, "data": {}},
                                            {"learner_id": "ada", "schema_version": 2, "data": "not an object"}])
        check("importing restores them, and refuses an unknown learner or a broken save", stats["imported"] == 2 and stats["failed"] == 2, stats)
        check("a restored profile keeps its save and time", export_profiles() == exported)
    r = admin.post("/api/export/import/vr_profiles", json={"vr_profiles": exported})
    check("/api/export/import/vr_profiles takes them too (all skipped here)",
          ((r.get_json() or {}).get("vr_profiles", {}).get("skipped")) == 2, r.get_data(as_text=True)[:200])
    r = admin.post("/api/export/import", json={"vr_profiles": exported})
    check("/api/export/import takes them as well", ((r.get_json() or {}).get("results", {}).get("vr_profiles", {}).get("skipped")) == 2, r.get_data(as_text=True)[:200])

    # the profile goes with the account
    with app.app_context():
        User.query.filter_by(_uid="ada").first().delete()
        check("deleting an account deletes its profile", VRProfile.query.count() == 1, VRProfile.query.count())

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)

    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
