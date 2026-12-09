# This code was generated using Claude (Anthropic).
"""
Personal Best API for OCS VR (Jake's AP CSP Create task).

Sign in with /api/authenticate, then:

- GET /api/personalbest/missions        the missions you have finished, for the page's menu
- GET /api/personalbest/<mission_id>    your personal best on one mission, from best_by_mission

The learner is always the signed-in account. Guest accounts are refused before the route runs
(their allowed_requests list in model/dataconfigs/account_types.json does not include these).
Manual requests are in api/personal_best.http; scripts/verify_personal_best.py checks every rule.
"""
from flask import Blueprint, g
from flask_restful import Api, Resource

from api.authorize import token_required
from model import personal_best, training

personal_best_api = Blueprint('personal_best_api', __name__, url_prefix='/api/personalbest')
api = Api(personal_best_api)


class PersonalBestAPI:

    class _Missions(Resource):
        @token_required()
        def get(self):
            """The missions the signed-in learner has finished, sorted by name."""
            return {'missions': personal_best.missions_for(g.current_user.id)}, 200

    class _Best(Resource):
        @token_required()
        def get(self, mission_id):
            """The signed-in learner's personal best on one mission."""
            if len(mission_id) > training.MODULE_MAX or not training.MODULE_PATTERN.match(mission_id):
                return {'message': 'mission must be lower case words joined by dots, such as '
                                   'build_computer.identify_components'}, 400
            attempts = personal_best.attempts_for(g.current_user.id)
            try:
                result = best_by_mission(attempts, mission_id)
            except NotImplementedError:
                return {'message': 'best_by_mission is not written yet'}, 501
            return result, 200

    api.add_resource(_Missions, '/missions')
    api.add_resource(_Best, '/<string:mission_id>')


# The name is looked up here at call time so a test can swap model.personal_best.best_by_mission and this one.
best_by_mission = personal_best.best_by_mission
