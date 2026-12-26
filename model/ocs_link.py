"""
Which OCS VR account belongs to which person on OCS.

Everybody signs in with their OCS account (api/ocs_identity.py asks the OCS server who somebody is). This says which
account here is theirs:

    ocs_links        one OCS person and their account here
    ocs_joined_uids  user IDs of accounts that were joined into another one. Nobody else ever gets them

A person is known by their OCS id AND their OCS user ID together. Either one alone isn't enough: a user ID can be
registered again by somebody else, and ids can move when OCS restores its database. So a person whose id or user ID
changed counts as somebody new, until staff links them to their old account (scripts/ocs_accounts.py).

On a first visit a new account is made. An account that was already here with the same user ID is left alone: having the
same user ID doesn't show that it is the same person. The new account gets that user ID with -ocs after it.
"""
import hashlib
import secrets
import time
import unicodedata
from collections import namedtuple
from datetime import timedelta

from flask import current_app, has_app_context
from sqlalchemy import DDL, event
from sqlalchemy.exc import IntegrityError, OperationalError
from werkzeug.exceptions import BadRequest

from __init__ import db
from model import account_types, training
from model.user import User, meets_uid_rule

TEXT_MAX = 255        # users._uid and users._name
UID_MAX = 200         # leaves room for the ending a taken user ID gets
OCS_ID_MAX = 2 ** 31 - 1
TRIES = 6             # when somebody else's change came in between
BUSY_SECONDS = 4      # after this long it isn't tried again: a locked database keeps every try waiting, and a thread with it
SEEN_EVERY = timedelta(minutes=5)  # how exact seen_at is, so that a busy person isn't a write for every request

# Who the OCS server says somebody is. role is the one they have here: Teacher, User or Guest, and never Admin.
OcsPerson = namedtuple('OcsPerson', 'id uid name role')


class OcsPasswordError(BadRequest):
    """Somebody tries to give the account of an OCS person a password. A 400 with this text."""
    description = 'This person signs in with their OCS account, so their account here has no password to change.'


class ReservedUidError(BadRequest):
    """A new account asks for a user ID that was joined into somebody's account. A 400 with this text."""
    description = 'This user ID belonged to an account that was joined into another one. Choose another user ID.'


def uid_key(uid):
    """A user ID the way people are compared: without spaces around it, and without capitals."""
    return unicodedata.normalize('NFC', uid).strip().lower()


def person_key(ocs_id, ocs_uid):
    """What makes a link unique. A hash, because a database can take two texts for the same that aren't (é and e)."""
    return hashlib.sha256(f'{ocs_id}:{uid_key(ocs_uid)}'.encode()).hexdigest()


def random_password():
    """A password that follows the rule and that nobody knows."""
    return 'Aa1!' + secrets.token_urlsafe(32)


def first_token_version():
    """Where the logins of a made account start. A login names only a user ID, or a number, and this version of it. So one
    from an earlier account that had the same must not fit by chance."""
    return 1000 + secrets.randbelow(2 ** 30)


class OcsLink(db.Model):
    __tablename__ = 'ocs_links'

    id = db.Column(db.Integer, primary_key=True)
    person_key = db.Column(db.String(64), unique=True, nullable=False)
    ocs_id = db.Column(db.Integer, nullable=False)
    ocs_uid = db.Column(db.String(TEXT_MAX), nullable=False)
    uid_key = db.Column(db.String(TEXT_MAX), nullable=False, index=True)
    name = db.Column(db.String(TEXT_MAX), nullable=False)
    role = db.Column(db.String(20), nullable=False)  # the one they had here on their last visit, from OCS
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), unique=True, nullable=False)
    made = db.Column(db.Boolean, nullable=False, default=True)  # the account was made for this link
    uid_taken = db.Column(db.Boolean, nullable=False, default=False)  # somebody else here has their OCS user ID
    linked_at = db.Column(db.DateTime, nullable=False, default=training.utcnow)
    seen_at = db.Column(db.DateTime, nullable=False, default=training.utcnow)

    user = db.relationship('User', backref=db.backref('ocs_link', uselist=False, cascade='all, delete-orphan'))

    def __init__(self, person, user, made=True, uid_taken=False):
        self.know(person)
        self.user = user
        self.made = made
        self.uid_taken = uid_taken
        self.linked_at = self.seen_at = training.utcnow()

    def know(self, person):
        """Take over what OCS says about this person now."""
        self.person_key = person_key(person.id, person.uid)
        self.ocs_id = person.id
        self.ocs_uid = person.uid
        self.uid_key = uid_key(person.uid)[:TEXT_MAX]  # some letters are two without capitals
        self.name = person.name
        self.role = person.role

    @staticmethod
    def of(person):
        """This person's link, or None. Both the id and the user ID have to be theirs."""
        return OcsLink.query.filter_by(person_key=person_key(person.id, person.uid)).first()

    @staticmethod
    def all_with(ocs_uid):
        """The links of everybody who has used this OCS user ID. Mostly one, or none."""
        key = uid_key(ocs_uid)
        # Compared again here: some databases find text that only looks alike.
        return [link for link in OcsLink.query.filter_by(uid_key=key) if link.uid_key == key]

    @staticmethod
    def last_seen(ocs_uid, role=None):
        """The link of whoever used this OCS user ID last, or None. When several people have, somebody with this role goes
        first, and a guest goes last: anybody can be one, with any user ID."""
        guests = account_types.guest_roles()
        return max(OcsLink.all_with(ocs_uid), key=lambda link: (link.role == role, link.role not in guests, link.seen_at, link.id), default=None)


class OcsJoinedUid(db.Model):
    __tablename__ = 'ocs_joined_uids'

    id = db.Column(db.Integer, primary_key=True)
    uid = db.Column(db.String(TEXT_MAX), nullable=False)
    key_hash = db.Column(db.String(64), unique=True, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)  # the account it went into
    joined_at = db.Column(db.DateTime, nullable=False, default=training.utcnow)

    # Deleting the account empties user_id. The user ID stays kept for nobody.
    user = db.relationship('User', backref='ocs_joined_uids')

    def __init__(self, uid, user, joined_at=None):
        self.uid = uid
        self.key_hash = OcsJoinedUid.hash_of(uid)
        self.user = user
        self.joined_at = joined_at or training.utcnow()

    @staticmethod
    def hash_of(uid):
        return hashlib.sha256(uid_key(uid).encode()).hexdigest()


def when_an_account_goes(table, name, change):
    """Makes SQLite itself do this change to the table when an account is deleted. The models do it too, but the version before
    this one doesn't know the table, and SQLite gives the number of a deleted account to the next one. So without this, going back
    to that version for a while could leave somebody's link with a stranger's account. MySQL refuses such a delete."""
    trigger = f'CREATE TRIGGER IF NOT EXISTS {name} AFTER DELETE ON users BEGIN {change}; END'
    event.listen(table, 'after_create', DDL(trigger).execute_if(dialect='sqlite'))
    event.listen(table, 'before_drop', DDL(f'DROP TRIGGER IF EXISTS {name}').execute_if(dialect='sqlite'))


when_an_account_goes(OcsLink.__table__, 'ocs_links_gone', 'DELETE FROM ocs_links WHERE user_id = OLD.id')
when_an_account_goes(OcsJoinedUid.__table__, 'ocs_joined_uids_gone', 'UPDATE ocs_joined_uids SET user_id = NULL WHERE user_id = OLD.id')


def is_kept(uid):
    """True when this user ID was joined into an account, so no new account may have it."""
    with db.session.no_autoflush:
        return db.session.query(OcsJoinedUid.id).filter_by(key_hash=OcsJoinedUid.hash_of(uid)).first() is not None


def joined_uids(user):
    """The user IDs whose accounts were joined into this one, oldest first."""
    return [row.uid for row in OcsJoinedUid.query.filter_by(user_id=user.id).order_by(OcsJoinedUid.id)]


@event.listens_for(User._password, 'set')
def _refuse_password(user, _password, _old, _initiator):
    """The account of somebody from OCS is only theirs through OCS, whichever route wants to give it a password. A teacher whose
    old account was joined keeps theirs, for the pages that only this server has."""
    if has_app_context():
        with db.session.no_autoflush:
            if user.ocs_link is not None and (user.ocs_link.made or user._role not in account_types.staff_roles()):
                raise OcsPasswordError()


@event.listens_for(User._uid, 'set')
def _refuse_kept_uid(_user, uid, _old, _initiator):
    """Said as soon as the user ID is given, so a sign-up answers 400 and one bad row doesn't stop an import."""
    if isinstance(uid, str) and has_app_context() and is_kept(uid):
        raise ReservedUidError()


@event.listens_for(db.session, 'before_flush')
def _refuse_kept_uids(session, _context, _instances):
    """Asked again when it is saved: somebody's accounts may have been joined in between."""
    named = [row for row in session.new if isinstance(row, User)]
    named += [row for row in session.dirty if isinstance(row, User) and db.inspect(row).attrs['_uid'].history.has_changes()]
    for user in named:
        if user._uid and is_kept(user._uid):
            raise ReservedUidError()


# ── The account of somebody who signs in ──────────────────────────────────────────────────────

def usable_uid(ocs_uid):
    """The user ID this person would like here: their OCS one, with a - for each character that can't be in one."""
    uid = ''.join(letter if meets_uid_rule(letter + '_') else '-' for letter in ocs_uid.strip())[:UID_MAX].strip()
    return uid if meets_uid_rule(uid) else 'ocs-user'


def _free_uid(ocs_uid):
    """(a user ID nobody has here, whether somebody has the one this person would like)."""
    wanted = usable_uid(ocs_uid)
    # Read all of them: databases don't agree on which letters are the same without capitals.
    taken = {uid_key(uid) for (uid,) in db.session.query(User._uid)}
    taken_hashes = {key_hash for (key_hash,) in db.session.query(OcsJoinedUid.key_hash)}

    def is_free(uid):
        if uid_key(uid) in taken or OcsJoinedUid.hash_of(uid) in taken_hashes:
            return False
        # MySQL can also take josé and jose for the same, and would then refuse the new account every time.
        return db.session.query(User.id).filter(User._uid == uid).first() is None
    if is_free(wanted):
        return wanted, False
    number = 1
    while not is_free(f'{wanted}-ocs{number if number > 1 else ""}'):
        number += 1
    return f'{wanted}-ocs{number if number > 1 else ""}', True


def _make_account(person):
    uid, uid_taken = _free_uid(person.uid)
    # The role saved here is never a teacher's. A teacher is one because OCS says so on every request (User.role).
    user = User(name=person.name, uid=uid, password=random_password(), role=account_types.ocs_role('other'))
    user.active = True
    user.last_verified = training.utcnow()
    user.token_version = first_token_version()
    link = OcsLink(person, user, uid_taken=uid_taken)
    db.session.add_all([user, link])
    db.session.flush()
    for other in OcsLink.query.filter(OcsLink.ocs_id == person.id, OcsLink.id != link.id):
        if other.user is not None and not other.user.active:
            current_app.logger.warning('AUDIT ocs id %d is here again as ocs_uid=%r, and its account uid=%r is switched off', person.id, person.uid, other.user.uid)
    return link


def link_for(person, on_visit=None):
    """This person's link, with an account made for them when they are here for the first time.

    on_visit(link) is called on the first visit, and later whenever the link is written: when their role or name changed on
    OCS, and every few minutes. What it changes is saved with the link. Two first visits at the same moment make one
    account: the database refuses the second, which then finds the first.
    """
    began = time.monotonic()
    for attempt in range(1, TRIES + 1):
        try:
            link = OcsLink.of(person)
            if link is not None and link.user is None:  # the account is gone, and the link was left behind
                db.session.delete(link)
                db.session.flush()
                link = None
            if link is None:
                link = _make_account(person)
                if on_visit is not None:
                    on_visit(link)
                db.session.commit()
                current_app.logger.info('AUDIT account uid=%r made for ocs_uid=%r (ocs id %d)', link.user.uid, person.uid, person.id)
            elif ((link.role, link.name, link.ocs_uid) != (person.role, person.name, person.uid)
                  or training.utcnow() - link.seen_at > SEEN_EVERY):
                link.know(person)
                link.seen_at = training.utcnow()
                if on_visit is not None:
                    on_visit(link)
                db.session.commit()
            return link
        except (IntegrityError, OperationalError, ReservedUidError) as error:
            db.session.rollback()
            link = OcsLink.of(person) if isinstance(error, OperationalError) else None
            if link is not None and link.user is not None and link.role == person.role:
                return link  # nothing but the time of this visit isn't saved, which can wait until the database has time
            if attempt == TRIES or time.monotonic() - began > BUSY_SECONDS:
                raise


def is_staff(user):
    """Whether this person is a teacher: by their account here, or by what OCS said on their last visit."""
    staff = account_types.staff_roles()
    return user.role in staff or (user.ocs_link is not None and user.ocs_link.role in staff)


def ocs_uids(user_ids):
    """{user id: OCS user ID} for those of these accounts that have a link."""
    return dict(db.session.query(OcsLink.user_id, OcsLink.ocs_uid).filter(OcsLink.user_id.in_(list(user_ids))))


# ── Migration (api/data_export_import_api.py and the scripts/db_* scripts) ────────────────────
# An account is exported by its user ID, which stays the same on any database.

def link_counts():
    """The rows of both tables, by the names /api/export/counts uses."""
    return {'ocs_links': OcsLink.query.count(), 'ocs_joined_uids': OcsJoinedUid.query.count()}


def export_links(links=None):
    if links is None:
        links = OcsLink.query.order_by(OcsLink.id).all()
    return [{
        'ocs_id': link.ocs_id, 'ocs_uid': link.ocs_uid, 'name': link.name, 'role': link.role, 'uid': link.user.uid,
        'made': link.made, 'uid_taken': link.uid_taken,
        'linked_at': training.iso(link.linked_at), 'seen_at': training.iso(link.seen_at),
    } for link in links]


def export_joined_uids(rows=None):
    if rows is None:
        rows = OcsJoinedUid.query.order_by(OcsJoinedUid.id).all()
    return [{'uid': row.uid, 'into': row.user.uid if row.user else None, 'joined_at': training.iso(row.joined_at)} for row in rows]


def _import(rows, kind, build):
    """Load exported rows. build(row) makes the row's object, or None when it is already here, or raises ValueError."""
    stats = {'imported': 0, 'skipped': 0, 'failed': 0, 'errors': []}
    if not isinstance(rows, list):
        return {**stats, 'failed': 1, 'errors': [f'{kind}: the data must be a list']}
    for row in rows:
        try:
            made = build(row)
            if made is None:
                stats['skipped'] += 1
                continue
            db.session.add(made)
            db.session.commit()
            stats['imported'] += 1
        except Exception as error:
            db.session.rollback()
            stats['failed'] += 1
            stats['errors'].append(f'{kind}: {error}')
    return stats


def account(uid):
    """The account with exactly this user ID, or None. A database can also find one that only looks alike."""
    user = User.query.filter_by(_uid=uid).first() if isinstance(uid, str) and uid else None
    return user if user is not None and user.uid == uid else None


def import_links(rows):
    def build(row):
        number, role = row.get('ocs_id'), row.get('role')
        if isinstance(number, bool) or not isinstance(number, int) or not 0 < number <= OCS_ID_MAX or not row.get('ocs_uid'):
            raise ValueError('no usable ocs_id and ocs_uid')
        if role not in account_types.ocs_roles():
            raise ValueError(f'{role!r} is not a role an OCS person has here')
        person = OcsPerson(number, row['ocs_uid'], row.get('name') or row['ocs_uid'], role)
        if OcsLink.of(person):
            return None
        user = account(row.get('uid'))
        if user is None:
            raise ValueError(f"no account {row.get('uid')!r} for ocs_uid {person.uid!r}")
        if user.ocs_link is not None:
            raise ValueError(f'the account {user.uid!r} already belongs to ocs_uid {user.ocs_link.ocs_uid!r}')
        with db.session.no_autoflush:
            link = OcsLink(person, user, made=row.get('made') is True, uid_taken=row.get('uid_taken') is True)
            if link.made:
                user.token_version = first_token_version()
            link.linked_at = training.read_time(row.get('linked_at')) or link.linked_at
            link.seen_at = training.read_time(row.get('seen_at')) or link.seen_at
        return link
    return _import(rows, 'OcsLink', build)


def import_joined_uids(rows):
    def build(row):
        uid = row.get('uid')
        if not isinstance(uid, str) or not uid:
            raise ValueError('no uid')
        return None if is_kept(uid) else OcsJoinedUid(uid, account(row.get('into')), training.read_time(row.get('joined_at')))
    return _import(rows, 'OcsJoinedUid', build)
