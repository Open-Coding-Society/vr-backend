"""
Classes and assignments for OCS VR.

A Teacher makes a class, adds learners and assigns missions of the VR game to all of them or to some.
Nothing here stores a result: whether a learner is done is worked out from their training sessions
(model/training.py), so the game reports a score the same way whether the mission was assigned or not.

    vr_classes              a Teacher's class. owner_id is empty once that account is deleted. It can keep the OCS group
                            it came from
    vr_assignments          one mission given to a class. whole_class says if everyone in it has it
    vr_assignment_learners  who has it when whole_class is false

Who is in a class, who else teaches it and who is still to come is in model/vr_class_people.py.

Deleting a class or an assignment sets archived_at, so it is no longer shown and no row is lost.
Every DateTime is UTC without tzinfo and in whole seconds, which is how exact the game's times are.
"""
import uuid
from collections import defaultdict

from sqlalchemy import func, or_
from sqlalchemy.orm import selectinload

from __init__ import db
from model import training, vr_missions
from model.ocs_link import ocs_uids, uid_key
from model.training import TrainingSession
from model.user import User
from model.vr_class_people import claim_open_places  # noqa: F401  for api/ocs_identity.py
from model.vr_class_people import VRClassLearner, VRClassOpenPlace, VRClassTeacher, now, read_name, read_ocs_uid, whole_second

# Limits the API checks before a row is saved.
NAME_MIN = 2
NAME_MAX = 80
NOTE_MAX = 280
CLASSES_MAX = 50        # active classes one account can own
LEARNERS_MAX = 300      # learners in one class, open places included
TEACHERS_MAX = 20       # teachers in one class besides its owner
ASSIGNMENTS_MAX = 100   # active assignments in one class
ID_MAX = 2 ** 31 - 1    # the largest id a MySQL INTEGER column holds
GROUP_ID_MAX = 2 ** 63 - 1

# How far a learner is with an assignment.
TODO = 'todo'
STARTED = 'started'
BELOW = 'below'
DONE = 'done'
LATE = 'late'
FINISHED = (DONE, LATE)


def parse_time(text):
    """A time with Z or an offset as UTC without tzinfo, in whole seconds, or None when text is anything else."""
    return whole_second(training.read_time(text.strip())) if isinstance(text, str) else None


def _with_account(places, user):
    """Reads the places' accounts in one query. An account's sections and personas aren't needed here,
    and would be read for every one of them."""
    return selectinload(places).selectinload(user).lazyload('*')


class VRAssignmentLearner(db.Model):
    __tablename__ = 'vr_assignment_learners'

    assignment_id = db.Column(db.Integer, db.ForeignKey('vr_assignments.id'), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), primary_key=True, index=True)

    user = db.relationship('User', backref=db.backref('vr_assignment_places', cascade='all, delete-orphan'))


class VRClass(db.Model):
    __tablename__ = 'vr_classes'

    id = db.Column(db.Integer, primary_key=True)
    uuid = db.Column(db.String(36), unique=True, nullable=False)
    name = db.Column(db.String(NAME_MAX), nullable=False)
    owner_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=now)
    archived_at = db.Column(db.DateTime, nullable=True)
    # The OCS group it came from. Only kept and shown: OCS isn't asked about it.
    ocs_group_id = db.Column(db.BigInteger, nullable=True)
    ocs_group_name = db.Column(db.String(NAME_MAX), nullable=True)

    # Deleting the owner's account empties owner_id; the class stays for an Admin.
    owner = db.relationship('User', backref='vr_classes')
    places = db.relationship('VRClassLearner', backref='vr_class', cascade='all, delete-orphan')
    teachers = db.relationship('VRClassTeacher', backref='vr_class', cascade='all, delete-orphan')
    open_places = db.relationship('VRClassOpenPlace', backref='vr_class', cascade='all, delete-orphan')
    assignments = db.relationship('VRAssignment', backref='vr_class', order_by='VRAssignment.id')

    def __init__(self, name, owner_id):
        self.uuid = str(uuid.uuid4())
        self.name = name
        self.owner_id = owner_id
        self.created_at = now()

    @staticmethod
    def active(owner_id=None):
        """The classes that aren't archived, oldest first: one owner's, or everyone's."""
        query = VRClass.query.filter(VRClass.archived_at.is_(None))
        if owner_id is not None:
            query = query.filter(VRClass.owner_id == owner_id)
        return query.order_by(VRClass.id).all()

    @staticmethod
    def taught_by(user_id=None):
        """The classes this account owns or is a teacher of, or everyone's, with their teachers' accounts, oldest first."""
        query = VRClass.query.filter(VRClass.archived_at.is_(None))
        if user_id is not None:
            query = query.filter(_is_taught_by(user_id))
        return (query.options(selectinload(VRClass.owner).lazyload('*'), _with_account(VRClass.teachers, VRClassTeacher.user))
                .order_by(VRClass.id).all())

    @staticmethod
    def find(class_id):
        """The class with this id, its people's accounts read along with it, or None."""
        if class_id > ID_MAX:
            return None
        return (VRClass.query.filter_by(id=class_id)
                .options(_with_account(VRClass.places, VRClassLearner.user), _with_account(VRClass.teachers, VRClassTeacher.user),
                         selectinload(VRClass.assignments).selectinload(VRAssignment.places)).first())

    def learners(self):
        """The accounts in this class, by name."""
        return sorted((place.user for place in self.places), key=_by_name)

    def active_assignments(self):
        return [assignment for assignment in self.assignments if assignment.archived_at is None]

    def place_of(self, user):
        return next((place for place in self.places if place.user_id == user.id), None)

    def open_place_of(self, ocs_uid):
        key = uid_key(ocs_uid)
        return next((place for place in self.open_places if place.uid_key == key), None)

    def is_full(self):
        return len(self.places) + len(self.open_places) >= LEARNERS_MAX

    def is_taught_by(self, user):
        return self.owner_id == user.id or any(teacher.user_id == user.id for teacher in self.teachers)

    def add(self, user):
        self.places.append(VRClassLearner(user_id=user.id, user=user, added_at=now()))

    def remove(self, user_id):
        """True when that account was in the class. What it was assigned is kept, for if it comes back."""
        place = next((place for place in self.places if place.user_id == user_id), None)
        if place is None:
            return False
        self.places.remove(place)
        return True

    def group(self):
        return None if self.ocs_group_id is None else {'id': self.ocs_group_id, 'name': self.ocs_group_name}

    def set_group(self, group):
        """group is {id, name} as read_group() gives it, or None."""
        self.ocs_group_id, self.ocs_group_name = (group['id'], group['name']) if group else (None, None)

    def staff_ids(self):
        return {self.owner_id, *(teacher.user_id for teacher in self.teachers)} - {None}

    def read_teachers(self, ocs):
        """The teachers besides the owner, by name. uid is the OCS one, or the one here for an account with no link."""
        teachers = [teacher.user for teacher in self.teachers if teacher.user_id != self.owner_id]
        return [{'uid': ocs.get(user.id, user.uid), 'name': user.name} for user in sorted(teachers, key=_by_name)]

    def read_learners(self, ocs):
        """The learners, in the order of learners(). ocs is ocs_uids() of them."""
        return [place.read(ocs.get(place.user_id)) for place in sorted(self.places, key=lambda place: _by_name(place.user))]

    def read_line(self, counts, ocs):
        """This class in a list. counts is class_counts(), and ocs is ocs_uids() of the teachers."""
        return {
            'id': self.id,
            'name': self.name,
            'owner': _owner(self.owner, ocs),
            'teachers': self.read_teachers(ocs),
            'group': self.group(),
            'learners': counts['learners'].get(self.id, 0),
            'assignments': counts['assignments'].get(self.id, 0),
        }

    def read(self):
        learners = self.learners()
        ocs = ocs_uids(self.staff_ids() | {user.id for user in learners})
        return {
            'id': self.id,
            'name': self.name,
            'owner': _owner(self.owner, ocs),
            'teachers': self.read_teachers(ocs),
            'group': self.group(),
            'learners': self.read_learners(ocs),
            'open_places': [place.read() for place in sorted(self.open_places, key=lambda place: (place.name.lower(), place.id))],
            'assignments': [assignment.read(learners) for assignment in self.active_assignments()],
        }


class VRAssignment(db.Model):
    __tablename__ = 'vr_assignments'

    id = db.Column(db.Integer, primary_key=True)
    uuid = db.Column(db.String(36), unique=True, nullable=False)
    class_id = db.Column(db.Integer, db.ForeignKey('vr_classes.id'), nullable=False, index=True)
    mission_id = db.Column(db.String(training.MODULE_MAX), nullable=False)
    note = db.Column(db.String(NOTE_MAX), nullable=False, default='')
    min_score = db.Column(db.Integer, nullable=False, default=0)
    due_at = db.Column(db.DateTime, nullable=True)
    whole_class = db.Column(db.Boolean, nullable=False, default=True)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=now)
    archived_at = db.Column(db.DateTime, nullable=True)

    author = db.relationship('User', backref='vr_assignments_made')
    places = db.relationship('VRAssignmentLearner', backref='assignment', cascade='all, delete-orphan')

    def __init__(self, class_id, mission_id, created_by, note='', min_score=0, due_at=None):
        self.uuid = str(uuid.uuid4())
        self.class_id = class_id
        self.mission_id = mission_id
        self.created_by = created_by
        self.note = note
        self.min_score = min_score
        self.due_at = due_at
        self.whole_class = True
        self.created_at = now()

    @staticmethod
    def find(assignment_id):
        return db.session.get(VRAssignment, assignment_id) if assignment_id <= ID_MAX else None

    def give_to(self, users):
        """Give this to the whole class (users is None) or to these learners of it, and to nobody else.
        Someone who only leaves the class keeps their place, for if they come back."""
        self.whole_class = users is None
        chosen = {user.id for user in users or ()}
        for place in list(self.places):
            if place.user_id not in chosen:
                self.places.remove(place)
        held = {place.user_id for place in self.places}
        for user in users or ():
            if user.id not in held:
                self.places.append(VRAssignmentLearner(user_id=user.id, user=user))

    def given_to(self, classmates):
        """Which of the class's learners have this assignment."""
        if self.whole_class:
            return list(classmates)
        chosen = {place.user_id for place in self.places}
        return [user for user in classmates if user.id in chosen]

    def title(self):
        # A mission that has left the game's list still shows, by its id.
        return vr_missions.title_of(self.mission_id) or self.mission_id

    def read(self, classmates):
        return {
            'id': self.id,
            'mission_id': self.mission_id,
            'title': self.title(),
            'note': self.note,
            'min_score': self.min_score,
            'due_at': training.iso(self.due_at),
            'whole_class': self.whole_class,
            'learners': [] if self.whole_class else [user.uid for user in self.given_to(classmates)],
            'created_at': training.iso(self.created_at),
        }


def person(user):
    return None if user is None else {'uid': user.uid, 'name': user.name}


def _owner(user, ocs):
    return None if user is None else {**person(user), 'ocs_uid': ocs.get(user.id)}


def _by_name(user):
    return user.name.lower(), user.uid


def read_group(group):
    """{id, name} with the name's spaces tidied, or None when group isn't an OCS group."""
    if not isinstance(group, dict):
        return None
    number, name = group.get('id'), read_name(group.get('name'), NAME_MAX)
    is_id = isinstance(number, int) and not isinstance(number, bool) and 1 <= number <= GROUP_ID_MAX
    return {'id': number, 'name': name} if is_id and name else None


def _is_taught_by(user_id):
    """For a query of classes: those this account owns or is a teacher of."""
    shared = db.session.query(VRClassTeacher.class_id).filter(VRClassTeacher.user_id == user_id)
    return or_(VRClass.owner_id == user_id, VRClass.id.in_(shared))


def teaches(teacher, learner):
    """Whether the learner is in a class of this teacher's that isn't archived."""
    return (db.session.query(VRClass.id).join(VRClassLearner, VRClassLearner.class_id == VRClass.id)
            .filter(VRClassLearner.user_id == learner.id, VRClass.archived_at.is_(None), _is_taught_by(teacher.id))
            .first()) is not None


def class_counts(classes):
    """How many learners and active assignments each class has, asked for all of them at once."""
    ids = [vr_class.id for vr_class in classes]
    learners = (db.session.query(VRClassLearner.class_id, func.count())
                .filter(VRClassLearner.class_id.in_(ids)).group_by(VRClassLearner.class_id))
    assignments = (db.session.query(VRAssignment.class_id, func.count())
                   .filter(VRAssignment.class_id.in_(ids), VRAssignment.archived_at.is_(None))
                   .group_by(VRAssignment.class_id))
    return {'learners': dict(learners.all()), 'assignments': dict(assignments.all())}


# ── Results ───────────────────────────────────────────────────────────────────────────────────

def played_at(session):
    return whole_second(training.played_when(session))


def result_of(assignment, sessions, at):
    """How one learner is doing with one assignment, from their sessions of its mission.

    A run counts when it was played at or after the assignment was made. The first counted run that
    reached min_score decides between done and late, so playing again later never makes a done
    assignment late. score, played_at and saved_at describe that run, or the latest one if none
    reached it; best_score is the best of every counted run.
    """
    # The API never saves a finished run without a score or a time, but an import can bring one in.
    runs = sorted((s for s in sessions if s.status == training.COMPLETED and played_at(s) is not None
                   and played_at(s) >= assignment.created_at), key=lambda s: (played_at(s), s.id))
    passed = next((s for s in runs if s.score is not None and s.score >= assignment.min_score), None)
    if passed is not None:
        on_time = assignment.due_at is None or played_at(passed) <= assignment.due_at
        status = DONE if on_time else LATE
    elif runs:
        status = BELOW
    elif any(whole_second(s.started_at) >= assignment.created_at for s in sessions):
        status = STARTED
    else:
        status = TODO
    shown = passed or next((s for s in reversed(runs) if s.score is not None), runs[-1] if runs else None)
    return {
        'assignment_id': assignment.id,
        'status': status,
        'overdue': bool(assignment.due_at and at > assignment.due_at and status not in FINISHED),
        'score': shown.score if shown else None,
        'best_score': max((s.score for s in runs if s.score is not None), default=None),
        'runs': len(runs),
        'played_at': training.iso(played_at(shown)) if shown else None,
        'saved_at': training.iso(shown.completed_at) if shown else None,
    }


def _sessions_of(user_ids, mission_ids):
    """{(user_id, mission_id): [sessions]}, read in one query."""
    found = defaultdict(list)
    if user_ids and mission_ids:
        query = TrainingSession.query.filter(TrainingSession.user_id.in_(user_ids), TrainingSession.module.in_(mission_ids))
        for session in query:
            found[(session.user_id, session.module)].append(session)
    return found


def class_results(vr_class):
    """Every learner of the class with their result for each assignment they have."""
    at = now()
    learners, assignments = vr_class.learners(), vr_class.active_assignments()
    has = {assignment.id: {user.id for user in assignment.given_to(learners)} for assignment in assignments}
    sessions = _sessions_of([user.id for user in learners], {assignment.mission_id for assignment in assignments})
    lines = vr_class.read_learners(ocs_uids([user.id for user in learners]))
    return {
        'class': {'id': vr_class.id, 'name': vr_class.name},
        'assignments': [assignment.read(learners) for assignment in assignments],
        'rows': [{
            **line,
            'results': [result_of(assignment, sessions[(user.id, assignment.mission_id)], at)
                        for assignment in assignments if user.id in has[assignment.id]],
        } for user, line in zip(learners, lines)],
    }


def learner_assignments(user):
    """What one learner has been assigned: the soonest due first, then those with no due date."""
    at = now()
    mine = (VRAssignment.query
            .join(VRClass, VRClass.id == VRAssignment.class_id)
            .join(VRClassLearner, VRClassLearner.class_id == VRClass.id)
            .filter(VRClassLearner.user_id == user.id, VRClass.archived_at.is_(None), VRAssignment.archived_at.is_(None))
            .all())
    picked = {place.assignment_id for place in VRAssignmentLearner.query.filter_by(user_id=user.id)}
    mine = [assignment for assignment in mine if assignment.whole_class or assignment.id in picked]
    sessions = _sessions_of([user.id], {assignment.mission_id for assignment in mine})
    lines = []
    for assignment in sorted(mine, key=lambda a: (a.due_at is None, a.due_at or a.created_at, a.id)):
        result = result_of(assignment, sessions[(user.id, assignment.mission_id)], at)
        lines.append({
            'id': assignment.id,
            'class_name': assignment.vr_class.name,
            'mission_id': assignment.mission_id,
            'title': assignment.title(),
            'note': assignment.note,
            'min_score': assignment.min_score,
            'due_at': training.iso(assignment.due_at),
            **{key: result[key] for key in ('status', 'overdue', 'score', 'best_score', 'played_at')},
        })
    return {'server_time': training.iso(at), 'assignments': lines}


# ── Migration (api/data_export_import_api.py and the scripts/db_* scripts) ────────────────────
# People are exported by uid and classes and assignments by uuid, which stay the same on any database.

def _added(row):
    return {'added_by': row.adder.uid if row.adder else None, 'added_at': training.iso(row.added_at)}


def export_classes(classes=None):
    if classes is None:
        classes = VRClass.query.options(_with_account(VRClass.places, VRClassLearner.user)).order_by(VRClass.id).all()
    return [{
        'uuid': vr_class.uuid,
        'name': vr_class.name,
        'owner': vr_class.owner.uid if vr_class.owner else None,
        'created_at': training.iso(vr_class.created_at),
        'archived_at': training.iso(vr_class.archived_at),
        'group': vr_class.group(),
        'learners': sorted(({'uid': place.user.uid, 'added_at': training.iso(place.added_at), 'new': bool(place.is_new)}
                            for place in vr_class.places), key=lambda learner: learner['uid']),
        'teachers': sorted(({'uid': teacher.user.uid, **_added(teacher)} for teacher in vr_class.teachers),
                           key=lambda teacher: teacher['uid']),
        'open_places': sorted(({'ocs_uid': place.ocs_uid, 'name': place.name, **_added(place)} for place in vr_class.open_places),
                              key=lambda place: place['ocs_uid']),
    } for vr_class in classes]


def export_assignments(assignments=None):
    if assignments is None:
        assignments = VRAssignment.query.order_by(VRAssignment.id).all()
    return [{
        'uuid': assignment.uuid,
        'class_uuid': assignment.vr_class.uuid,
        'mission_id': assignment.mission_id,
        'note': assignment.note,
        'min_score': assignment.min_score,
        'due_at': training.iso(assignment.due_at),
        'whole_class': assignment.whole_class,
        'created_by': assignment.author.uid if assignment.author else None,
        'created_at': training.iso(assignment.created_at),
        'archived_at': training.iso(assignment.archived_at),
        'learners': sorted(place.user.uid for place in assignment.places),
    } for assignment in assignments]


def _user(uid):
    return User.query.filter_by(_uid=uid).first() if uid else None


def _import(rows, kind, model, build):
    """Load exported rows. One that is already here (same uuid) is skipped, so importing the same data
    twice adds nothing. build(row, note) makes the row's object, or raises ValueError saying what it lacks."""
    stats = {'imported': 0, 'skipped': 0, 'failed': 0, 'errors': []}
    if not isinstance(rows, list):
        return {**stats, 'failed': 1, 'errors': [f'{kind}: the data must be a list']}
    for row in rows:
        try:
            if model.query.filter_by(uuid=row.get('uuid')).first():
                stats['skipped'] += 1
                continue
            if not row.get('uuid') or parse_time(row.get('created_at')) is None:
                raise ValueError('no uuid or created_at')
            made = build(row, lambda text: stats['errors'].append(f"{kind} {row.get('uuid')!r}: {text}"))
            made.uuid = row['uuid']
            made.created_at = parse_time(row['created_at'])
            made.archived_at = parse_time(row.get('archived_at'))
            db.session.add(made)
            db.session.commit()
            stats['imported'] += 1
        except Exception as e:
            db.session.rollback()
            stats['failed'] += 1
            stats['errors'].append(f'{kind}: {e}')
    return stats


def _import_teachers(vr_class, rows, owner, note):
    held = {owner}
    for row in rows:
        user = _user(row.get('uid')) if isinstance(row, dict) else None
        if user is None:
            note(f'no user for the teacher {row!r}')
        elif user not in held:
            held.add(user)
            adder = _user(row.get('added_by'))
            vr_class.teachers.append(VRClassTeacher(user=user, added_by=adder.id if adder else None,
                                                    added_at=parse_time(row.get('added_at')) or now()))


def _import_open_places(vr_class, rows, note):
    for row in rows:
        ocs_uid, name = (read_ocs_uid(row.get('ocs_uid')), read_name(row.get('name'))) if isinstance(row, dict) else (None, None)
        if ocs_uid is None or name is None:
            note(f"the open place {row!r} can't be used")
        elif vr_class.open_place_of(ocs_uid) is None:
            adder = _user(row.get('added_by'))
            vr_class.open_places.append(VRClassOpenPlace(ocs_uid, name, adder.id if adder else None, parse_time(row.get('added_at'))))


def import_classes(rows):
    def build(row, note):
        if not isinstance(row.get('name'), str) or not NAME_MIN <= len(row['name']) <= NAME_MAX:
            raise ValueError('no usable name')
        owner = _user(row.get('owner'))
        vr_class = VRClass(row['name'], owner.id if owner else None)
        for learner in row.get('learners') or []:
            user = _user(learner.get('uid'))
            if user is None:
                note(f"no user for the learner {learner.get('uid')!r}")
                continue
            vr_class.places.append(VRClassLearner(user=user, added_at=parse_time(learner.get('added_at')) or now(),
                                                  is_new=learner.get('new') is True))
        # An export from before OCS accounts has none of these.
        vr_class.set_group(read_group(row.get('group')))
        if row.get('group') is not None and vr_class.group() is None:
            note(f"the group {row['group']!r} can't be used")
        _import_teachers(vr_class, row.get('teachers') or [], owner, note)
        _import_open_places(vr_class, row.get('open_places') or [], note)
        return vr_class
    return _import(rows, 'VRClass', VRClass, build)


def import_assignments(rows):
    def build(row, note):
        vr_class = VRClass.query.filter_by(uuid=row.get('class_uuid')).first()
        mission_id = row.get('mission_id')
        # A mission may have left the game since, but it is still written like one.
        if (vr_class is None or not isinstance(mission_id, str) or len(mission_id) > training.MODULE_MAX
                or not training.MODULE_PATTERN.fullmatch(mission_id)):
            raise ValueError(f"no mission, or no class {row.get('class_uuid')!r}")
        note_text, min_score = row.get('note') or '', row.get('min_score') or 0
        if (not isinstance(note_text, str) or len(note_text) > NOTE_MAX or not isinstance(min_score, int)
                or isinstance(min_score, bool) or not 0 <= min_score <= training.SCORE_MAX):
            raise ValueError(f"the note or min_score of {row.get('uuid')!r} can't be used")
        author = _user(row.get('created_by'))
        assignment = VRAssignment(vr_class.id, mission_id, author.id if author else None,
                                  note=note_text, min_score=min_score,
                                  due_at=parse_time(row.get('due_at')))
        # Only an exported true means everyone: a missing value must not give it to the whole class.
        assignment.whole_class = row.get('whole_class') is True
        for uid in row.get('learners') or []:
            user = _user(uid)
            if user is None:
                note(f'no user for the learner {uid!r}')
                continue
            assignment.places.append(VRAssignmentLearner(user=user))
        return assignment
    return _import(rows, 'VRAssignment', VRAssignment, build)
