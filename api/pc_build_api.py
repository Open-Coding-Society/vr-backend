# This code was generated using Claude (Anthropic).
"""
PC Build Checker API for OCS VR (a student's AP CSP Create task).

Sign in with /api/authenticate, then:

- GET    /api/pcbuild/parts           the part types and the 18 parts
- POST   /api/pcbuild/check           check six part ids with check_build, save and return the build
- GET    /api/pcbuild                 the signed-in user's saved builds, newest first
- DELETE /api/pcbuild/<build_id>      delete one of your own builds

The owner is always the signed-in account. Guest accounts are refused before the route runs
(their allowed_requests list in model/dataconfigs/account_types.json does not include these).
Manual requests are in api/pc_build.http; scripts/verify_pc_build.py checks every rule here.
"""
from flask import Blueprint, g
from flask_restful import Api, Resource

from api.authorize import token_required
from api.request_body import json_object
from model import pc_build
from model.pc_build import PcBuild

pc_build_api = Blueprint('pc_build_api', __name__, url_prefix='/api/pcbuild')
api = Api(pc_build_api)

MAX_PARTS = 6


def _read_name(body):
    """(name, None), or (None, why the body's name is not usable)."""
    name = body.get('name')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= pc_build.NAME_MAX:
        return None, f'name is required and must be 1 to {pc_build.NAME_MAX} characters'
    return name.strip(), None


def _read_parts(body):
    """(ids, None), or (None, why the body's parts are not usable)."""
    ids = body.get('parts')
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_PARTS:
        return None, f'parts is required and must be a list of 1 to {MAX_PARTS} part ids'
    known = {part['id'] for part in pc_build.get_parts()}
    for part_id in ids:
        if not isinstance(part_id, str) or part_id not in known:
            return None, f'parts has an unknown part id: {part_id!r}'
    if len(set(ids)) != len(ids):
        return None, 'parts must not repeat a part id'
    return ids, None


class PcBuildAPI:

    class _Parts(Resource):
        @token_required()
        def get(self):
            """The part types and every part."""
            return {'types': list(pc_build.PART_TYPES), 'parts': pc_build.get_parts()}, 200

    class _Check(Resource):
        @token_required()
        def post(self):
            """Check and save a build. Body: {name, parts: [part ids]}."""
            user = g.current_user
            body = json_object()
            name, error = _read_name(body)
            if error:
                return {'message': error}, 400
            ids, error = _read_parts(body)
            if error:
                return {'message': error}, 400

            try:
                result = check_build(pc_build.parts_from_ids(ids))
            except NotImplementedError:
                return {'message': 'check_build is not written yet'}, 501
            build = PcBuild(user.id, name, ids, result['score'], result['compatible'], result['problems']).create()
            # watts_needed isn't stored; it comes straight from this check
            return {**build.read(), 'watts_needed': result.get('watts_needed')}, 201

    class _Builds(Resource):
        @token_required()
        def get(self):
            """The signed-in user's builds, newest first."""
            builds = PcBuild.query.filter_by(user_id=g.current_user.id).order_by(
                PcBuild.created_at.desc(), PcBuild.id.desc()).all()
            return [build.read() for build in builds], 200

    class _Build(Resource):
        @token_required()
        def delete(self, build_id):
            """Delete one of your own builds."""
            build = PcBuild.query.get(build_id)
            if build is None:
                return {'message': 'No build with that id'}, 404
            if build.user_id != g.current_user.id:
                return {'message': 'You can only delete your own builds'}, 403
            build.delete()
            return {'message': 'Build deleted'}, 200

    api.add_resource(_Parts, '/parts')
    api.add_resource(_Check, '/check')
    api.add_resource(_Builds, '')
    api.add_resource(_Build, '/<int:build_id>')


# The name is looked up here at call time so a test can swap model.pc_build.check_build and this one.
check_build = pc_build.check_build
