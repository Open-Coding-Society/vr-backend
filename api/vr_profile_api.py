# This code was generated using Claude (Anthropic).
"""
VR game profile API for OCS VR (vr-game Phase 16).

The game signs in with /api/authenticate, then:

- GET /api/vr/profile   the signed-in learner's saved game: {learner_id, schema_version, data,
                        updated_at}, or 404 when they have never saved one
- PUT /api/vr/profile   saves it. Body: {schema_version, data, updated_at?}. With updated_at (the
                        copy the game last had), a newer copy saved from another device is not
                        overwritten: the answer is 409 with that newer copy, for the game to merge.

The profile is always the signed-in account's, so nobody can read or change somebody else's.
Manual requests are in api/vr_profile.http; scripts/verify/verify_vr_profile.py checks every rule here.
"""
from flask import Blueprint, g
from flask_restful import Api, Resource

from api.authorize import token_required
from api.request_body import json_object
from model.vr_profile import VRProfile, check_body, _parse

vr_profile_api = Blueprint('vr_profile_api', __name__, url_prefix='/api/vr')
api = Api(vr_profile_api)


class VRProfileAPI:

    class _Profile(Resource):
        @token_required()
        def get(self):
            """The signed-in learner's saved game, or 404 when there's none yet."""
            profile = VRProfile.of(g.current_user.id)
            if profile is None:
                return {'message': 'No saved game for this account yet'}, 404
            return profile.read(), 200

        @token_required()
        def put(self):
            """Save the signed-in learner's game (replaces the last save)."""
            user = g.current_user
            body = json_object()
            version, data, error = check_body(body)
            if error:
                return {'message': error}, 400
            current = VRProfile.of(user.id)
            if current is not None and body.get('updated_at') is not None:
                seen = _parse(body.get('updated_at'))
                if seen is None:
                    return {'message': 'updated_at must be the time the game got its copy, as the API sent it'}, 400
                if current.updated_at.replace(microsecond=0) > seen:
                    answer = current.read()
                    answer['message'] = 'A newer save came from another device; merge it, then save again'
                    return answer, 409
            return VRProfile.save(user.id, version, data).read(), 200

    api.add_resource(_Profile, '/profile')
