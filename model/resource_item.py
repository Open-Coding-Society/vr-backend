# This code was generated using Claude (Anthropic).
"""
Ethical web scraper for OCS VR resources (AP CSP week 16 class assignment).

scrape_resources() fetches one public page of our own organization's site, the Open Coding Society
topics list at https://pages.opencodingsociety.com/topics/, and reads the lesson cards on it. Only
the devops and systems lessons are kept (setup, tools, operating systems and how the site is built),
the closest static match to AP CSP Unit 4, Computer Systems and Networks. The course page for CSP
builds its lesson list with JavaScript, so it has no lesson links in the raw HTML.

Scraping rules this file follows:
- the page is public, never behind a login, and its robots.txt is 404 (no disallow rules)
- a clear User-Agent, a 10 second timeout, raise_for_status(), and a polite delay before the request
- relative links become full URLs with urljoin, and only http and https URLs are kept

    ResourceItem
    ------------
    id          int, primary key
    title       the lesson title
    url         the full lesson URL, unique, so the same lesson is never saved twice
    source      the page the lesson was found on
    created_at  UTC, set by the server
"""
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from __init__ import db

SOURCE_URL = 'https://pages.opencodingsociety.com/topics/'
KEEP_CATEGORIES = {'devops', 'systems'}
USER_AGENT = 'OCSVR-ResourceBot/1.0 (AP CSP class project; reads public lesson links from our own site)'
TIMEOUT_SECONDS = 10
DELAY_SECONDS = 1.0
TITLE_MAX = 255
URL_MAX = 500


def utcnow():
    """The current UTC time without tzinfo, which is how every DateTime column here is stored."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(moment):
    return moment.isoformat(timespec='seconds') + 'Z' if moment else None


def fetch_page(url):
    """The HTML text of one public page. Waits first, so repeated syncs stay polite.
    Raises requests.RequestException when the page cannot be fetched."""
    time.sleep(DELAY_SECONDS)
    response = requests.get(url, headers={'User-Agent': USER_AGENT}, timeout=TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.text


def parse_resources(html, source_url=SOURCE_URL):
    """Lesson cards in html as a list of {'title', 'url', 'source'}, one per distinct url.

    Each lesson is an <article class="topics-browser__card"> with a link in its <h2> and its
    categories in <p class="topics-browser__metadata">, written like "flask · python"."""
    soup = BeautifulSoup(html, 'html.parser')
    found = []
    seen = set()
    for card in soup.select('article.topics-browser__card'):
        link = card.select_one('h2 a[href]')
        if link is None:
            continue
        meta = card.select_one('.topics-browser__metadata')
        categories = {part.strip().lower() for part in meta.get_text(' ', strip=True).split('·')} if meta else set()
        if not categories & KEEP_CATEGORIES:
            continue
        full_url = urljoin(source_url, link['href'].strip())
        full_url = full_url.split('?', 1)[0].split('#', 1)[0]
        title = link.get_text(' ', strip=True)
        if urlparse(full_url).scheme not in ('http', 'https') or not title:
            continue
        if len(full_url) > URL_MAX or full_url in seen:
            continue
        seen.add(full_url)
        found.append({'title': title[:TITLE_MAX], 'url': full_url, 'source': source_url})
    return found


def scrape_resources(url=SOURCE_URL):
    """Fetch the page at url and return its lessons (see parse_resources)."""
    return parse_resources(fetch_page(url), url)


class ResourceItem(db.Model):
    __tablename__ = 'resource_items'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(TITLE_MAX), nullable=False)
    url = db.Column(db.String(URL_MAX), nullable=False, unique=True)
    source = db.Column(db.String(URL_MAX), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    def __init__(self, title, url, source):
        self.title = title
        self.url = url
        self.source = source
        # Whole seconds, which is what an export carries.
        self.created_at = utcnow().replace(microsecond=0)

    def read(self):
        return {'id': self.id, 'title': self.title, 'url': self.url, 'source': self.source,
                'created_at': _iso(self.created_at)}


def save_unique_items(items):
    """Save the items whose url is not in the table yet. Returns how many were new."""
    existing = {row[0] for row in db.session.query(ResourceItem.url).all()}
    new_saved_count = 0
    try:
        for item in items:
            if item['url'] in existing:
                continue
            db.session.add(ResourceItem(item['title'], item['url'], item['source']))
            existing.add(item['url'])
            new_saved_count += 1
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return new_saved_count


def export_items(items=None):
    """Items as the migration moves them: read()."""
    if items is None:
        items = ResourceItem.query.order_by(ResourceItem.id).all()
    return [item.read() for item in items]


def _parse(moment):
    try:
        return datetime.fromisoformat(str(moment).replace('Z', '+00:00')).replace(tzinfo=None) if moment else None
    except ValueError:
        return None


def import_items(rows):
    """Load exported items. An item whose url is already here is skipped, so importing the same
    data twice adds nothing."""
    stats = {'imported': 0, 'skipped': 0, 'failed': 0, 'errors': []}
    for row in rows or []:
        try:
            url = row.get('url')
            title = row.get('title')
            source = row.get('source')
            if urlparse(str(url)).scheme not in ('http', 'https') or not title or not source:
                stats['failed'] += 1
                stats['errors'].append(f"ResourceItem {url!r}: needs a title, an http(s) url and a source")
                continue
            if ResourceItem.query.filter_by(url=url).first():
                stats['skipped'] += 1
                continue
            item = ResourceItem(title, url, source)
            item.created_at = _parse(row.get('created_at')) or item.created_at
            db.session.add(item)
            db.session.commit()
            stats['imported'] += 1
        except Exception as e:
            db.session.rollback()
            stats['failed'] += 1
            stats['errors'].append(f"ResourceItem: {e}")
    return stats
