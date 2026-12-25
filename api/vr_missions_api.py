# This code was generated using Claude (Anthropic).
"""
The VR game's missions, for the website:

- GET /api/vr/missions   every mission a teacher can assign: {missions: [{id, title, description, module,
                         module_title, chapter, topic, difficulty}]}, in the game's own order

Any signed-in account may read it. The list is made from the game (scripts/make_vr_missions.py).
scripts/verify/verify_vr_missions.py checks it.
"""
from flask import Blueprint
from flask_restful import Api, Resource

from api.authorize import token_required
from model.vr_missions import get_missions

vr_missions_api = Blueprint('vr_missions_api', __name__, url_prefix='/api/vr')
api = Api(vr_missions_api)


class VRMissionsAPI:

    class _Missions(Resource):
        @token_required()
        def get(self):
            return {'missions': get_missions()}, 200

    api.add_resource(_Missions, '/missions')
