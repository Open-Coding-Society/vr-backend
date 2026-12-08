# This code was generated using Claude (Anthropic), except find_route(links, start, goal), which
# the student writes.
"""
Route Finder for OCS VR: a student's AP CSP Create task (vr-backend #4).

A student picks one of the example networks (model/dataconfigs/route_networks.json), a start and a
goal device, and which cables are broken. The student's own procedure, find_route(links, start, goal)
below, finds the route; this file builds its `links` list and saves each search.

    RouteSearch
    -----------
    id          int, primary key
    user_id     -> users.id: the owner, always the signed-in account
    network     the network's id, e.g. "ring"
    start       the start device's id
    goal        the goal device's id
    broken      JSON text: the list of broken link ids
    route       JSON text: the list of device ids find_route returned ([] for no route)
    found       True when find_route found a route
    created_at  UTC, set by the server
"""
import json
import os
from datetime import datetime, timezone

from __init__ import db
from model.user import User

NETWORKS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'dataconfigs', 'route_networks.json')

_networks_cache = None


def utcnow():
    """The current UTC time without tzinfo, which is how every DateTime column here is stored."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(moment):
    return moment.isoformat(timespec='seconds') + 'Z' if moment else None


def get_networks():
    """Every example network, as a list of dicts (id, name, about, devices, links), read once from
    route_networks.json. Each call returns a fresh copy, so a caller can't change the cache."""
    global _networks_cache
    if _networks_cache is None:
        with open(NETWORKS_FILE, encoding='utf-8') as fh:
            _networks_cache = json.load(fh)['networks']
    return json.loads(json.dumps(_networks_cache))


def get_network(network_id):
    """One network by id, or None."""
    for network in get_networks():
        if network['id'] == network_id:
            return network
    return None


def links_for(network, broken_ids):
    """The `links` list find_route takes: one dict per cable, {"id", "a", "b", "up"}, where "up" is
    False for the cables whose ids are in broken_ids."""
    broken = set(broken_ids or [])
    return [{'id': link['id'], 'a': link['a'], 'b': link['b'], 'up': link['id'] not in broken}
            for link in network['links']]


# The student's procedure (AP CSP Create task), written by the student without AI.
# links: one dict per cable, {"id", "a", "b", "up"}; start and goal: device ids.
# Returns the shortest list of device ids from start to goal over cables that are up, or [].
def find_route(links, start, goal):
    if start == goal:
        return [start]

    queue = [[start]]
    visited = [start]

    while queue:
        path = queue.pop(0)
        current = path[-1]

        for link in links:
            if not link["up"]:
                continue

            if link["a"] == current:
                neighbor = link["b"]
            elif link["b"] == current:
                neighbor = link["a"]
            else:
                continue

            if neighbor in visited:
                continue

            new_path = path + [neighbor]

            if neighbor == goal:
                return new_path

            visited.append(neighbor)
            queue.append(new_path)

    return []


class RouteSearch(db.Model):
    __tablename__ = 'route_searches'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    network = db.Column(db.String(40), nullable=False)
    start = db.Column(db.String(40), nullable=False)
    goal = db.Column(db.String(40), nullable=False)
    broken = db.Column(db.Text, nullable=False, default='[]')
    route = db.Column(db.Text, nullable=False, default='[]')
    found = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    user = db.relationship('User', backref=db.backref('route_searches', cascade='all, delete-orphan'))

    def __init__(self, user_id, network, start, goal, broken, route):
        self.user_id = user_id
        self.network = network
        self.start = start
        self.goal = goal
        self.broken = json.dumps(sorted(str(b) for b in broken))
        self.route = json.dumps([str(d) for d in route])
        self.found = len(route) > 0
        # Whole seconds, which is what an export carries, so an import can tell a search is already here.
        self.created_at = utcnow().replace(microsecond=0)

    def create(self):
        try:
            db.session.add(self)
            db.session.commit()
            return self
        except Exception:
            db.session.rollback()
            raise

    def delete(self):
        try:
            db.session.delete(self)
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise

    def read(self):
        return {
            'id': self.id,
            'uid': self.user.uid if self.user else None,
            'network': self.network,
            'start': self.start,
            'goal': self.goal,
            'broken': json.loads(self.broken or '[]'),
            'route': json.loads(self.route or '[]'),
            'found': bool(self.found),
            'created_at': _iso(self.created_at),
        }


# ── Migration (api/data_export_import_api.py and the scripts/db_* scripts) ────────────────────

def export_searches(searches=None):
    """Searches as the migration moves them: read(), whose uid identifies the owner on any database."""
    if searches is None:
        searches = RouteSearch.query.order_by(RouteSearch.id).all()
    return [search.read() for search in searches]


def _parse(moment):
    try:
        return datetime.fromisoformat(str(moment).replace('Z', '+00:00')).replace(tzinfo=None) if moment else None
    except ValueError:
        return None


def import_searches(rows):
    """Load exported searches. A search already here (same owner, network, start, goal, broken links
    and created_at) is skipped, so importing the same data twice adds nothing."""
    stats = {'imported': 0, 'skipped': 0, 'failed': 0, 'errors': []}
    for row in rows or []:
        try:
            uid = row.get('uid')
            owner = User.query.filter_by(_uid=uid).first() if uid else None
            created_at = _parse(row.get('created_at'))
            broken, route = row.get('broken'), row.get('route')
            if (owner is None or not row.get('network') or not row.get('start') or not row.get('goal')
                    or created_at is None or not isinstance(broken, list) or not isinstance(route, list)):
                # user_id is NOT NULL, so a search without its owner cannot be stored.
                stats['failed'] += 1
                stats['errors'].append(f"RouteSearch {row.get('network')!r}: no network, start, goal, "
                                       f"broken, route, time or user for uid {uid!r}")
                continue
            search = RouteSearch(owner.id, row['network'], row['start'], row['goal'], broken, route)
            if RouteSearch.query.filter_by(user_id=owner.id, network=search.network, start=search.start,
                                           goal=search.goal, broken=search.broken,
                                           created_at=created_at).first():
                stats['skipped'] += 1
                continue
            search.created_at = created_at
            db.session.add(search)
            db.session.commit()
            stats['imported'] += 1
        except Exception as e:
            db.session.rollback()
            stats['failed'] += 1
            stats['errors'].append(f"RouteSearch: {e}")
    return stats
