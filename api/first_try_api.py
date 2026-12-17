# This code was generated using Claude (Anthropic).
"""
First-try predictor for OCS VR (the "Introduction to Machine Learning" homework).

Will a learner finish a mission on the first attempt? The PyTorch model is in model/first_try.py.

- POST /api/first-try/predict   body {"missions_done": int, "steps": int}
                                -> {"chance": 0..1, "first_try": bool, "meaning": text}; a bad body is a 400
- GET  /api/first-try/stats     train and test accuracy, rows in each, and that the data is practice data
- GET  /first-try               the page visitors use

All three are public: there is no account data in or out. PyTorch is imported on the first request, not
when the server starts, so a server without torch still runs everything else and these answer 503.
Manual requests are in api/first_try.http; scripts/verify_first_try.py checks every rule here.
"""
import math

from flask import Blueprint, jsonify, render_template

from api.request_body import json_object

first_try_api = Blueprint('first_try_api', __name__)

# Accepted inputs. Checked here, before PyTorch is needed.
MISSIONS_DONE_RANGE = (0, 100)
STEPS_RANGE = (1, 50)

UNAVAILABLE = 'The prediction model is not available on this server (PyTorch is not installed).'


def _model():
    """The trained model, or None when PyTorch is missing."""
    try:
        from model.first_try import get_model
    except ImportError:
        return None
    return get_model()


def _whole_number(body, name, low, high):
    """(value, None), or (None, why it is not usable). Booleans and fractions are refused."""
    value = body.get(name)
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value != int(value)):
        return None, f'{name} is required and must be a whole number from {low} to {high}'
    value = int(value)
    if not low <= value <= high:
        return None, f'{name} must be from {low} to {high}'
    return value, None


def meaning(chance, first_try):
    if first_try:
        return (f'About a {round(chance * 100)}% chance of a first try. '
                'This learner will likely finish the mission without help.')
    return (f'About a {round(chance * 100)}% chance of a first try. '
            'Offer this learner the hints before the mission starts.')


@first_try_api.route('/api/first-try/predict', methods=['POST'])
def predict():
    body = json_object()
    missions_done, error = _whole_number(body, 'missions_done', *MISSIONS_DONE_RANGE)
    if error is None:
        steps, error = _whole_number(body, 'steps', *STEPS_RANGE)
    if error:
        return jsonify({'message': error}), 400
    model = _model()
    if model is None:
        return jsonify({'message': UNAVAILABLE}), 503
    chance, first_try = model.predict(missions_done, steps)
    return jsonify({
        'missions_done': missions_done,
        'steps': steps,
        'chance': round(chance, 3),
        'first_try': bool(first_try),
        'meaning': meaning(chance, first_try),
    }), 200


@first_try_api.route('/api/first-try/stats', methods=['GET'])
def stats():
    model = _model()
    if model is None:
        return jsonify({'message': UNAVAILABLE}), 503
    return jsonify(model.stats()), 200


@first_try_api.route('/first-try', methods=['GET'])
def page():
    return render_template('first_try.html')
