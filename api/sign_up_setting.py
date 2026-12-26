"""Whether people can make an OCS VR account themselves: VR_SIGN_UP in the server's environment.

  open     (the default) anybody can sign up, and change their own user ID
  closed   people come in with their OCS account, so public sign-up and changing one's own user ID answer 403

Staff can still make accounts when it is closed (POST /api/user/admin-create, and POST /api/users for an Admin), and an
Admin can still change somebody's user ID. Any other value stops the app at startup.

POST /api/users makes each account by calling POST /api/user from inside the server. That call is let through because
it runs inside an Admin's request, which the server itself keeps track of: nothing in a request can say so.
"""
import os
from contextvars import ContextVar
from functools import wraps

from flask import current_app, request

from api.authorize import identify

OPEN, CLOSED = 'open', 'closed'
MESSAGE = 'OCS VR uses your OCS account. Sign in with that.'
SIGN_UPS = (('POST', '/api/user'), ('POST', '/api/user/guest'))
BULK = '/api/users'

# True while the route that makes many accounts is running, for this request only
_making_many = ContextVar('making_many_accounts', default=False)


def _closed():
    return {'message': MESSAGE}, 403


def check_sign_up():
    """Before every request: refuse what only an open sign-up allows."""
    if current_app.config['VR_SIGN_UP'] == OPEN or request.url_rule is None:
        return None
    asked = (request.method, request.url_rule.rule)
    if asked in SIGN_UPS and not _making_many.get():
        return _closed()
    if asked == ('PUT', '/api/user'):
        body = request.get_json(silent=True)  # read the way the route does; what isn't an object is refused there
        uid = body.get('uid') if isinstance(body, dict) else None
        user, _ = identify()
        # An Admin's uid says whose account to change, and the route never makes it a new one.
        if uid and user is not None and not user.is_admin() and uid != user.uid:
            return _closed()
    return None


def _marked(view):
    @wraps(view)
    def run(*args, **kwargs):
        mark = _making_many.set(True)
        try:
            return view(*args, **kwargs)
        finally:
            _making_many.reset(mark)
    return run


def init_app(app):
    """Read the setting and put the check before every request. Call it after the routes are registered."""
    setting = os.environ.get('VR_SIGN_UP', OPEN)
    if setting not in (OPEN, CLOSED):
        raise RuntimeError(f'VR_SIGN_UP is {setting!r}. Set it to "open" or "closed", or leave it out for "open".')
    app.config['VR_SIGN_UP'] = setting
    app.before_request(check_sign_up)
    for rule in list(app.url_map.iter_rules()):
        if rule.rule == BULK:
            app.view_functions[rule.endpoint] = _marked(app.view_functions[rule.endpoint])
