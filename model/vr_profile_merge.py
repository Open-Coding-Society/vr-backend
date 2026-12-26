"""
Two saves of one learner made into one, for scripts/ocs_accounts.py: what somebody played on the account OCS made for
them goes into their old account here.

merge(kept, other, now) takes the game's saves (vr_profiles.data as an object) and changes neither. It follows the
game's own merge() (vr-game scripts/save/cloud_sync.gd), so a save comes out the same on the server and on a headset:

    results        every one from both sides: the best score, the fastest time, and the last score of the later run
    Story          every step done on either side. The place on the roadmap is the newer save's
    Open World     the desk that was changed last
    activity       the days, lab notes and endings of both
    settings       the newer save's, but what belongs to a device (DEVICE_SETTINGS) stays the kept account's
    resets         the later one. It takes away what the other side did before it, and nothing else does

A part that is missing or broken counts as empty. Merging the result with the same save again changes only updated_at.
"""
import json
import math
from datetime import date, datetime, timedelta, timezone

DEVICE_SETTINGS = ('desk_anchor', 'sound', 'volume', 'vibration')
DAYS_MAX = 400
FINALE = 'finale_'  # what an ending in activity.seen starts with
HIGHEST = ('best_score', 'attempts', 'hints', 'completions')


def _object(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _text(value):
    return value if isinstance(value, str) else ''


def _number(value):
    """A whole number, or 0 for anything that isn't one."""
    good = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return int(value) if good else 0


def _time(value):
    """A stamp the game wrote, or '' for anything else: a broken reset must not take results away."""
    try:
        return value if isinstance(value, str) and 'T' in value and datetime.fromisoformat(value.replace('Z', '+00:00')) else ''
    except ValueError:
        return ''


def _stamp(moment):
    return moment.isoformat(timespec='milliseconds') + 'Z'


def _stamp_after(last, now):
    """now as the game writes it, or a moment after last when a device's clock was ahead."""
    if _stamp(now) > last:
        return _stamp(now)
    moment = datetime.fromisoformat(last.replace('Z', '+00:00'))
    if moment.tzinfo:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    try:
        # Stamps are compared as text, where ...:05Z comes after ...:05.001Z. Then the next second.
        soon = _stamp(moment + timedelta(milliseconds=1))
        return soon if soon > last else _stamp(moment.replace(microsecond=0) + timedelta(seconds=1))
    except OverflowError:
        return _stamp(now)


def updated_at(save):
    """When the game last wrote this save, or '' when it doesn't say."""
    return _time(_object(save).get('updated_at'))


def other_is_newer(kept, other):
    return updated_at(other) > updated_at(kept)


def _read(save):
    """A copy of the save. The first version of the game had one result for each mission, in tasks."""
    save = json.loads(json.dumps(_object(save)))
    if isinstance(save.get('tasks'), dict) and 'free_play' not in save:
        save['free_play'] = save.pop('tasks')
        save['schema_version'] = max(2, _number(save.get('schema_version')))
    return save


def _reset(save, mode):
    return _time(_object(save.get('reset_at')).get(mode))


def _results_since(results, reset):
    return {mission: result for mission, result in results.items() if _text(result.get('completed_at')) > reset}


def _results(value):
    return {mission: result for mission, result in _object(value).items() if isinstance(result, dict)}


def _chapter(value):
    chapter = _object(value)
    return {**chapter, 'current': _text(chapter.get('current')), 'results': _results(chapter.get('results')),
            'completed': [step for step in _list(chapter.get('completed')) if isinstance(step, str)]}


def _after_resets(save, resets):
    """(free_play, story, activity) of one side, without what a reset it hadn't heard of takes away."""
    free_play = _results(save.get('free_play'))
    story = {name: _chapter(chapter) for name, chapter in _object(save.get('story')).items()}
    activity = dict(_object(save.get('activity')))
    if _reset(save, 'free_play') != resets.get('free_play', ''):
        free_play = _results_since(free_play, resets['free_play'])
    if _reset(save, 'story') != resets.get('story', ''):
        lost = False
        for chapter in story.values():
            chapter['results'] = _results_since(chapter['results'], resets['story'])
            left = [step for step in chapter['completed'] if step in chapter['results']]
            lost = lost or len(left) < len(chapter['completed'])
            chapter['completed'] = left
            if not left:
                chapter['current'] = ''
        if lost:
            activity['seen'] = [entry for entry in _list(activity.get('seen')) if not str(entry).startswith(FINALE)]
    return free_play, story, activity


def _merge_results(older, newer):
    """Every mission either side has. newer is the newer save's, which decides when both ran at the same time."""
    out = {**older, **newer}
    for mission in older.keys() & newer.keys():
        a, b = older[mission], newer[mission]
        first, last = (b, a) if _text(a.get('completed_at')) > _text(b.get('completed_at')) else (a, b)
        times = [time for time in (_number(a.get('best_time_s')), _number(b.get('best_time_s'))) if time > 0]
        out[mission] = {
            **first, **last,
            **{field: max(_number(a.get(field)), _number(b.get(field))) for field in HIGHEST},
            'best_time_s': min(times, default=0),
            'last_score': _number(last.get('last_score')),
            'completed_at': _text(last.get('completed_at')),
        }
    return out


def _is_day(entry):
    try:
        return len(entry) == 10 and entry[7] == '-' and date.fromisoformat(entry) is not None
    except ValueError:
        return False


def _tidy(name, entries):
    """Each entry once, sorted. The game's own lists hold only text, and days only dates."""
    if name in ('days', 'notes', 'seen'):
        entries = [entry for entry in entries if isinstance(entry, str) and entry and (name != 'days' or _is_day(entry))]
    once = {entry if isinstance(entry, str) else json.dumps(entry, sort_keys=True): entry for entry in entries}
    tidied = [once[key] for key in sorted(once)]
    return tidied[-DAYS_MAX:] if name == 'days' else tidied


def _merge_activity(kept, other):
    out = {**other, **kept}
    for name in out:
        if isinstance(kept.get(name), list) or isinstance(other.get(name), list):
            out[name] = _tidy(name, _list(kept.get(name)) + _list(other.get(name)))
    return out


def _merge_settings(kept, older, newer):
    settings = newer.get('settings') if isinstance(newer.get('settings'), dict) else _object(older.get('settings'))
    own = _object(kept.get('settings'))
    return {**{key: value for key, value in settings.items() if key not in DEVICE_SETTINGS},
            **{key: own[key] for key in DEVICE_SETTINGS if key in own}}


def _last_desk(older, newer):
    """The whole desk that was changed last. Without a time on either, the newer save's, but never an empty one over a
    real one."""
    a, b = _object(older.get('open_world')), _object(newer.get('open_world'))
    if not a or not b:
        return a or b
    if _text(a.get('saved_at')) != _text(b.get('saved_at')):
        return a if _text(a.get('saved_at')) > _text(b.get('saved_at')) else b
    return a if not _text(b.get('saved_at')) and not b.get('layout') and a.get('layout') else b


def merge(kept, other, now):
    """The save of both. kept is the one of the account that stays, and now is the time, in UTC without tzinfo."""
    kept, other = _read(kept), _read(other)
    older, newer = (kept, other) if other_is_newer(kept, other) else (other, kept)

    modes = [*_object(kept.get('reset_at')), *_object(other.get('reset_at'))]
    resets = {mode: max(_reset(kept, mode), _reset(other, mode)) for mode in modes}
    resets = {mode: at for mode, at in resets.items() if at}
    sides = {id(save): _after_resets(save, resets) for save in (kept, other)}
    (old_free_play, old_story, _), (new_free_play, new_story, _) = sides[id(older)], sides[id(newer)]

    story = {}
    for name in [*sides[id(kept)][1], *sides[id(other)][1]]:
        a, b = old_story.get(name, _chapter(None)), new_story.get(name, _chapter(None))
        steps = [*sides[id(kept)][1].get(name, {}).get('completed', []), *sides[id(other)][1].get(name, {}).get('completed', [])]
        story[name] = {**a, **b, 'current': b['current'] or a['current'], 'completed': list(dict.fromkeys(steps)),
                       'results': _merge_results(a['results'], b['results'])}
    return {
        **other, **kept,  # a newer game may keep more in a save than this knows about
        'schema_version': max(_number(kept.get('schema_version')), _number(other.get('schema_version')), 1),
        'learner_uid': kept.get('learner_uid'),
        'updated_at': _stamp_after(max(updated_at(kept), updated_at(other)), now),
        'free_play': _merge_results(old_free_play, new_free_play),
        'story': story,
        'open_world': _last_desk(older, newer),
        'reset_at': resets,
        'activity': _merge_activity(sides[id(kept)][2], sides[id(other)][2]),
        'settings': _merge_settings(kept, older, newer),
    }
