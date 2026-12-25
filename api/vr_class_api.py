"""
Classes and assignments API for OCS VR.

A Teacher (or an Admin) on the website:

- GET    /api/vr/classes                        the classes the caller manages
- POST   /api/vr/classes                        make one. Body: {name}
- GET    /api/vr/classes/<id>                   its learners and assignments
- PUT    /api/vr/classes/<id>                   rename it. Body: {name}
- DELETE /api/vr/classes/<id>                   archive it
- POST   /api/vr/classes/<id>/learners          add learners. Body: {uids}
- DELETE /api/vr/classes/<id>/learners/<uid>    take one out
- POST   /api/vr/classes/<id>/assignments       assign a mission. Body: {mission_id, note?, min_score?, due_at?, learners?}
- PUT    /api/vr/assignments/<id>               change one. Body: any of {note, min_score, due_at, learners}
- DELETE /api/vr/assignments/<id>               archive it
- GET    /api/vr/classes/<id>/results           who is done, with what score and when

A learner, in the game or on the website:

- GET    /api/vr/assignments                    what they have been assigned, and nobody else's

A Teacher manages only their own classes, and an Admin manages every class. Somebody else's class is
answered like one that does not exist, so nobody can find out which ids are real. Scores still come in
through /api/sessions (api/training_api.py). Manual requests are in api/vr_class.http;
scripts/verify/verify_vr_assignments.py checks every rule here.
"""
import unicodedata
from functools import wraps

from flask import Blueprint, g
from flask_restful import Api, Resource
from sqlalchemy.exc import IntegrityError

from __init__ import db
from api.authorize import token_required
from api.request_body import json_object
from model import account_types, training, vr_assignment, vr_missions
from model.user import User
from model.vr_assignment import VRAssignment, VRClass

vr_class_api = Blueprint('vr_class_api', __name__, url_prefix='/api/vr')
api = Api(vr_class_api)

UIDS_MAX = 100  # learners added in one request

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
    return vr_class if user.is_admin() or vr_class.owner_id == user.id else None


def _find_class(class_id):
    return _managed(VRClass.find(class_id))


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


def _is_plain(text):
    """False when text has a character that can't be stored or shown, such as half of an emoji."""
    return all(unicodedata.category(letter) not in ('Cc', 'Cs') for letter in text)


def _read_name(body):
    name = body.get('name')
    name = ' '.join(name.split()) if isinstance(name, str) else ''
    # At least one letter, digit or sign: some characters are invisible.
    if not _is_plain(name) or not any(unicodedata.category(letter)[0] in 'LNPS' for letter in name):
        name = ''
    if not vr_assignment.NAME_MIN <= len(name) <= vr_assignment.NAME_MAX:
        raise VRClassError(f'Give the class a name of {vr_assignment.NAME_MIN} to {vr_assignment.NAME_MAX} characters')
    return name


def _read_note(body):
    note = body.get('note')
    if note is None:
        return ''
    note = note.replace('\r\n', '\n').strip() if isinstance(note, str) else None
    if note is None or len(note) > vr_assignment.NOTE_MAX or not _is_plain(note.replace('\n', '')):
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


def _read_learners(body, classmates):
    """The learners an assignment is for, or None for the whole class."""
    if body.get('learners') is None:
        return None
    in_class = {user.uid: user for user in classmates}
    uids = _read_uids(body['learners'], 'learners', vr_assignment.LEARNERS_MAX)
    missing = [uid for uid in uids if uid not in in_class]
    if missing:
        raise VRClassError(f'Not in this class: {", ".join(uid if _is_plain(uid) else "?" for uid in missing[:5])}')
    return [in_class[uid] for uid in uids]


class VRClassAPI:

    class _Classes(VRClassResource):
        @token_required(account_types.staff_roles())
        def get(self):
            user = g.current_user
            classes = VRClass.active(None if user.is_admin() else user.id)
            counts = vr_assignment.class_counts(classes)
            return {'classes': [vr_class.read_line(counts) for vr_class in classes]}, 200

        @token_required(account_types.staff_roles())
        def post(self):
            user = g.current_user
            name = _read_name(json_object())
            if len(VRClass.active(user.id)) >= vr_assignment.CLASSES_MAX:
                raise VRClassError(f'You can have at most {vr_assignment.CLASSES_MAX} classes. Delete one you no longer use')
            vr_class = VRClass(name, user.id)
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
            vr_class.name = _read_name(json_object())
            db.session.commit()
            return {'class': vr_class.read()}, 200

        @token_required(account_types.staff_roles())
        def delete(self, class_id):
            vr_class = _find_class(class_id)
            if vr_class is None:
                return _NO_CLASS
            vr_class.archived_at = vr_assignment.now()
            db.session.commit()
            return {'message': f'{vr_class.name} is deleted'}, 200

    class _Learners(VRClassResource):
        @token_required(account_types.staff_roles())
        def post(self, class_id):
            """Add learners by uid. One that can't be added is listed with the reason, and the rest are added."""
            vr_class = _find_class(class_id)
            if vr_class is None:
                return _NO_CLASS
            uids = _read_uids(json_object().get('uids'), 'uids', UIDS_MAX)
            # By uid here too: some databases match text without looking at its case.
            accounts = {user.uid: user for user in User.query.filter(User._uid.in_([uid for uid in uids if _is_plain(uid)]))}
            in_class = {place.user_id for place in vr_class.places}
            answer = {'added': [], 'already': [], 'refused': []}
            for uid in uids:
                user = accounts.get(uid)
                if user is not None and user.id in in_class:
                    answer['already'].append(uid)
                    continue
                reason = 'No account has this user id.' if user is None else vr_assignment.can_learn(user)
                if reason is None and len(vr_class.places) >= vr_assignment.LEARNERS_MAX:
                    reason = f'The class is full ({vr_assignment.LEARNERS_MAX} learners).'
                if reason is not None:
                    answer['refused'].append({'uid': uid, 'reason': reason})
                    continue
                vr_class.add(user)
                answer['added'].append(uid)
            db.session.commit()
            return answer, 200

    class _Learner(VRClassResource):
        @token_required(account_types.staff_roles())
        def delete(self, class_id, uid):
            vr_class = _find_class(class_id)
            if vr_class is None:
                return _NO_CLASS
            place = next((place for place in vr_class.places if place.user.uid == uid), None)
            if place is None:
                return {'message': f'{uid} is not in this class'}, 404
            vr_class.remove(place.user_id)
            db.session.commit()
            return {'message': f'{uid} is no longer in {vr_class.name}'}, 200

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
    api.add_resource(_Learner, '/classes/<int:class_id>/learners/<string:uid>')
    api.add_resource(_Assign, '/classes/<int:class_id>/assignments')
    api.add_resource(_Results, '/classes/<int:class_id>/results')
    api.add_resource(_Assignment, '/assignments/<int:assignment_id>')
    api.add_resource(_Mine, '/assignments')
