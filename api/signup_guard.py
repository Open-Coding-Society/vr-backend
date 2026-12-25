"""Keeps sign-up from answering with somebody else's account.

POST /api/user is open to everyone, and for a user ID that is taken it answers with the account that has it. This
answers 409 first, and says nothing about that account.

An Admin's bulk sign-up (POST /api/users) makes its accounts by calling POST /api/user inside the server, and gives
sections to people who already have an account. Those calls go through: they are known by a variable that is set only
while the bulk request itself runs, which nothing in a request from outside can set.
"""
from contextvars import ContextVar
from functools import wraps

from flask import request

from model import account_types
from model.user import User

SIGN_UP, BULK_SIGN_UP = "/api/user", "/api/users"
TAKEN = "That user ID is already taken. Log in instead."
_in_bulk = ContextVar("in_bulk_sign_up", default=False)


def refuse_taken_uid():
    """Before a sign-up: 409 when the user ID has an account. Anything else wrong with it is the route's to answer."""
    if request.method != "POST" or request.url_rule is None or request.url_rule.rule != SIGN_UP or _in_bulk.get():
        return None
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return None
    uid, kind = body.get("uid"), body.get("accountType")
    # An open sign-up (a guest's) has its own answers in the route, which show nothing about the account either:
    # that the Guest Window is closed, or to log in to come back.
    if (kind is None or isinstance(kind, str)) and not account_types.needs_github_check(account_types.get(kind)):
        return None
    # The database compares, as it does when it refuses a second account with the same ID.
    if isinstance(uid, str) and User.query.filter_by(_uid=uid).first() is not None:
        return {"message": TAKEN}, 409
    return None


def _marked_as_bulk(view):
    @wraps(view)
    def run(*args, **kwargs):
        token = _in_bulk.set(True)
        try:
            return view(*args, **kwargs)
        finally:
            _in_bulk.reset(token)
    return run


def init_app(app):
    """Put the check before every sign-up. Call it once the routes are registered."""
    app.before_request(refuse_taken_uid)
    for endpoint in {rule.endpoint for rule in app.url_map.iter_rules() if rule.rule == BULK_SIGN_UP}:
        app.view_functions[endpoint] = _marked_as_bulk(app.view_functions[endpoint])
