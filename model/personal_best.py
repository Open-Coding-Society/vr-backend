# This code was generated using Claude (Anthropic), except best_by_mission(attempts, mission_id),
# which the student wrote.
"""
Personal Best for OCS VR: Jake's AP CSP Create task.

Every finished OCS VR mission is already saved as a TrainingSession (model/training.py). This file
turns one learner's finished sessions into a list of attempts, and the student's own procedure,
best_by_mission(attempts, mission_id) below, works out that learner's personal best on one mission.

No new table: Personal Best only reads training_sessions, so backups and migration need nothing new.
"""
from model import vr_missions
from model.training import COMPLETED, TrainingSession, iso, played_when


def attempts_for(user_id):
    """Every finished mission run of one learner, oldest first by when it was played (a run played
    offline can arrive after a newer one), as a list of dicts:

        {"mission": "build_computer.install_ram", "score": 85, "duration_s": 120,
         "tries": 2, "finished_at": "2026-12-09T18:30:00Z"}
    """
    sessions = TrainingSession.query.filter_by(user_id=user_id, status=COMPLETED).all()
    sessions.sort(key=lambda s: (played_when(s) or s.started_at, s.id))  # a run from an old backup may have no end
    return [{
        'mission': s.module,
        'score': s.score,
        'duration_s': s.duration_s,
        'tries': s.attempts,
        'finished_at': iso(played_when(s)),
    } for s in sessions]


def missions_for(user_id):
    """The missions one learner has finished at least once, sorted by name: the choices for the
    mission menu on the page."""
    return sorted({attempt['mission'] for attempt in attempts_for(user_id)})


def finished_state(attempts, mission_id):
    """Whether these attempts have a finished run of one lesson, for a page that asks "did they finish it?":

        {"title": the lesson's title, or None when the game has no such lesson,
         "finished": bool, "first_finished_at": "2026-12-09T18:30:00Z" or None}
    """
    runs = [attempt for attempt in attempts if attempt['mission'] == mission_id]
    return {
        'title': vr_missions.title_of(mission_id),
        'finished': bool(runs),
        'first_finished_at': next((run['finished_at'] for run in runs if run['finished_at']), None),
    }


def best_by_mission(attempts, mission_id):
    """The learner's personal best on one mission. The student wrote this procedure.

    attempts is a list of dicts, oldest first, as attempts_for gives it. Each has the keys
    mission, score (0 to 100), duration_s (seconds), tries and finished_at. The list holds every
    mission's runs, so most of them are not for mission_id.

    Return a dict:
        {"mission": mission_id,
         "runs": int,               how many attempts are for mission_id
         "best_score": int or None, the highest score on mission_id
         "fastest_s": int or None,  the shortest duration_s on mission_id
         "improvement": int}        best_score minus the score of the first run on mission_id

    The rules:
    - Only attempts whose mission equals mission_id count. Skip every other one.
    - With no runs on mission_id: runs is 0, best_score and fastest_s are None, improvement is 0.
    - The first run is the earliest one for mission_id (the list is oldest first).
    """
    count = 0
    best_score = None
    fastest_s = None
    first_score = None

    for attempt in attempts:
        if attempt["mission"] != mission_id:
            continue

        count += 1

        if first_score is None:
            first_score = attempt["score"]

        if best_score is None or attempt["score"] > best_score:
            best_score = attempt["score"]

        if fastest_s is None or attempt["duration_s"] < fastest_s:
            fastest_s = attempt["duration_s"]

    if count == 0:
        improvement = 0
    else:
        improvement = best_score - first_score

    return {
        "mission": mission_id,
        "runs": count,
        "best_score": best_score,
        "fastest_s": fastest_s,
        "improvement": improvement
    }
