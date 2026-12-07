# This code was generated using Claude (Anthropic), except check_build(parts), which the student
# wrote himself.
"""
PC Build Checker for OCS VR: a student's AP CSP Create task.

A build is six parts picked from the parts list (model/dataconfigs/pc_parts.json). The student's
own procedure, check_build(parts) below, scores it; this file saves the result.

    PcBuild
    -------
    id          int, primary key
    user_id     -> users.id: the owner, always the signed-in account
    name        the build's name, at most 60 characters
    parts       JSON text: the list of part ids
    score       0 to 100, from check_build
    compatible  True when check_build found no problems
    problems    JSON text: the list of problem messages from check_build
    created_at  UTC, set by the server
"""
import json
import math
import os
from datetime import datetime, timezone

from __init__ import db
from model.user import User

PARTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'dataconfigs', 'pc_parts.json')
PART_TYPES = ['cpu', 'motherboard', 'ram', 'gpu', 'storage', 'psu']
NAME_MAX = 60

_parts_cache = None


def utcnow():
    """The current UTC time without tzinfo, which is how every DateTime column here is stored."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(moment):
    return moment.isoformat(timespec='seconds') + 'Z' if moment else None


def get_parts():
    """Every part, as a list of dicts (each has an "id"), read once from pc_parts.json."""
    global _parts_cache
    if _parts_cache is None:
        with open(PARTS_FILE, encoding='utf-8') as fh:
            _parts_cache = json.load(fh)['parts']
    return [dict(part) for part in _parts_cache]


def parts_from_ids(ids):
    """The part dicts for a list of ids, in the same order. Raises ValueError on an unknown id."""
    by_id = {part['id']: part for part in get_parts()}
    found = []
    for part_id in ids:
        if not isinstance(part_id, str) or part_id not in by_id:
            raise ValueError(f'Unknown part id: {part_id!r}')
        found.append(dict(by_id[part_id]))
    return found


def check_build(parts):
    problems = []
    by_type = {}
    watts_needed = 0

    # Store each part by its type
    for part in parts:
        by_type[part["type"]] = part

    # Check for missing parts
    required_types = ["cpu", "motherboard", "ram", "gpu", "storage", "psu"]

    for part_type in required_types:
        if part_type not in by_type:
            problems.append("Missing a " + part_type + ".")

    # Get each component
    cpu = by_type.get("cpu")
    motherboard = by_type.get("motherboard")
    ram = by_type.get("ram")
    gpu = by_type.get("gpu")
    storage = by_type.get("storage")
    psu = by_type.get("psu")

    # Check CPU and motherboard socket compatibility
    if cpu and motherboard:
        if cpu["socket"] != motherboard["socket"]:
            problems.append(
                "CPU socket " + cpu["socket"] +
                " does not match motherboard socket " +
                motherboard["socket"] + "."
            )

    # Check RAM compatibility
    if ram and motherboard:
        if ram["ram"] != motherboard["ram"]:
            problems.append("RAM type does not match motherboard.")

    # Check M.2 storage compatibility
    if storage and motherboard:
        if storage["bus"] == "m2" and motherboard["m2"] == False:
            problems.append("Motherboard does not support M.2 storage.")

    # Check GPU power cable
    if gpu and psu:
        if gpu["plug"] not in psu["plugs"]:
            problems.append("Power supply does not have the required GPU cable.")

    # Calculate required power
    if cpu and gpu and psu:
        watts_needed = math.ceil(
            ((cpu["watts"] + gpu["watts"] + 100) * 1.25) / 50
        ) * 50

        if psu["watts"] < watts_needed:
            problems.append(
                "The power supply is too small. You need about "
                + str(watts_needed) + " W."
            )

    # Calculate compatibility score
    score = max(0, 100 - 20 * len(problems))
    compatible = len(problems) == 0

    return {
        "score": score,
        "compatible": compatible,
        "problems": problems,
        "watts_needed": watts_needed
    }


class PcBuild(db.Model):
    __tablename__ = 'pc_builds'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    name = db.Column(db.String(NAME_MAX), nullable=False)
    parts = db.Column(db.Text, nullable=False, default='[]')
    score = db.Column(db.Integer, nullable=False, default=0)
    compatible = db.Column(db.Boolean, nullable=False, default=False)
    problems = db.Column(db.Text, nullable=False, default='[]')
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    user = db.relationship('User', backref=db.backref('pc_builds', cascade='all, delete-orphan'))

    def __init__(self, user_id, name, parts, score, compatible, problems):
        self.user_id = user_id
        self.name = name
        self.parts = json.dumps(list(parts))
        self.score = int(score)
        self.compatible = bool(compatible)
        self.problems = json.dumps([str(p) for p in problems])
        # Whole seconds, which is what an export carries, so an import can tell a build is already here.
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
            'name': self.name,
            'parts': json.loads(self.parts or '[]'),
            'score': self.score,
            'compatible': bool(self.compatible),
            'problems': json.loads(self.problems or '[]'),
            'created_at': _iso(self.created_at),
        }


# ── Migration (api/data_export_import_api.py and the scripts/db_* scripts) ────────────────────

def export_builds(builds=None):
    """Builds as the migration moves them: read(), whose uid identifies the owner on any database."""
    if builds is None:
        builds = PcBuild.query.order_by(PcBuild.id).all()
    return [build.read() for build in builds]


def _parse(moment):
    try:
        return datetime.fromisoformat(str(moment).replace('Z', '+00:00')).replace(tzinfo=None) if moment else None
    except ValueError:
        return None


def import_builds(rows):
    """Load exported builds. A build already here (same owner, name, parts and created_at) is
    skipped, so importing the same data twice adds nothing."""
    stats = {'imported': 0, 'skipped': 0, 'failed': 0, 'errors': []}
    for row in rows or []:
        try:
            uid = row.get('uid')
            owner = User.query.filter_by(_uid=uid).first() if uid else None
            created_at = _parse(row.get('created_at'))
            parts = row.get('parts')
            if owner is None or not row.get('name') or created_at is None or not isinstance(parts, list):
                # user_id is NOT NULL, so a build without its owner cannot be stored.
                stats['failed'] += 1
                stats['errors'].append(f"PcBuild {row.get('name')!r}: no name, parts, time or user for uid {uid!r}")
                continue
            if PcBuild.query.filter_by(user_id=owner.id, name=row['name'], parts=json.dumps(parts),
                                       created_at=created_at).first():
                stats['skipped'] += 1
                continue
            build = PcBuild(owner.id, row['name'], parts, row.get('score') or 0, row.get('compatible'),
                            row.get('problems') or [])
            build.created_at = created_at
            db.session.add(build)
            db.session.commit()
            stats['imported'] += 1
        except Exception as e:
            db.session.rollback()
            stats['failed'] += 1
            stats['errors'].append(f"PcBuild: {e}")
    return stats
