# This code was generated using Claude (Anthropic).
"""
The VR game's missions (vr-game), for everything here that names one: assignments, results and the
website's lists. The list is data, model/dataconfigs/vr_missions.json, made from the game's own files
by scripts/make_vr_missions.py, so a mission's id and title are written down in one place.

    get_missions()          every mission, in the game's order
    find(mission_id)        one mission's dict, or None
    is_mission(mission_id)  whether the game has it
    title_of(mission_id)    its title, or None

A mission: {id, title, description, module, module_title, chapter, topic, difficulty}. `id` is what the
game sends as `module` to /api/sessions/start and /complete, e.g. build_network.switch. `chapter` is
irl or cloud, or '' for one that is in Free Play only.
"""
import json
import os

from model.training import MODULE_MAX, MODULE_PATTERN

MISSIONS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'dataconfigs', 'vr_missions.json')
FIELDS = ('id', 'title', 'description', 'module', 'module_title', 'chapter', 'topic', 'difficulty')


def _check(data):
    """Stops the app at startup when the list can't be right, naming what is wrong."""
    missions = data.get('missions') if isinstance(data, dict) else None
    if not isinstance(missions, list) or not missions:
        raise ValueError('vr_missions.json: missions must be a list with at least one mission')
    seen = set()
    for at, mission in enumerate(missions):
        if not isinstance(mission, dict):
            raise ValueError(f'vr_missions.json: missions[{at}] must be an object')
        for field in FIELDS:
            if not isinstance(mission.get(field), str):
                raise ValueError(f'vr_missions.json: missions[{at}].{field} must be text')
        mission_id = mission['id']
        if len(mission_id) > MODULE_MAX or not MODULE_PATTERN.fullmatch(mission_id):
            raise ValueError(f'vr_missions.json: {mission_id!r} is not a mission id such as build_network.switch')
        if mission_id in seen:
            raise ValueError(f'vr_missions.json: {mission_id} is there twice')
        if not mission_id.startswith(mission['module'] + '.'):
            raise ValueError(f"vr_missions.json: {mission_id} doesn't start with its module, {mission['module']}")
        if not mission['title'].strip():
            raise ValueError(f'vr_missions.json: {mission_id} has no title')
        seen.add(mission_id)
    return missions


with open(MISSIONS_FILE, encoding='utf-8') as _fh:
    _missions = _check(json.load(_fh))
_by_id = {mission['id']: mission for mission in _missions}


def get_missions():
    """Every mission, in the game's order. A fresh copy, so a caller can't change the list."""
    return [dict(mission) for mission in _missions]


def find(mission_id):
    mission = _by_id.get(mission_id) if isinstance(mission_id, str) else None
    return dict(mission) if mission else None


def is_mission(mission_id):
    return find(mission_id) is not None


def title_of(mission_id):
    mission = find(mission_id)
    return mission['title'] if mission else None
