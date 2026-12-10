#!/usr/bin/env python3
# This code was generated using Claude (Anthropic).
"""Verify the resources scraper backend (api/resources_api.py, model/resource_item.py): the parse of a
fixed page, urljoin, the http and https filter, saving without duplicates (a second sync saves 0), the
routes' sign-in and role checks, and the backup export and import.

The page fetch is replaced by a fixed HTML string and the network is blocked, so nothing here reads
the real site. The real dev DB is checksummed before and after to prove it was never touched.

Usage:  python scripts/verify_resources.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import hashlib, logging, os, socket, sys, tempfile
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(REPO)
sys.path.insert(0, REPO)
os.environ.setdefault("SECRET_KEY", "verify-resources")

REAL_DB = os.path.join(REPO, "instance", "volumes", "user_management.db")
PASSWORD = "Verify1!pass"
SOURCE = "https://pages.opencodingsociety.com/topics/"

FIXED_HTML = """
<html><body>
<article class="topics-browser__card" data-topic-url="/tools/os">
  <h2><a href="/tools/os?context=topics">Operating System and Tools Setup</a></h2>
  <p class="topics-browser__metadata">devops</p>
</article>
<article class="topics-browser__card">
  <h2><a href="/systems/login/architecture/?context=topics">Login Architecture</a></h2>
  <p class="topics-browser__metadata">systems</p>
</article>
<article class="topics-browser__card">
  <h2><a href="https://example.org/full/url">Already a full url</a></h2>
  <p class="topics-browser__metadata">flask &middot; devops</p>
</article>
<article class="topics-browser__card">
  <h2><a href="/tools/os?context=topics">Operating System and Tools Setup again</a></h2>
  <p class="topics-browser__metadata">devops</p>
</article>
<article class="topics-browser__card">
  <h2><a href="javascript:alert(1)">A script link</a></h2>
  <p class="topics-browser__metadata">devops</p>
</article>
<article class="topics-browser__card">
  <h2><a href="mailto:someone@example.org">A mail link</a></h2>
  <p class="topics-browser__metadata">devops</p>
</article>
<article class="topics-browser__card">
  <h2><a href="ftp://example.org/file">An ftp link</a></h2>
  <p class="topics-browser__metadata">devops</p>
</article>
<article class="topics-browser__card">
  <h2><a href="/csa/unit_01/1_1?context=topics">A Java lesson</a></h2>
  <p class="topics-browser__metadata">java &middot; algorithms</p>
</article>
<article class="topics-browser__card">
  <h2>No link here</h2>
  <p class="topics-browser__metadata">devops</p>
</article>
</body></html>
"""
SECOND_HTML = FIXED_HTML.replace("</body>", """<article class="topics-browser__card">
  <h2><a href="/tools/vscode?context=topics">VSCode Setup</a></h2>
  <p class="topics-browser__metadata">devops</p>
</article></body>""")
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
        raise OSError("network blocked by verify_resources.py")
    socket.socket.connect = no_network

    import requests
    from sqlalchemy import create_engine
    from main import app, db  # registers every model and blueprint
    from model.user import User
    from model import resource_item
    from model.resource_item import ResourceItem, parse_resources, save_unique_items, utcnow
    import api.resources_api as resources_api
    with app.app_context():
        db.engines[None] = create_engine(f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='resources-'), 'new.db')}")
        db.create_all()
    app.config["TESTING"] = True
    app.config["PROPAGATE_EXCEPTIONS"] = False
    logging.disable(logging.CRITICAL)

    page = {"html": FIXED_HTML}

    def fixed_scrape(url=SOURCE):
        return parse_resources(page["html"], url)
    resource_item.scrape_resources = resources_api.scrape = fixed_scrape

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

    def rows():
        with app.app_context():
            return ResourceItem.query.count()

    # ── The scraper's parse ───────────────────────────────────────────────────────────────────
    print("Parsing a fixed page")
    items = parse_resources(FIXED_HTML, SOURCE)
    urls = [i["url"] for i in items]
    check("the scraper keeps only the devops and systems lessons, once each",
          urls == ["https://pages.opencodingsociety.com/tools/os",
                   "https://pages.opencodingsociety.com/systems/login/architecture/",
                   "https://example.org/full/url"], urls)
    check("a relative link becomes a full url with urljoin", urls[0].startswith(SOURCE[:-len("topics/")]) and urls[1].startswith("https://"))
    check("a full url is kept as it is", "https://example.org/full/url" in urls)
    check("the query string is dropped, so ?context=topics does not make a second copy", not any("?" in u for u in urls))
    check("javascript:, mailto: and ftp: links are dropped", not any(u.split(":")[0] not in ("http", "https") for u in urls) and len(items) == 3)
    check("a card with no link is skipped", all(i["title"] != "No link here" for i in items))
    check("every item has a title and the source page",
          all(i["title"] and i["source"] == SOURCE for i in items) and items[0]["title"] == "Operating System and Tools Setup", items[0])
    check("a lesson in another category (java) is left out", "https://pages.opencodingsociety.com/csa/unit_01/1_1" not in urls)
    check("an empty page gives an empty list", parse_resources("", SOURCE) == [] and parse_resources("<html></html>", SOURCE) == [])

    # ── The fetch: header, timeout, raise_for_status, delay ───────────────────────────────────
    print("\nFetching (requests is mocked)")
    seen = {}

    class FakeResponse:
        text = "<html>ok</html>"

        def __init__(self, bad=False):
            self.bad = bad

        def raise_for_status(self):
            seen["raised"] = True
            if self.bad:
                raise requests.HTTPError("500")

    def fake_get(url, headers=None, timeout=None):
        seen.update(url=url, headers=headers, timeout=timeout)
        return FakeResponse(bad=seen.get("bad", False))

    with mock.patch.object(resource_item.requests, "get", fake_get), mock.patch.object(resource_item.time, "sleep") as sleep:
        text = resource_item.fetch_page(SOURCE)
    check("fetch_page returns the page text", text == "<html>ok</html>")
    check("it sends a clear User-Agent", "OCSVR" in seen["headers"]["User-Agent"], seen.get("headers"))
    check("it uses a 10 second timeout", seen["timeout"] == 10, seen.get("timeout"))
    check("it calls raise_for_status()", seen.get("raised") is True)
    check("it waits before the request (polite delay)", sleep.call_count == 1 and sleep.call_args[0][0] >= 1, sleep.call_args)
    seen["bad"] = True
    with mock.patch.object(resource_item.requests, "get", fake_get), mock.patch.object(resource_item.time, "sleep"):
        try:
            resource_item.fetch_page(SOURCE)
            failed = False
        except requests.HTTPError:
            failed = True
    check("a bad status raises instead of parsing an error page", failed)

    # ── The routes ────────────────────────────────────────────────────────────────────────────
    print("\nRoutes")
    anonymous = app.test_client()
    for method, url in (("POST", "/api/resources/sync"), ("GET", "/api/resources")):
        r = anonymous.open(url, method=method)
        check(f"{method} {url} without signing in is a 401", r.status_code == 401, r.status_code)

    student, teacher, admin = client_for("ada"), client_for("tess", role="Teacher"), client_for("boss", role="Admin")
    r = student.post("/api/resources/sync")
    check("a student cannot sync (403) and nothing is saved", r.status_code == 403 and rows() == 0, f"{r.status_code} {rows()}")

    r = teacher.get("/api/resources")
    check("a signed-in account can list; the table starts empty", r.status_code == 200 and r.get_json() == [], r.get_data(as_text=True)[:100])

    r = admin.post("/api/resources/sync")
    first = r.get_json() or {}
    check("the first sync scrapes 3 and saves 3", r.status_code == 200 and first.get("scraped_count") == 3 and first.get("new_saved_count") == 3 and rows() == 3, first)
    r = admin.post("/api/resources/sync")
    second = r.get_json() or {}
    check("the second sync scrapes 3 and saves 0 (no duplicates)", r.status_code == 200 and second.get("scraped_count") == 3 and second.get("new_saved_count") == 0 and rows() == 3, second)

    page["html"] = SECOND_HTML
    r = teacher.post("/api/resources/sync")
    third = r.get_json() or {}
    check("a Teacher can sync; a page with one new lesson saves exactly 1", r.status_code == 200 and third.get("scraped_count") == 4 and third.get("new_saved_count") == 1 and rows() == 4, third)

    r = student.get("/api/resources")
    listed = r.get_json() or []
    check("a student lists all four, newest first, with every field",
          r.status_code == 200 and len(listed) == 4 and listed[0]["title"] == "VSCode Setup"
          and all({"id", "title", "url", "source", "created_at"} <= set(i) and i["created_at"].endswith("Z") for i in listed), listed[:1])
    check("each url is saved once", len({i["url"] for i in listed}) == 4)

    def broken_scrape(url=SOURCE):
        raise requests.ConnectionError("site down")
    resources_api.scrape = broken_scrape
    r = admin.post("/api/resources/sync")
    check("when the site cannot be read the sync is a 502 and saves nothing", r.status_code == 502 and rows() == 4, f"{r.status_code} {rows()}")
    resources_api.scrape = fixed_scrape

    with app.app_context():
        check("save_unique_items called directly skips known urls and counts only new ones",
              save_unique_items(parse_resources(SECOND_HTML, SOURCE)) == 0
              and save_unique_items([{"title": "Extra", "url": "https://example.org/extra", "source": SOURCE}]) == 1)
    with app.app_context():
        ResourceItem.query.filter_by(url="https://example.org/extra").delete()
        db.session.commit()

    # ── Backup: counted, exported and imported like every other table ─────────────────────────
    print("\nBackup")
    r = admin.get("/api/export/counts")
    check("/api/export/counts includes resource_items", (r.get_json() or {}).get("counts", {}).get("resource_items") == 4, r.get_data(as_text=True)[:160])
    r = teacher.get("/api/export/resource_items")
    check("exporting needs an Admin (403 for a teacher)", r.status_code == 403, r.status_code)
    r = admin.get("/api/export/resource_items")
    exported = (r.get_json() or {}).get("resource_items", [])
    check("an Admin exports every item", r.status_code == 200 and len(exported) == 4, r.get_data(as_text=True)[:160])
    check("/api/export/all carries them too", len((admin.get("/api/export/all").get_json() or {}).get("resource_items", [])) == 4)
    r = admin.post("/api/export/import/resource_items", json={"resource_items": exported})
    stats = (r.get_json() or {}).get("resource_items", {})
    check("importing items that are already here skips them all", (stats.get("imported"), stats.get("skipped"), stats.get("failed")) == (0, 4, 0) and rows() == 4, stats)
    with app.app_context():
        ResourceItem.query.delete()
        db.session.commit()
    bad = {"title": "Bad", "url": "javascript:alert(1)", "source": SOURCE}
    r = admin.post("/api/export/import/resource_items", json={"resource_items": exported + [bad]})
    stats = (r.get_json() or {}).get("resource_items", {})
    check("importing into an empty table restores every item; a non-http url is reported as failed",
          (stats.get("imported"), stats.get("skipped"), stats.get("failed")) == (4, 0, 1) and rows() == 4, stats)
    r = admin.get("/api/export/resource_items")
    strip = lambda rows_: sorted(({k: v for k, v in i.items() if k != "id"} for i in rows_), key=lambda i: i["url"])
    check("the restored items equal the exported ones, times included", strip((r.get_json() or {}).get("resource_items", [])) == strip(exported))
    r = admin.post("/api/export/import", json={"resource_items": exported})
    check("/api/export/import takes them as well (all skipped here)", ((r.get_json() or {}).get("results", {}).get("resource_items", {}).get("skipped")) == 4, r.get_data(as_text=True)[:200])
    r = student.post("/api/export/import/resource_items", json={"resource_items": exported})
    check("importing needs an Admin (403 for a student)", r.status_code == 403, r.status_code)

    real_after = sha256(REAL_DB) if os.path.exists(REAL_DB) else None
    check("the real dev database was not touched", real_before == real_after)

    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
