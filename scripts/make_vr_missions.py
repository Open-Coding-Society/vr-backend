#!/usr/bin/env python3
"""Make model/dataconfigs/vr_missions.json, the list of the VR game's missions, out of the game itself.

The game (Open-Coding-Society/vr-game) is the one source: its data/modules.json has every mission's
id, title and topic, and its data/story.json says which chapter each one is in. Run this again when
the game gets, loses or renames a mission, and commit the file it writes.

Usage:  python scripts/make_vr_missions.py <path to a vr-game checkout>        (from the flask repo root)
Exit:   0 written (or already the same), 1 the game's files can't be used.
"""
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, 'model', 'dataconfigs', 'vr_missions.json')


def read_game(game):
    """The game's missions as this backend keeps them, in the game's own order."""
    with open(os.path.join(game, 'data', 'modules.json'), encoding='utf-8') as fh:
        modules = json.load(fh)['modules']
    with open(os.path.join(game, 'data', 'story.json'), encoding='utf-8') as fh:
        chapters = json.load(fh)['chapters']
    chapter_of = {task['mission']: chapter['id']
                  for chapter in chapters for act in chapter.get('acts', [])
                  for task in act['tasks'] if task.get('mission')}
    missions = []
    for module in modules:
        for mission in module['missions']:
            mission_id = f"{module['id']}.{mission['id']}"
            missions.append({
                'id': mission_id,
                'title': mission['title'],
                'description': mission.get('description', ''),
                'module': module['id'],
                'module_title': module['title'],
                # '' = in Free Play only (the Build Challenges)
                'chapter': chapter_of.get(mission_id, ''),
                'topic': mission.get('topic', ''),
                'difficulty': mission.get('difficulty', ''),
            })
    return missions


def game_commit(game):
    try:
        return subprocess.run(['git', '-C', game, 'log', '-1', '--format=%h', '--', 'data/modules.json', 'data/story.json'],
                              capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ''


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        return 1
    try:
        missions = read_game(sys.argv[1])
    except (OSError, ValueError, KeyError) as why:
        print(f"Can't read the game's missions in {sys.argv[1]}: {why!r}")
        return 1
    data = {'_comment': "Made by scripts/make_vr_missions.py from the game's data/modules.json and data/story.json. "
                        "Don't edit it here: change the game, then run the script.",
            'game_commit': game_commit(sys.argv[1]), 'missions': missions}
    with open(OUT, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write('\n')
    print(f"{len(missions)} missions written to {os.path.relpath(OUT, REPO)}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
