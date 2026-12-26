"""
Classes and assignments API for OCS VR.

A Teacher (or an Admin) on the website:

- GET    /api/vr/classes                             the classes the caller manages
- POST   /api/vr/classes                             make one. Body: {name, group?}
- GET    /api/vr/classes/<id>                        its people and assignments
- PUT    /api/vr/classes/<id>                        change it. Body: any of {name, group}
- DELETE /api/vr/classes/<id>                        archive it
- POST   /api/vr/classes/<id>/teachers               add a teacher. Body: {uid}, their OCS user ID
- DELETE /api/vr/classes/<id>/teachers/<uid>         take one out, by the same user ID
- POST   /api/vr/classes/<id>/learners               add learners. Body: {uids?, ocs_people?: [{uid, name}]}
- PUT    /api/vr/classes/<id>/learners/<uid>         confirm a new one. Body: {new: false}
- DELETE /api/vr/classes/<id>/learners/<uid>         take one out
- DELETE /api/vr/classes/<id>/open_places/<place>    take out a place kept for somebody who hasn't been here
- POST   /api/vr/classes/<id>/assignments            assign a mission. Body: {mission_id, note?, min_score?, due_at?, learners?}
- PUT    /api/vr/assignments/<id>                    change one. Body: any of {note, min_score, due_at, learners}
- DELETE /api/vr/assignments/<id>                    archive it
- GET    /api/vr/classes/<id>/results                who is done, with what score and when

A learner, in the game or on the website:

- GET    /api/vr/assignments                    what they have been assigned, and nobody else's

A Teacher manages the classes they own or were added to, and an Admin manages every class. Only the owner or
an Admin adds and removes teachers and deletes the class. Somebody else's class is answered like one that
does not exist, so nobody can find out which ids are real. A uid is the user ID here, except where it says
the OCS one. An OCS user ID that nobody here is linked to gets an open place (model/vr_class_people.py), and
the answer is the same whether or not an account here has that user ID. Scores still come in through
/api/sessions (api/training_api.py). Manual requests are in api/vr_class.http;
scripts/verify/verify_vr_assignments.py and verify_vr_class_sharing.py check every rule here.
"""
from functools import wraps

from flask import Blueprint, current_app, g
from flask_restful import Api, Resource
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from __init__ import db
from api.authorize import token_required
from api.request_body import json_object
from model import account_types, training, vr_assignment, vr_missions
from model.ocs_link import OcsLink, is_staff, ocs_uids, uid_key
from model.user import User
from model.vr_assignment import VRAssignment, VRClass
from model.vr_class_people import VRClassOpenPlace, VRClassTeacher, can_learn, is_plain, last_seen_users, read_name, read_ocs_uid

vr_class_api = Blueprint('vr_class_api', __name__, url_prefix='/api/vr')
api = Api(vr_class_api)

UIDS_MAX = 100  # learners added in one request, uids and ocs_people together

_NO_CLASS = {'message': 'No class with that id'}, 404
_NO_ASSIGNMENT = {'message': 'No assignment with that id'}, 404


class VRClassError(Exception):
    """A request about a class that can't be done. Its text is the answer's message."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code

    def response(self):
        return {'message': str(self)}, self.status_code


def class_errors(func):
    """Every VRClassError inside a class route becomes {message} with its status."""
    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            try:
                return func(*args, **kwargs)
            except IntegrityError:
                # The same change was saved by a request made at the same moment, such as a double click.
                # The second time round it finds what the other one saved.
                db.session.rollback()
                return func(*args, **kwargs)
        except VRClassError as error:
            db.session.rollback()
            return error.response()
    return wrapper


class VRClassResource(Resource):
    """Base for the routes that manage classes: errors as {message}. Who may use one is on the route itself."""
    method_decorators = [class_errors]


def _managed(vr_class):
    """The class when the signed-in account may manage it and it isn't archived, else None."""
    if vr_class is None or vr_class.archived_at is not None:
        return None
    user = g.current_user
    return vr_class if user.is_admin() or vr_class.is_taught_by(user) else None


def _find_class(class_id):
    return _managed(VRClass.find(class_id))


def _owns(vr_class):
    return g.current_user.is_admin() or vr_class.owner_id == g.current_user.id


def _need_owner(vr_class, what):
    # A co-teacher sees the class, so this needn't look like a class that doesn't exist.
    if not _owns(vr_class):
        who = "Only the class's owner or an Admin can" if vr_class.owner_id else 'This class has no owner any more, so only an Admin can'
        raise VRClassError(f'{who} {what}', 403)


def _log_added(what, vr_class):
    current_app.logger.info('AUDIT %s added to class %d by uid=%r', what, vr_class.id, g.current_user.uid)


def _find_assignment(assignment_id):
    """(assignment, its class) when the signed-in account may manage it and neither is archived, else (None, None)."""
    assignment = VRAssignment.find(assignment_id)
    if assignment is None or assignment.archived_at is not None:
        return None, None
    vr_class = _find_class(assignment.class_id)
    return (assignment, vr_class) if vr_class else (None, None)


def _saved(assignment, classmates):
    """Saves the assignment and answers with it. It is read before the commit, after which every account
    would be read again one by one."""
    db.session.flush()
    answer = {'assignment': assignment.read(classmates)}
    db.session.commit()
    return answer


def _read_name(body):
    name = read_name(body.get('name'), vr_assignment.NAME_MAX)
    if name is None or len(name) < vr_assignment.NAME_MIN:
        raise VRClassError(f'Give the class a name of {vr_assignment.NAME_MIN} to {vr_assignment.NAME_MAX} characters')
    return name


def _read_group(body):
    """The OCS group a class came from, or None."""
    if body.get('group') is None:
        return None
    group = vr_assignment.read_group(body['group'])
    if group is None:
        raise VRClassError(f"The group must have the OCS group's id and a name of at most {vr_assignment.NAME_MAX} characters")
    return group


def _read_note(body):
    note = body.get('note')
    if note is None:
        return ''
    note = note.replace('\r\n', '\n').strip() if isinstance(note, str) else None
    if note is None or len(note) > vr_assignment.NOTE_MAX or not is_plain(note.replace('\n', '')):
        raise VRClassError(f'The note must be plain text of at most {vr_assignment.NOTE_MAX} characters')
    return note


def _read_min_score(body):
    score = body.get('min_score')
    if score is None:
        return 0
    if isinstance(score, bool) or not isinstance(score, int) or not 0 <= score <= training.SCORE_MAX:
        raise VRClassError(f'The score needed must be a whole number from 0 to {training.SCORE_MAX}')
    return score


def _read_due_at(body):
    if body.get('due_at') is None:
        return None
    due_at = vr_assignment.parse_time(body['due_at'])
    if due_at is None:
        raise VRClassError('The due date must be a date and time with its time zone, such as 2027-01-15T23:59:00Z')
    return due_at


def _read_uids(value, field, most):
    """A list of uids, each once, in the order they were sent."""
    if not isinstance(value, list) or not value or not all(isinstance(uid, str) and uid for uid in value):
        raise VRClassError(f'{field} must be a list with at least one user id')
    uids = list(dict.fromkeys(value))
    if len(uids) > most:
        raise VRClassError(f'{field} can have at most {most} user ids at once')
    return uids


def _read_additions(body):
    """(uids, OCS people) to add to a class. Either can be left out, and somebody named twice is there once."""
    people = body.get('ocs_people')
    uids = [] if people and not body.get('uids') else _read_uids(body.get('uids'), 'uids', UIDS_MAX)
    people = [] if people is None else people
    if not isinstance(people, list) or not all(isinstance(person, dict) for person in people):
        raise VRClassError('ocs_people must be a list of {uid, name}')
    once = {}
    for person in people:
        uid = person.get('uid')
        once.setdefault((True, uid_key(uid)) if isinstance(uid, str) else (False, repr(uid)), person)
    if len(uids) + len(once) > UIDS_MAX:
        raise VRClassError(f'At most {UIDS_MAX} people can be added at once')
    return uids, list(once.values())


def _read_learners(body, classmates):
    """The learners an assignment is for, or None for the whole class."""
    if body.get('learners') is None:
        return None
    in_class = {user.uid: user for user in classmates}
    uids = _read_uids(body['learners'], 'learners', vr_assignment.LEARNERS_MAX)
    missing = [uid for uid in uids if uid not in in_class]
    if missing:
        raise VRClassError(f'Not in this class: {", ".join(uid if is_plain(uid) else "?" for uid in missing[:5])}')
    return [in_class[uid] for uid in uids]


class VRClassAPI:

    class _Classes(VRClassResource):
        @token_required(account_types.staff_roles())
        def get(self):
            user = g.current_user
            classes = VRClass.taught_by(None if user.is_admin() else user.id)
            counts = vr_assignment.class_counts(classes)
            ocs = ocs_uids({user_id for vr_class in classes for user_id in vr_class.staff_ids()})
            return {'classes': [vr_class.read_line(counts, ocs) for vr_class in classes]}, 200

        @token_required(account_types.staff_roles())
        def post(self):
            user = g.current_user
            body = json_object()
            name, group = _read_name(body), _read_group(body)
            if len(VRClass.active(user.id)) >= vr_assignment.CLASSES_MAX:
                raise VRClassError(f'You can have at most {vr_assignment.CLASSES_MAX} classes. Delete one you no longer use')
            vr_class = VRClass(name, user.id)
            vr_class.set_group(group)
            db.session.add(vr_class)
            db.session.commit()
            return {'class': vr_class.read()}, 201

    class _Class(VRClassResource):
        @token_required(account_types.staff_roles())
        def get(self, class_id):
            vr_class = _find_class(class_id)
            return ({'class': vr_class.read()}, 200) if vr_class else _NO_CLASS

        @token_required(account_types.staff_roles())
        def put(self, class_id):
            vr_class = _find_class(class_id)
            if vr_class is None:
                return _NO_CLASS
            body = json_object()
            name = _read_name(body) if 'name' in body or 'group' not in body else vr_class.name
            group = _read_group(body) if 'group' in body else vr_class.group()
            vr_class.name = name
            vr_class.set_group(group)
            db.session.commit()
            return {'class': vr_class.read()}, 200

        @token_required(account_types.staff_roles())
        def delete(self, class_id):
            vr_class = _find_class(class_id)
            if vr_class is None:
                return _NO_CLASS
            _need_owner(vr_class, 'delete it')
            vr_class.archived_at = vr_assignment.now()
            db.session.commit()
            return {'message': f'{vr_class.name} is deleted'}, 200

    class _Teachers(VRClassResource):
        @token_required(account_types.staff_roles())
        def post(self, class_id):
            """Add a teacher by their OCS user ID. For somebody who is a teacher of it already nothing changes."""
            vr_class = _find_class(class_id)
            if vr_class is None:
                return _NO_CLASS
            _need_owner(vr_class, 'add a teacher')
            uid = read_ocs_uid(json_object().get('uid'))
            if uid is None:
                raise VRClassError("uid must be the teacher's OCS user ID")
            link = OcsLink.last_seen(uid, role=account_types.ocs_role('teacher'))
            if link is None:
                raise VRClassError('Ask them to open the hub once.', 404)
            added = not vr_class.is_taught_by(link.user)
            if added:
                if not is_staff(link.user):
                    raise VRClassError(f'{uid} is not a teacher on OCS')
                if len(vr_class.teachers) >= vr_assignment.TEACHERS_MAX:
                    raise VRClassError(f'A class can have at most {vr_assignment.TEACHERS_MAX} teachers besides its owner')
                vr_class.teachers.append(VRClassTeacher(user_id=link.user.id, user=link.user, added_by=g.current_user.id))
                kept = vr_class.open_place_of(uid)
                if kept is not None:  # from the OCS group they are in with their students
                    vr_class.open_places.remove(kept)
                db.session.commit()
                _log_added(f'teacher uid={link.user.uid!r}', vr_class)
            return {'teachers': vr_class.read_teachers(ocs_uids(vr_class.staff_ids()))}, 200

    class _Teacher(VRClassResource):
        @token_required(account_types.staff_roles())
        def delete(self, class_id, uid):
            """Take a teacher out, by the user ID the class shows for them. A teacher can take themself out."""
            vr_class = _find_class(class_id)
            if vr_class is None:
                return _NO_CLASS
            ocs = ocs_uids(vr_class.staff_ids())
            found = [teacher for teacher in vr_class.teachers if uid_key(ocs.get(teacher.user_id, teacher.user.uid)) == uid_key(uid)]
            if not _owns(vr_class):
                found = [teacher for teacher in found if teacher.user_id == g.current_user.id]
                if not found:
                    _need_owner(vr_class, 'take another teacher out')
            if not found:
                return {'message': f'{uid} is not a teacher added to this class'}, 404
            for teacher in found:
                vr_class.teachers.remove(teacher)
            db.session.commit()
            return {'message': f'{uid} is no longer a teacher of {vr_class.name}'}, 200

    class _Learners(VRClassResource):
        @token_required(account_types.staff_roles())
        def post(self, class_id):
            """Add learners, by uid or by OCS user ID. One that can't be added is listed with the reason, and the
            rest are added. Each is in the answer by the user ID they were asked for by."""
            vr_class = _find_class(class_id)
            if vr_class is None:
                return _NO_CLASS
            uids, people = _read_additions(json_object())
            # By uid here too: some databases match text without looking at its case.
            accounts = {user.uid: user for user in User.query.options(joinedload(User.ocs_link))
                        .filter(User._uid.in_([uid for uid in uids if is_plain(uid)]))}
            # Somebody without a usable name goes by their user ID, until OCS says who they are.
            people = [(person.get('uid'), read_ocs_uid(person.get('uid')), read_name(person.get('name'))) for person in people]
            linked = last_seen_users([ocs_uid for _, ocs_uid, _ in people if ocs_uid])
            full = f'The class is full ({vr_assignment.LEARNERS_MAX} learners).'
            answer, added = {'added': [], 'already': [], 'refused': [], 'open': []}, []

            def refuse(uid, reason):
                answer['refused'].append({'uid': uid, 'reason': reason})

            def add(uid, user, is_new=False):
                # A place kept for this person, from when they were a guest for example, becomes theirs.
                kept = vr_class.open_place_of(user.ocs_link.ocs_uid) if user.ocs_link else None
                if vr_class.place_of(user):
                    answer['already'].append(uid)
                else:
                    reason = can_learn(user) or (full if kept is None and vr_class.is_full() else None)
                    if reason is not None:
                        return refuse(uid, reason)
                    vr_class.add(user, is_new)
                    answer['added'].append(uid)
                    added.append(f'learner uid={user.uid!r}')
                if kept is not None:
                    vr_class.open_places.remove(kept)

            for uid in uids:
                if uid in accounts:
                    add(uid, accounts[uid])
                else:
                    refuse(uid, 'No account has this user id.')
            for uid, ocs_uid, name in people:
                if ocs_uid is None:
                    refuse(uid if isinstance(uid, str) else None, "This user ID can't be used.")
                elif uid_key(ocs_uid) in linked:
                    # When several people have used the user ID, a teacher has to say whether this is the right one.
                    add(uid, *linked[uid_key(ocs_uid)])
                elif vr_class.open_place_of(ocs_uid):
                    answer['already'].append(uid)
                elif vr_class.is_full():
                    refuse(uid, full)
                else:
                    # Nothing is said about an account here with this user ID: it may be somebody else's.
                    vr_class.open_places.append(VRClassOpenPlace(ocs_uid, name or ocs_uid, g.current_user.id))
                    answer['open'].append(uid)
                    added.append(f'open place for ocs_uid={ocs_uid!r}')
            db.session.commit()
            for what in added:
                _log_added(what, vr_class)
            return answer, 200

    class _Learner(VRClassResource):
        @staticmethod
        def _find(class_id, uid):
            """(the class, this learner's place in it), each None when there is none."""
            vr_class = _find_class(class_id)
            return vr_class, next((place for place in vr_class.places if place.user.uid == uid), None) if vr_class else None

        @token_required(account_types.staff_roles())
        def put(self, class_id, uid):
            """A teacher says that somebody who took an open place belongs in the class."""
            vr_class, place = self._find(class_id, uid)
            if vr_class is None:
                return _NO_CLASS
            if json_object().get('new') is not False:
                raise VRClassError('new can only be changed to false')
            if place is None:
                return {'message': f'{uid} is not in this class'}, 404
            place.is_new = False
            answer = {'learner': place.read(ocs_uids([place.user_id]).get(place.user_id))}
            db.session.commit()
            return answer, 200

        @token_required(account_types.staff_roles())
        def delete(self, class_id, uid):
            vr_class, place = self._find(class_id, uid)
            if vr_class is None:
                return _NO_CLASS
            if place is None:
                return {'message': f'{uid} is not in this class'}, 404
            vr_class.remove(place.user_id)
            db.session.commit()
            return {'message': f'{uid} is no longer in {vr_class.name}'}, 200

    class _OpenPlace(VRClassResource):
        @token_required(account_types.staff_roles())
        def delete(self, class_id, place_id):
            vr_class = _find_class(class_id)
            if vr_class is None:
                return _NO_CLASS
            place = next((place for place in vr_class.open_places if place.id == place_id), None)
            if place is None:
                return {'message': 'No open place with that id in this class'}, 404
            message = {'message': f'{place.ocs_uid} no longer has a place in {vr_class.name}'}
            vr_class.open_places.remove(place)
            db.session.commit()
            return message, 200

    class _Assign(VRClassResource):
        @token_required(account_types.staff_roles())
        def post(self, class_id):
            vr_class = _find_class(class_id)
            if vr_class is None:
                return _NO_CLASS
            body = json_object()
            mission_id = body.get('mission_id')
            if not isinstance(mission_id, str) or not vr_missions.is_mission(mission_id):
                raise VRClassError('Choose a mission from the list')
            if len(vr_class.active_assignments()) >= vr_assignment.ASSIGNMENTS_MAX:
                raise VRClassError(f'A class can have at most {vr_assignment.ASSIGNMENTS_MAX} assignments. Delete one it no longer needs')
            classmates = vr_class.learners()
            learners = _read_learners(body, classmates)
            assignment = VRAssignment(vr_class.id, mission_id, g.current_user.id, note=_read_note(body),
                                      min_score=_read_min_score(body), due_at=_read_due_at(body))
            assignment.give_to(learners)
            db.session.add(assignment)
            return _saved(assignment, classmates), 201

    class _Assignment(VRClassResource):
        @token_required(account_types.staff_roles())
        def put(self, assignment_id):
            """Change only the fields that were sent. null clears due_at, and gives it to the whole class for learners."""
            assignment, vr_class = _find_assignment(assignment_id)
            if assignment is None:
                return _NO_ASSIGNMENT
            body = json_object()
            if body.get('mission_id', assignment.mission_id) != assignment.mission_id:
                raise VRClassError("An assignment's mission can't be changed. Delete it and assign the other one")
            classmates = vr_class.learners()
            # Every field is read before the first is changed, so a refused request changes nothing.
            changes = {field: read(body) for field, read in
                       (('note', _read_note), ('min_score', _read_min_score), ('due_at', _read_due_at)) if field in body}
            learners = _read_learners(body, classmates)
            for field, value in changes.items():
                setattr(assignment, field, value)
            if 'learners' in body:
                assignment.give_to(learners)
            return _saved(assignment, classmates), 200

        @token_required(account_types.staff_roles())
        def delete(self, assignment_id):
            assignment, _ = _find_assignment(assignment_id)
            if assignment is None:
                return _NO_ASSIGNMENT
            assignment.archived_at = vr_assignment.now()
            db.session.commit()
            return {'message': f'{assignment.title()} is no longer assigned'}, 200

    class _Results(VRClassResource):
        @token_required(account_types.staff_roles())
        def get(self, class_id):
            vr_class = _find_class(class_id)
            return (vr_assignment.class_results(vr_class), 200) if vr_class else _NO_CLASS

    class _Mine(Resource):
        @token_required()
        def get(self):
            return vr_assignment.learner_assignments(g.current_user), 200

    api.add_resource(_Classes, '/classes')
    api.add_resource(_Class, '/classes/<int:class_id>')
    api.add_resource(_Learners, '/classes/<int:class_id>/learners')
    api.add_resource(_Learner, '/classes/<int:class_id>/learners/<path:uid>')
    api.add_resource(_OpenPlace, '/classes/<int:class_id>/open_places/<int:place_id>')
    api.add_resource(_Teachers, '/classes/<int:class_id>/teachers')
    api.add_resource(_Teacher, '/classes/<int:class_id>/teachers/<path:uid>')  # an OCS user ID can have a / in it
    api.add_resource(_Assign, '/classes/<int:class_id>/assignments')
    api.add_resource(_Results, '/classes/<int:class_id>/results')
    api.add_resource(_Assignment, '/assignments/<int:assignment_id>')
    api.add_resource(_Mine, '/assignments')
