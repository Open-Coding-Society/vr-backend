# This code was generated using Claude (Anthropic).
"""
Route Finder API for OCS VR (a student's AP CSP Create task, vr-backend #4).

Sign in with /api/authenticate, then:

- GET    /api/route/networks          the example networks: devices (with positions) and links
- POST   /api/route/find              find a route with find_route, save the search and return it
- GET    /api/route                   the signed-in user's saved searches, newest first
- DELETE /api/route/<search_id>       delete one of your own searches

The owner is always the signed-in account. Guest accounts are refused before the route runs
(their allowed_requests list in model/dataconfigs/account_types.json does not include these).
Manual requests are in api/route.http; scripts/verify_route.py checks every rule here.
"""
from flask import Blueprint, g
from flask_restful import Api, Resource

from api.authorize import token_required
from api.request_body import json_object
from model import route
from model.route import RouteSearch

route_api = Blueprint('route_api', __name__, url_prefix='/api/route')
api = Api(route_api)


def _read_search(body):
    """(network, start, goal, broken ids, None), or (None, None, None, None, why the body is not usable)."""
    network = route.get_network(body.get('network')) if isinstance(body.get('network'), str) else None
    if network is None:
        return None, None, None, None, 'network is required and must be the id of one of the example networks'
    devices = {device['id'] for device in network['devices']}
    start, goal = body.get('start'), body.get('goal')
    if not isinstance(start, str) or start not in devices:
        return None, None, None, None, f'start must be a device in the {network["id"]} network'
    if not isinstance(goal, str) or goal not in devices:
        return None, None, None, None, f'goal must be a device in the {network["id"]} network'
    broken = body.get('broken', [])
    link_ids = {link['id'] for link in network['links']}
    if not isinstance(broken, list) or not all(isinstance(b, str) and b in link_ids for b in broken):
        return None, None, None, None, f'broken must be a list of link ids in the {network["id"]} network'
    return network, start, goal, sorted(set(broken)), None


class RouteAPI:

    class _Networks(Resource):
        @token_required()
        def get(self):
            """Every example network."""
            return {'networks': route.get_networks()}, 200

    class _Find(Resource):
        @token_required()
        def post(self):
            """Find and save a route. Body: {network, start, goal, broken: [link ids]}."""
            body = json_object()
            network, start, goal, broken, error = _read_search(body)
            if error:
                return {'message': error}, 400

            links = route.links_for(network, broken)
            try:
                found = find_route(links, start, goal)
            except NotImplementedError:
                return {'message': 'find_route is not written yet'}, 501
            # Only a list of device ids is saved, whatever the procedure returned.
            found = [str(device) for device in found] if isinstance(found, list) else []
            search = RouteSearch(g.current_user.id, network['id'], start, goal, broken, found).create()
            return search.read(), 201

    class _Searches(Resource):
        @token_required()
        def get(self):
            """The signed-in user's searches, newest first."""
            searches = RouteSearch.query.filter_by(user_id=g.current_user.id).order_by(
                RouteSearch.created_at.desc(), RouteSearch.id.desc()).all()
            return [search.read() for search in searches], 200

    class _Search(Resource):
        @token_required()
        def delete(self, search_id):
            """Delete one of your own searches."""
            search = RouteSearch.query.get(search_id)
            if search is None:
                return {'message': 'No search with that id'}, 404
            if search.user_id != g.current_user.id:
                return {'message': 'You can only delete your own searches'}, 403
            search.delete()
            return {'message': 'Search deleted'}, 200

    api.add_resource(_Networks, '/networks')
    api.add_resource(_Find, '/find')
    api.add_resource(_Searches, '')
    api.add_resource(_Search, '/<int:search_id>')


# The student's procedure, looked up here so a test can swap model.route.find_route and this one.
find_route = route.find_route
