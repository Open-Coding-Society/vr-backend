"""
Who is in an OCS VR class (model/vr_assignment.py): learners, teachers besides its owner, and people still to come.

    vr_class_learners      who is in a class. is_new until a teacher confirms somebody who took an open place
    vr_class_teachers      who teaches it together with its owner
    vr_class_open_places   a place kept for a person on OCS who hasn't been here yet, by their OCS user ID

An open place makes no account, and says nothing about an account here that happens to have the same user ID. It becomes
the person's on their first visit, when OCS itself says who they are (claim_open_places).
"""
import hashlib
import unicodedata
from collections import Counter

from sqlalchemy.orm import joinedload

from __init__ import db
from model import account_types, training
from model.ocs_link import TEXT_MAX, OcsLink, is_staff, uid_key, when_an_account_goes
from model.user import User


def whole_second(moment):
    return moment.replace(microsecond=0) if moment else None


def now():
    return whole_second(training.utcnow())


def is_plain(text):
    """False when text has a character that can't be stored or shown, such as half of an emoji."""
    return all(unicodedata.category(letter) not in ('Cc', 'Cs') for letter in text)


def _is_visible(text):
    """Whether it has at least one letter, digit or sign: some characters are invisible."""
    return any(unicodedata.category(letter)[0] in 'LNPS' for letter in text)


def read_name(name, most=TEXT_MAX):
    """A name with its spaces tidied, or None when it isn't plain text of 1 to most characters."""
    name = ' '.join(name.split()) if isinstance(name, str) else ''
    return name if is_plain(name) and _is_visible(name) and len(name) <= most else None


def read_ocs_uid(uid):
    """An OCS user ID without the spaces around it, or None when nobody can have it."""
    uid = uid.strip() if isinstance(uid, str) else ''
    return uid if is_plain(uid) and _is_visible(uid) and max(len(uid), len(uid_key(uid))) <= TEXT_MAX else None


class VRClassLearner(db.Model):
    __tablename__ = 'vr_class_learners'

    class_id = db.Column(db.Integer, db.ForeignKey('vr_classes.id'), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), primary_key=True, index=True)
    added_at = db.Column(db.DateTime, nullable=False, default=now)
    # The database has the default too, so that the version before this still adds learners if we go back to it.
    is_new = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())

    user = db.relationship('User', backref=db.backref('vr_class_places', cascade='all, delete-orphan'))

    def read(self, ocs_uid):
        return {'uid': self.user.uid, 'ocs_uid': ocs_uid, 'name': self.user.name, 'active': bool(self.user.active), 'new': bool(self.is_new)}


class VRClassTeacher(db.Model):
    __tablename__ = 'vr_class_teachers'

    class_id = db.Column(db.Integer, db.ForeignKey('vr_classes.id'), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), primary_key=True, index=True)
    added_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    added_at = db.Column(db.DateTime, nullable=False, default=now)

    user = db.relationship('User', foreign_keys=[user_id], backref=db.backref('vr_classes_shared', cascade='all, delete-orphan'))
    # Deleting that account empties added_by, and the teacher stays.
    adder = db.relationship('User', foreign_keys=[added_by], backref='vr_teachers_added')


class VRClassOpenPlace(db.Model):
    __tablename__ = 'vr_class_open_places'
    __table_args__ = (db.UniqueConstraint('class_id', 'key_hash', name='uq_vr_class_open_place'),)

    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.Integer, db.ForeignKey('vr_classes.id'), nullable=False)
    ocs_uid = db.Column(db.String(TEXT_MAX), nullable=False)
    uid_key = db.Column(db.String(TEXT_MAX), nullable=False, index=True)
    # A hash, because a database can take two texts for the same that aren't (é and e).
    key_hash = db.Column(db.String(64), nullable=False)
    name = db.Column(db.String(TEXT_MAX), nullable=False)
    added_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    added_at = db.Column(db.DateTime, nullable=False, default=now)

    adder = db.relationship('User', backref='vr_open_places_added')

    def __init__(self, ocs_uid, name, added_by=None, added_at=None):
        self.ocs_uid = ocs_uid
        self.uid_key = uid_key(ocs_uid)
        self.key_hash = hashlib.sha256(self.uid_key.encode()).hexdigest()
        self.name = name
        self.added_by = added_by
        self.added_at = added_at or now()

    def read(self):
        return {'id': self.id, 'ocs_uid': self.ocs_uid, 'name': self.name, 'added_at': training.iso(self.added_at)}


when_an_account_goes(VRClassTeacher.__table__, 'vr_class_teachers_gone', 'DELETE FROM vr_class_teachers WHERE user_id = OLD.id; '
                     'UPDATE vr_class_teachers SET added_by = NULL WHERE added_by = OLD.id')
when_an_account_goes(VRClassOpenPlace.__table__, 'vr_class_open_places_gone', 'UPDATE vr_class_open_places SET added_by = NULL WHERE added_by = OLD.id')


def last_seen_users(ocs_uids):
    """{uid_key: (account, whether several people have used the user ID)} for those of these OCS user IDs that somebody
    here is linked to, as OcsLink.last_seen says."""
    # Read together first. For most people of a new class there is no link, and then nothing more is asked.
    links = (OcsLink.query.filter(OcsLink.uid_key.in_([uid_key(uid) for uid in ocs_uids]))
             .options(joinedload(OcsLink.user).options(joinedload(User.ocs_link)).lazyload('*')).all())
    used = Counter(link.uid_key for link in links)
    return {link.uid_key: (OcsLink.last_seen(link.ocs_uid).user, used[link.uid_key] > 1) for link in links}


def can_learn(user):
    """None when this account can be given assignments, else why not. Whether somebody from OCS is a guest, and until when, is
    for OCS to say."""
    link = user.ocs_link
    if is_staff(user):
        return 'This is a teacher or admin account.'
    if (link.role if link else user.role) in account_types.guest_roles():
        return "A guest account can't save scores."
    if not user.active or (link is None and user.expired()):
        return 'This account is not active.'
    return None


def claim_open_places(link):
    """Give the person of this link every place that was kept for their OCS user ID. For their first visit, and later ones
    (model/ocs_link.py link_for), whose commit saves it. A guest gets none, and the places stay open until they are a
    student. A teacher was only in the group a class was made from, so theirs go."""
    is_teacher = is_staff(link.user)
    if can_learn(link.user) is not None and not is_teacher:
        return
    held = {class_id for (class_id,) in db.session.query(VRClassLearner.class_id).filter_by(user_id=link.user.id)}
    for place in VRClassOpenPlace.query.filter_by(uid_key=link.uid_key).all():
        # Compared again here: some databases find text that only looks alike.
        if place.uid_key != link.uid_key:
            continue
        if place.class_id not in held and not is_teacher:
            db.session.add(VRClassLearner(class_id=place.class_id, user_id=link.user.id, user=link.user, added_at=now(), is_new=True))
            held.add(place.class_id)
        db.session.delete(place)
