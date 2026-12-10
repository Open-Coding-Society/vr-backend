#!/usr/bin/env python3
# This code was generated using Claude (Anthropic).
"""Verify the Route Finder backend (api/route_api.py, model/route.py): the example networks, the checks
on a request, saving, listing and deleting searches, and the backup export and import.

Part 1 (plumbing) uses a small fake find_route, so it passes without the student's code.
Part 2 runs the student's real find_route on the expected cases (the CPT's testing evidence). While
find_route is not written it prints TODO for each case; those are not failures. They fail the run
only when find_route exists and gives a wrong answer.

Runs the real app against a throwaway SQLite database with the network blocked, and checksums the
real dev DB before and after to prove it was never touched.

Usage:  python scripts/verify_route.py        (from the flask repo root)
Exit:   0 all plumbing checks passed (and the student cases, if written, are right), 1 otherwise.
"""
import hashlib, logging, os, socket, sys, tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(REPO)
sys.path.insert(0, REPO)
os.environ.setdefault("SECRET_KEY", "verify-route")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Verify1!pass"
RING = {"network": "ring", "start": "pc", "goal": "server", "broken": []}
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        _failures.append(label)


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def fake_find_route(links, start, goal):
    """Fixed answer for the plumbing checks (not a search): [start] when start is goal, no route
    when every link is broken, else [start, goal]."""
    if start == goal:
        return [start]
    if not any(link["up"] for link in links):
        return []
    return [start, goal]


def valid_route(links, route_, start, goal):
    """True when route_ goes from start to goal, visits no device twice, and each step uses a link
    that is up (in either direction). This only checks an answer; it does not search."""
    if not route_ or route_[0] != start or route_[-1] != goal or len(set(route_)) != len(route_):
        return False
    up = {frozenset((link["a"], link["b"])) for link in links if link["up"]}
    return all(frozenset(step) in up for step in zip(route_, route_[1:]))


def main():
    real_before = sha256(REAL_DB) if os.path.exists(REAL_DB) else None

    def no_network(*_args, **_kwargs):
        raise OSError("network blocked by verify_route.py")
    socket.socket.connect = no_network

    from sqlalchemy import create_engine
    from main import app, db  # registers every model and blueprint
    from model.user import User
    from model import route
    from model.route import RouteSearch, utcnow
    import api.route_api as route_api
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='route-'), 'new.db')}")
        db.create_all()
    app.config["TESTING"] = True
    app.config["PROPAGATE_EXCEPTIONS"] = False
    logging.disable(logging.CRITICAL)

    real_find_route = route.find_route
    written = True
    try:
        real_find_route([], "a", "a")
    except NotImplementedError:
        written = False
    except Exception:
        pass  # written, maybe wrong: Part 2 says how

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

    def rows(uid=None):
        with app.app_context():
            query = RouteSearch.query
            if uid:
                query = query.filter_by(user_id=User.query.filter_by(_uid=uid).first().id)
            return query.count()

    def said(r, text):
        return text in ((r.get_json() or {}).get("message") or "")

    ada, bob = client_for("ada"), client_for("bob")

    # ── The example networks ──────────────────────────────────────────────────────────────────
    print("Example networks (model/dataconfigs/route_networks.json)")
    networks = route.get_networks()
    check("there are example networks, each with an id, a name, devices and links",
          len(networks) >= 3 and all({"id", "name", "devices", "links"} <= set(n) for n in networks), len(networks))
    check("network ids are unique", len({n["id"] for n in networks}) == len(networks))
    for n in networks:
        ids = [d["id"] for d in n["devices"]]
        link_ids = [link["id"] for link in n["links"]]
        check(f"{n['id']}: device and link ids are unique", len(set(ids)) == len(ids) and len(set(link_ids)) == len(link_ids))
        check(f"{n['id']}: every link joins two different devices of this network",
              all(link["a"] in ids and link["b"] in ids and link["a"] != link["b"] for link in n["links"]))
        check(f"{n['id']}: every device has a kind, a name and a position from 0 to 100",
              all(d.get("kind") in ("pc", "switch", "router", "server") and d.get("name")
                  and 0 <= d.get("x", -1) <= 100 and 0 <= d.get("y", -1) <= 100 for d in n["devices"]))
    ring = route.get_network("ring")
    links = route.links_for(ring, ["r2"])
    check("links_for marks only the broken links as down, with id, a, b and up",
          [link["up"] for link in links] == [True, False, True, True, True, True]
          and all(set(link) == {"id", "a", "b", "up"} for link in links), links)
    check("get_network returns None for an unknown id", route.get_network("moon") is None)
    networks[0]["name"] = "changed"
    check("get_networks hands out copies, so a caller can't change the data", route.get_networks()[0]["name"] != "changed")

    # ── Part 1: plumbing, with a fake find_route ──────────────────────────────────────────────
    print("\nPlumbing (uses a fake find_route)")
    if not written:
        r = ada.post("/api/route/find", json=RING)
        check("while find_route is not written, /find is a 501 that says so and saves nothing",
              r.status_code == 501 and said(r, "not written") and rows() == 0, f"{r.status_code} {rows()}")
    route.find_route = route_api.find_route = fake_find_route

    anonymous = app.test_client()
    for method, url in (("GET", "/api/route/networks"), ("POST", "/api/route/find"),
                        ("GET", "/api/route"), ("DELETE", "/api/route/1")):
        r = anonymous.open(url, method=method, json=RING)
        check(f"{method} {url} without signing in is a 401", r.status_code == 401, r.status_code)

    guest = client_for("visitor", role="Guest")
    r = guest.post("/api/route/find", json=RING)
    check("a guest account is refused (403) and nothing is saved", r.status_code == 403 and rows() == 0, f"{r.status_code} {rows()}")
    check("a guest cannot list networks either", guest.get("/api/route/networks").status_code == 403)

    r = ada.get("/api/route/networks")
    listed = (r.get_json() or {}).get("networks", [])
    check("GET /networks lists every example network", r.status_code == 200 and [n["id"] for n in listed] == [n["id"] for n in route.get_networks()],
          r.get_data(as_text=True)[:120])

    bad = (("no network", {"start": "pc", "goal": "server"}, "network"),
           ("an unknown network", {**RING, "network": "moon"}, "network"),
           ("a network that is a number", {**RING, "network": 3}, "network"),
           ("no start", {"network": "ring", "goal": "server"}, "start"),
           ("a start from another network", {**RING, "start": "laptop"}, "start"),
           ("a goal that is a list", {**RING, "goal": ["server"]}, "goal"),
           ("an unknown goal", {**RING, "goal": "printer"}, "goal"),
           ("broken that is not a list", {**RING, "broken": "r2"}, "broken"),
           ("a broken link from another network", {**RING, "broken": ["l1"]}, "broken"),
           ("a broken link id that is a number", {**RING, "broken": [2]}, "broken"))
    for label, body, field in bad:
        r = ada.post("/api/route/find", json=body)
        check(f"finding with {label} is a 400 naming {field}", r.status_code == 400 and said(r, field), f"{r.status_code} {r.get_data(as_text=True)[:100]}")
    check("the refused requests saved nothing", rows() == 0, rows())

    r = ada.post("/api/route/find", json={**RING, "broken": ["r4", "r2", "r2"]})
    saved = r.get_json() or {}
    check("a good search is a 201 with the fake route stored, broken links sorted and without repeats",
          r.status_code == 201 and saved.get("network") == "ring" and saved.get("start") == "pc" and saved.get("goal") == "server"
          and saved.get("broken") == ["r2", "r4"] and saved.get("route") == ["pc", "server"] and saved.get("found") is True
          and saved.get("uid") == "ada" and saved.get("id"), r.get_data(as_text=True)[:200])
    check("created_at is set by the server", (saved.get("created_at") or "").endswith("Z"), saved.get("created_at"))
    every = [link["id"] for link in ring["links"]]
    r = ada.post("/api/route/find", json={**RING, "broken": every})
    none = r.get_json() or {}
    check("a search with no route is saved with an empty route and found false",
          r.status_code == 201 and none.get("route") == [] and none.get("found") is False, r.get_data(as_text=True)[:200])
    bob.post("/api/route/find", json={"network": "home", "start": "laptop", "goal": "server"})

    r = ada.get("/api/route")
    mine = r.get_json()
    check("GET /api/route lists only your own searches, newest first",
          r.status_code == 200 and [s["id"] for s in mine] == [none.get("id"), saved.get("id")], mine)
    check("bob sees only his own", [s["network"] for s in bob.get("/api/route").get_json()] == ["home"])

    r = bob.delete(f"/api/route/{saved['id']}")
    check("deleting someone else's search is a 403 and it stays", r.status_code == 403 and rows("ada") == 2, f"{r.status_code} {rows('ada')}")
    r = ada.delete("/api/route/99999")
    check("deleting a search that does not exist is a 404", r.status_code == 404, r.status_code)
    r = ada.delete(f"/api/route/{saved['id']}")
    check("deleting your own search works (200)", r.status_code == 200 and rows("ada") == 1, f"{r.status_code} {rows('ada')}")

    # end to end with the student's real find_route: the API saves what it returns
    if written:
        route.find_route = route_api.find_route = real_find_route
        before = rows()
        r = ada.post("/api/route/find", json={**RING, "broken": ["r2"]})
        body = r.get_json() or {}
        check("with the real find_route, breaking r2 saves the route the other way round the ring",
              r.status_code == 201 and body.get("route") == ["pc", "router_a", "router_c", "router_d", "server"]
              and body.get("found") is True and rows() == before + 1, f"{r.status_code} {r.get_data(as_text=True)[:160]}")
        ada.delete(f"/api/route/{body.get('id')}")
        route.find_route = route_api.find_route = fake_find_route

    # migration: counted, exported and imported like every other table (README, "Adding a new model?")
    admin = client_for("boss", role="Admin")
    r = admin.get("/api/export/counts")
    check("/api/export/counts includes route_searches", (r.get_json() or {}).get("counts", {}).get("route_searches") == 2, r.get_data(as_text=True)[:160])
    r = ada.get("/api/export/route_searches")
    check("exporting searches needs an Admin (403 for a user)", r.status_code == 403, r.status_code)
    r = admin.get("/api/export/route_searches")
    exported = (r.get_json() or {}).get("route_searches", [])
    check("an Admin exports every search with its owner's uid", r.status_code == 200 and len(exported) == 2 and {s["uid"] for s in exported} == {"ada", "bob"}, r.get_data(as_text=True)[:160])
    check("/api/export/all carries them too", len((admin.get("/api/export/all").get_json() or {}).get("route_searches", [])) == 2)
    r = admin.post("/api/export/import/route_searches", json={"route_searches": exported})
    stats = (r.get_json() or {}).get("route_searches", {})
    check("importing searches that are already here skips them all", (stats.get("imported"), stats.get("skipped"), stats.get("failed")) == (0, 2, 0) and rows() == 2, stats)
    with app.app_context():
        RouteSearch.query.delete()
        db.session.commit()
    orphan = {**exported[0], "uid": "gone"}
    r = admin.post("/api/export/import/route_searches", json={"route_searches": exported + [orphan]})
    stats = (r.get_json() or {}).get("route_searches", {})
    check("importing into an empty table restores every search; one whose owner is gone is reported as failed",
          (stats.get("imported"), stats.get("skipped"), stats.get("failed")) == (2, 0, 1) and rows() == 2, stats)
    r = admin.get("/api/export/route_searches")
    strip = lambda rows_: sorted(({k: v for k, v in s.items() if k != "id"} for s in rows_), key=lambda s: s["uid"])
    check("the restored searches equal the exported ones, times included",
          strip((r.get_json() or {}).get("route_searches", [])) == strip(exported))
    r = admin.post("/api/export/import/route_searches", json={"route_searches": exported})
    check("importing the same rows again still skips them", ((r.get_json() or {}).get("route_searches", {}).get("skipped")) == 2 and rows() == 2)
    r = admin.post("/api/export/import", json={"route_searches": exported})
    check("/api/export/import takes them as well (all skipped here)", ((r.get_json() or {}).get("results", {}).get("route_searches", {}).get("skipped")) == 2, r.get_data(as_text=True)[:200])
    r = ada.post("/api/export/import/route_searches", json={"route_searches": exported})
    check("importing needs an Admin (403 for a user)", r.status_code == 403, r.status_code)

    with app.app_context():
        User.query.filter_by(_uid="ada").first().delete()
        check("deleting an account deletes its searches", RouteSearch.query.count() == 1)

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)

    # ── Part 2: the student's find_route ──────────────────────────────────────────────────────
    print("\nfind_route (written by the student)")
    route.find_route = real_find_route
    todo = 0

    def student(label, network_id, start, goal, broken=(), length=None, exact=None):
        """length: the shortest route's number of devices (0 for no route). exact: the one right answer."""
        nonlocal todo
        links_ = route.links_for(route.get_network(network_id), list(broken))
        try:
            got = route.find_route(links_, start, goal)
        except NotImplementedError:
            todo += 1
            print(f"TODO  find_route is not written yet   ({label})")
            return
        except Exception as e:  # the student's code crashed: that is a wrong answer
            check(label, False, f"{type(e).__name__}: {e}")
            return
        if exact is not None:
            ok = got == exact
        elif length == 0:
            ok = got == []
        else:
            ok = isinstance(got, list) and len(got) == length and valid_route(links_, got, start, goal)
        check(label, ok, got)

    student("(a) ring, nothing broken: a shortest route, 5 devices", "ring", "pc", "server", length=5)
    student("(b) ring, r2 broken: the other way round", "ring", "pc", "server", ["r2"],
            exact=["pc", "router_a", "router_c", "router_d", "server"])
    student("(c) ring, r2 and r4 broken: no route", "ring", "pc", "server", ["r2", "r4"], length=0)
    student("(d) start is the goal: just that device", "ring", "pc", "pc", exact=["pc"])
    student("(e) cables work both ways: server to pc, 5 devices", "ring", "server", "pc", length=5)
    student("(f) home, nothing broken: the only route", "home", "laptop", "server",
            exact=["laptop", "switch", "router", "server"])
    student("(g) home, l2 broken: no route (one path, no backup)", "home", "laptop", "server", ["l2"], length=0)
    student("(h) campus, nothing broken: the short way through ISP router 1", "campus", "student_pc", "cloud_server",
            exact=["student_pc", "school_switch", "school_router", "isp_1", "cloud_router", "cloud_server"])
    student("(i) campus, c6 broken: the long way through the backbone", "campus", "student_pc", "cloud_server", ["c6"],
            exact=["student_pc", "school_switch", "school_router", "isp_2", "backbone", "cloud_router", "cloud_server"])
    student("(j) campus, both school router links broken: no route", "campus", "student_pc", "cloud_server", ["c4", "c5"], length=0)
    student("(k) campus, teacher to student: through the switch only", "campus", "teacher_pc", "student_pc",
            exact=["teacher_pc", "school_switch", "student_pc"])
    student("(l) a broken link far from the route changes nothing", "ring", "pc", "router_a", ["r6"],
            exact=["pc", "router_a"])
    if todo:
        print(f"({todo} student cases waiting for find_route; they do not count as failures)")

    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
