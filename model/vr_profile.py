# This code was generated using Claude (Anthropic).
"""
VR game profiles for OCS VR (vr-game Phase 16).

One row per learner: the game's whole save (vr-game scripts/save/save_service.gd's profile), so a
learner's Story and Free Play progress, settings and Open World desk follow them to any headset or
laptop they sign in on. Scores still go to the training API (model/training.py), one session per
run; this is only the game's own save.

    VRProfile
    ---------
    id              int, primary key
    user_id         -> users.id, unique: one profile per learner, always the signed-in account
    schema_version  the game's save shape (SaveService.SCHEMA_VERSION)
    data            the profile as JSON text: a JSON object of at most DATA_MAX_BYTES
    updated_at      UTC, set by the server on every save
"""
import json
from datetime import datetime, timezone

from __init__ import db
from model.user import User

# Limits the API checks before a profile is saved.
DATA_MAX_BYTES = 256 * 1024
SCHEMA_MAX = 1000


def utcnow():
    """The current UTC time without tzinfo, which is how every DateTime column here is stored."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(moment):
    return moment.isoformat(timespec='seconds') + 'Z' if moment else None


def _parse(moment):
    try:
        return datetime.fromisoformat(str(moment).replace('Z', '+00:00')).replace(tzinfo=None) if moment else None
    except ValueError:
        return None


class VRProfile(db.Model):
    __tablename__ = 'vr_profiles'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, unique=True, index=True)
    schema_version = db.Column(db.Integer, nullable=False, default=1)
    data = db.Column(db.Text, nullable=False, default='{}')
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    user = db.relationship('User', backref=db.backref('vr_profile', uselist=False, cascade='all, delete-orphan'))

    def __init__(self, user_id, schema_version, data):
        self.user_id = user_id
        self.schema_version = schema_version
        self.data = json.dumps(data, separators=(',', ':'))
        self.updated_at = utcnow()

    @staticmethod
    def of(user_id):
        """The learner's profile, or None when they have never saved one."""
        return VRProfile.query.filter_by(user_id=user_id).first()

    @staticmethod
    def save(user_id, schema_version, data):
        """Creates or replaces the learner's profile and returns it."""
        profile = VRProfile.of(user_id)
        if profile is None:
            profile = VRProfile(user_id, schema_version, data)
            db.session.add(profile)
        else:
            profile.schema_version = schema_version
            profile.data = json.dumps(data, separators=(',', ':'))
            profile.updated_at = utcnow()
        db.session.commit()
        return profile

    def read(self):
        return {
            'learner_id': self.user.uid if self.user else None,
            'schema_version': self.schema_version,
            'data': json.loads(self.data),
            'updated_at': _iso(self.updated_at),
        }


def check_body(body):
    """(schema_version, data, error) for a PUT body {schema_version, data}. error is None when good."""
    version = body.get('schema_version')
    if isinstance(version, bool) or not isinstance(version, int) or not 1 <= version <= SCHEMA_MAX:
        return None, None, f'schema_version must be a whole number from 1 to {SCHEMA_MAX}'
    data = body.get('data')
    if not isinstance(data, dict):
        return None, None, 'data must be a JSON object: the game\'s save'
    size = len(json.dumps(data, separators=(',', ':')).encode('utf-8'))
    if size > DATA_MAX_BYTES:
        return None, None, f'data is {size} bytes; a profile can be at most {DATA_MAX_BYTES}'
    return version, data, None


def export_profiles(profiles=None):
    """Profiles as the migration moves them: read(), whose learner_id identifies the learner on
    any database, whatever numeric ids it has there."""
    if profiles is None:
        profiles = VRProfile.query.order_by(VRProfile.id).all()
    return [profile.read() for profile in profiles]


def import_profiles(rows):
    """Load exported profiles. A learner who already has a profile here is skipped, so importing
    the same data twice adds nothing and never overwrites newer progress."""
    stats = {'imported': 0, 'skipped': 0, 'failed': 0, 'errors': []}
    for row in rows or []:
        try:
            uid = row.get('learner_id')
            learner = User.query.filter_by(_uid=uid).first() if uid else None
            version, data, error = check_body(row)
            if learner is None or error:
                stats['failed'] += 1
                stats['errors'].append(f"VRProfile {uid!r}: {error or 'no user with that uid'}")
                continue
            if VRProfile.of(learner.id):
                stats['skipped'] += 1
                continue
            profile = VRProfile(learner.id, version, data)
            profile.updated_at = _parse(row.get('updated_at')) or profile.updated_at
            db.session.add(profile)
            db.session.commit()
            stats['imported'] += 1
        except Exception as e:
            db.session.rollback()
            stats['failed'] += 1
            stats['errors'].append(f"VRProfile: {e}")
    return stats
