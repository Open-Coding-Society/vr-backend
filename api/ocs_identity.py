"""Who is asking, when a request says it comes with an OCS account.

Everybody in class has an account on the OCS server already, so OCS VR takes that one. A request opts in:

  * a browser sends the header  X-OCS-Account: 1  and its OCS login cookie comes along by itself, because OCS sets that
    cookie for all of opencodingsociety.com;
  * the game sends  Authorization: OCS <token>  with the token it got from OCS.

For such a request the OCS person is the only answer. This server's own login, the session and jwt_vr, is never looked at,
so an old login of somebody else on a shared computer can't get in the way. A request that doesn't opt in works as before.

This server can't read an OCS token, so it asks the OCS server (OCS_AUTH_URL) whose it is, sends it nothing but that token,
and keeps a good answer for a minute at most. When the OCS server can't be asked, the answer is 503 and never "not signed in".

model/ocs_link.py says which account here belongs to that person. What they may do comes from OCS on every request:
somebody who is a teacher there is a Teacher here, and nobody is ever an Admin that way.

A page can say who it was opened for:  X-VR-Person: <their user ID here>, percent-encoded. When somebody else has signed in
since, in another tab, the answer is 409 before anything is read or done, so a change can't go out under their name.

Settings (.env):
  OCS_AUTH_URL       the OCS server, https://flask.opencodingsociety.com by default. Must be https, except on this computer
  OCS_VR_TEACHERS    who is a teacher here although OCS doesn't say so: OCS id and user ID, such as 12:mr_m, with commas
                     between. The user ID alone works too, but somebody else could register it. Empty by default
"""
import hashlib
import json
import os
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as TookTooLong
from urllib.parse import unquote, urlsplit

import requests
from flask import current_app, g, request
from sqlalchemy.exc import SQLAlchemyError

from __init__ import db
from model import account_types, permissions
from model.ocs_link import OCS_ID_MAX, TEXT_MAX, OcsPerson, joined_uids, link_for, uid_key
from model.vr_class_people import claim_open_places

DEFAULT_ADDRESS = "https://flask.opencodingsociety.com"
OCS_COOKIE = "jwt_python_flask"  # what OCS calls its login cookie. This server's own has another name
GOOD_FOR_S = 60       # a good answer is kept this long at most, so signing out of OCS ends here within a minute
WAIT_S = 4            # for the OCS server, all together
QUIET_S = 10          # how long it isn't asked again after it couldn't be reached
ANSWER_MAX = 2 * 1024 * 1024
KEPT_MAX = 2000       # people whose answer is kept
SAFE = ("GET", "HEAD", "OPTIONS")
WEBSITE = "https://pages.opencodingsociety.com"
_THIS_COMPUTER = re.compile(r"http://(localhost|127\.0\.0\.1)(:\d{1,5})?")
_TOKEN = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_TOKEN_MAX = 4096

CANT_CHECK = "OCS sign-in can't be checked right now. Try again in a minute."
CANT_SAVE = "OCS VR is too busy right now. Try again in a minute."
NOT_SIGNED_IN = "You aren't signed in to OCS."


class Refused(Exception):
    """This request can't go on. answer is what to send back."""

    def __init__(self, status, message):
        super().__init__(message)
        errors = {401: "Unauthorized", 403: "Forbidden", 503: "Service Unavailable"}
        self.answer = {"message": message, "data": None, "error": errors[status]}, status
        if status == 503:
            self.answer += ({"Retry-After": str(QUIET_S)},)


# ── Asking the OCS server ─────────────────────────────────────────────────────────────────────

class OcsServer:
    """Asks the OCS server whose a token is, and remembers good answers for a short while.

    The answers are kept in this process under a hash of the token, never with the token itself. Several requests with one
    token at the same moment, such as a page that opens, ask once."""

    def __init__(self, address):
        self.url = _checked_address(address) + "/api/id"
        self._good = OrderedDict()  # hash of a token -> (when it was asked, the answer)
        self._bad = {}              # hash of a token -> until when it isn't asked again, after an answer nobody can use
        self._quiet_until = 0.0     # until when nobody is asked, after the server couldn't be reached
        self._lock = threading.Lock()
        self._turns = [threading.Lock() for _ in range(64)]  # one question at a time for the same token
        self._helpers = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ocs-sign-in")

    def person(self, token):
        """What the OCS server says about this token's owner, as a dict, or Refused."""
        if len(token) > _TOKEN_MAX or not _TOKEN.fullmatch(token):
            raise Refused(401, NOT_SIGNED_IN)  # not a token at all, so there is nothing to ask
        key = hashlib.sha256(token.encode()).hexdigest()
        known = self._known(key)
        if known is not None:
            return known
        with self._turns[int(key[:8], 16) % len(self._turns)]:
            known = self._known(key)  # somebody else may just have asked
            return known if known is not None else self._ask(token, key)

    def _known(self, key):
        now = time.monotonic()
        with self._lock:
            asked, answer = self._good.get(key, (None, None))
            if asked is not None and now - asked < GOOD_FOR_S:
                return answer
            self._good.pop(key, None)
            if now < self._quiet_until or now < self._bad.get(key, 0):
                raise Refused(503, CANT_CHECK)
        return None

    def _ask(self, token, key):
        asked = time.monotonic()
        try:
            # In a helper thread, because the time limit of a request starts again with every piece that arrives.
            status, kind, body = self._helpers.submit(self._get, token).result(timeout=WAIT_S)
        except (TookTooLong, requests.RequestException, OSError) as error:
            with self._lock:
                self._quiet_until = time.monotonic() + QUIET_S
            current_app.logger.warning("OCS sign-in: the OCS server can't be reached (%s)", type(error).__name__)
            raise Refused(503, CANT_CHECK) from None
        answer = _read_json(kind, body)
        if status == 401:
            raise Refused(401, NOT_SIGNED_IN)
        if status == 403:
            raise Refused(403, _plain(answer.get("message"), 200) or "Your OCS account can't be used right now.")
        if status != 200 or not _is_person(answer):
            # Only this token waits. A server that does answer doesn't hold anybody up, and one strange token must not
            # lock everybody else out.
            with self._lock:
                now = time.monotonic()
                self._bad = {bad: until for bad, until in self._bad.items() if until > now}
                self._bad[key] = now + QUIET_S
            current_app.logger.warning("OCS sign-in: an answer that can't be used (status %s, %s)", status, kind[:40])
            raise Refused(503, CANT_CHECK)
        # Nothing else of the answer is kept: it has an email, a student id and grades in it.
        answer = {name: answer.get(name) for name in ("id", "uid", "name", "is_teacher", "is_admin", "limited")}
        with self._lock:
            self._good[key] = (asked, answer)
            while len(self._good) > KEPT_MAX:
                self._good.popitem(last=False)
        return answer

    def _get(self, token):
        until = time.monotonic() + WAIT_S
        with requests.Session() as session:
            session.trust_env = False  # no proxy, and no password from a file
            with session.get(self.url, headers={"Cookie": f"{OCS_COOKIE}={token}", "Accept": "application/json"},
                             timeout=WAIT_S, allow_redirects=False, stream=True) as answer:
                body = b""
                for piece in answer.iter_content(65536):
                    body += piece
                    if len(body) > ANSWER_MAX or time.monotonic() > until:
                        return 0, "too long", b""
                return answer.status_code, answer.headers.get("Content-Type", ""), body


def _checked_address(address):
    parts = urlsplit(address)
    is_here = parts.hostname in ("localhost", "127.0.0.1")
    if (not parts.hostname or parts.scheme not in (("http", "https") if is_here else ("https",))
            or parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment):
        raise RuntimeError("OCS_AUTH_URL must be the address of the OCS server and nothing more, such as "
                           f"{DEFAULT_ADDRESS}. It must be https, except on this computer.")
    return f"{parts.scheme}://{parts.netloc}"


def _read_json(kind, body):
    if "json" not in kind.lower():
        return {}
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    return answer if isinstance(answer, dict) else {}


def _plain(text, most):
    """Text without anything invisible in it, at most this long, or an empty text."""
    if not isinstance(text, str):
        return ""
    return "".join(letter for letter in text if unicodedata.category(letter) not in ("Cc", "Cs")).strip()[:most]


def _is_person(answer):
    number, uid = answer.get("id"), answer.get("uid")
    return (isinstance(number, int) and not isinstance(number, bool) and 0 < number <= OCS_ID_MAX
            and isinstance(uid, str) and len(uid) <= TEXT_MAX and _plain(uid, TEXT_MAX) != "")


# ── The request ───────────────────────────────────────────────────────────────────────────────

def _header_token():
    """The token in  Authorization: OCS <token>, or None when the request has no such header."""
    scheme, _, token = request.headers.get("Authorization", "").strip().partition(" ")
    return token.strip() if scheme.lower() == "ocs" else None


def opted_in():
    """Whether this request says it comes with an OCS account."""
    return "X-OCS-Account" in request.headers or _header_token() is not None


def read_teachers(setting):
    """OCS_VR_TEACHERS as a set: (OCS id, user ID) for 12:mr_m, and only the user ID for mr_m."""
    teachers = set()
    for entry in filter(None, (entry.strip() for entry in setting.split(","))):
        number, colon, uid = entry.partition(":")
        teachers.add((int(number), uid_key(uid)) if colon and number.strip().isdecimal() else uid_key(entry))
    return frozenset(teachers)


def _is_listed(answer):
    key = uid_key(answer["uid"])
    return not {key, (answer["id"], key)}.isdisjoint(current_app.config["OCS_VR_TEACHERS"])


def _role(answer):
    """What this person may do here. Never Admin, whatever OCS says."""
    if answer["limited"] is True:
        return account_types.ocs_role("limited")
    if answer["is_teacher"] is True or answer["is_admin"] is True or _is_listed(answer):
        return account_types.ocs_role("teacher")
    return account_types.ocs_role("other")


def identify():
    """(user, None) for the person this opted in request belongs to, or (None, the answer) when there is none."""
    token = _header_token()
    if token is None:
        token = request.cookies.get(OCS_COOKIE, "")
    try:
        if not token:
            raise Refused(401, NOT_SIGNED_IN)
        answer = current_app.extensions["ocs_server"].person(token)
        uid = _plain(answer["uid"], TEXT_MAX)
        person = OcsPerson(answer["id"], uid, _plain(answer["name"], TEXT_MAX) or uid, _role(answer))
        link = link_for(person, claim_open_places)
    except Refused as refused:
        return None, refused.answer
    except SQLAlchemyError as error:
        db.session.rollback()
        current_app.logger.error("OCS sign-in: the account can't be read or made (%s)", type(error).__name__)
        return None, Refused(503, CANT_SAVE).answer
    link.user.ocs_role = person.role  # for this request only: _forget takes it away
    return link.user, None


def refusal(user):
    """The 403 answer for an OCS person whose account here staff have switched off, or None."""
    if user.active:
        return None
    return Refused(403, "Your OCS VR account is switched off. Ask your teacher.").answer


def _is_for_somebody_else():
    """Whether the page that sent this was opened for another person than the one who is signed in now."""
    try:
        expected = unquote(request.headers["X-VR-Person"], errors="strict")
    except UnicodeDecodeError:
        return True
    return expected != request.identified_caller[0].uid


def for_teachers_only():
    """The 403 answer for somebody who isn't a teacher on OCS."""
    return Refused(403, "Only a teacher can do this.").answer


def _origin_is_ours(origin):
    if origin == WEBSITE:
        return True
    return not current_app.config["RUNS_IN_PRODUCTION"] and _THIS_COMPUTER.fullmatch(origin or "") is not None


def _check_request():
    """Before every opted in request, and before anything asks who is signed in."""
    if not opted_in():
        return None
    # Whoever asks Flask-Login gets nobody, so no route can take the session of somebody else for this person.
    g._login_user = current_app.login_manager.anonymous_user()
    if request.method == "OPTIONS" or request.url_rule is None:
        return None
    # The browser adds the cookie to a request from any page, so it has to come from our own website. A browser may leave the
    # Origin out when it only reads from the same server, but never for a change.
    origin = request.headers.get("Origin")
    if _header_token() is None and (request.method not in SAFE or origin is not None) and not _origin_is_ours(origin):
        return Refused(403, "This has to come from the OCS website.").answer
    if "X-VR-Person" in request.headers:
        request.identified_caller = identify()  # where api/authorize.py's identify looks first
        if request.identified_caller[0] is None:
            return request.identified_caller[1]
        if _is_for_somebody_else():
            return {"message": "Somebody else is signed in now.", "changed_person": True}, 409
    method = "GET" if request.method == "HEAD" else request.method
    if permissions.who_may_call(method, request.url_rule.rule) == "session":
        return Refused(403, "This page is for the OCS VR site's own sign-in.").answer
    if permissions.not_with_ocs(method, request.url_rule.rule):
        return Refused(403, "This can't be done with an OCS sign-in, only with an account of the OCS VR site.").answer
    return None


def _add_to_id(response):
    """GET /api/id also says what an OCS person needs to know about their account here."""
    if request.path != "/api/id" or request.method != "GET" or response.status_code != 200 or not opted_in():
        return response
    user = request.identified_caller[0]
    answer = response.get_json()
    answer.update(ocs_uid=user.ocs_link.ocs_uid, uid_taken=user.ocs_link.uid_taken, joined_uids=joined_uids(user))
    response.set_data(json.dumps(answer))
    return response


def _forget(_error=None):
    """After every request: the role from OCS goes, and Flask-Login can look at the session again. A test, or a script, can
    make several requests with the same objects."""
    user, _ = getattr(request, "identified_caller", (None, None))
    if user is not None and getattr(user, "ocs_role", None):
        user.ocs_role = None
    if opted_in():
        g.pop("_login_user", None)


def init_app(app):
    """Must come before api/access.py's init_app: its check has to find nobody else signed in."""
    app.config["OCS_VR_TEACHERS"] = read_teachers(os.environ.get("OCS_VR_TEACHERS", ""))
    app.extensions["ocs_server"] = OcsServer(os.environ.get("OCS_AUTH_URL") or DEFAULT_ADDRESS)
    app.before_request(_check_request)
    app.after_request(_add_to_id)
    app.teardown_request(_forget)
