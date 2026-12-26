"""
Admin panel API: what Flask's User Management page (/users/table2) works out while it draws itself,
for the admin panel on the OCS VR website, which signs in with /api/authenticate.

- GET  /api/admin/accounts                       the accounts the caller may see, what the caller may do to
                                                 each one, the roles they may give, and the Guest Window
- POST /api/admin/accounts/<uid>/reset-password  Admin only: set the default password

As on the Flask page, a Teacher or Admin sees every account and anyone else sees only their own. The
panel's other buttons use routes that were already here: /api/user/<uid>/role, /verify and /deactivate,
DELETE /api/user, /api/guest/window and /api/guest/disable. Each of those checks the caller again, so
the actions listed here only decide which buttons to show.

Somebody who signs in with an OCS account (api/ocs_identity.py) can't use any of those buttons. A teacher gets the list to pick
students from, and only what that needs: {uid, ocs_uid, name, role, active, sections}, without emails.

Manual requests are in api/admin_panel.http; scripts/verify/verify_admin_panel.py checks every rule here.
"""
from flask import Blueprint, current_app, g, request
from flask_restful import Api, Resource
from sqlalchemy.orm import joinedload

from api import ocs_identity
from api.authorize import token_required
from model import account_types, guest_window, ocs_link
from model.user import User

admin_panel_api = Blueprint('admin_panel_api', __name__, url_prefix='/api/admin/accounts')
api = Api(admin_panel_api)


def allowed_actions(account, actor):
    """What actor may do to account, by the same rules as the buttons in templates/u2table.html."""
    staff = actor.is_staff()
    due = staff and account.verification_due
    return {
        'change_role': staff and account.role_editable_by(actor),
        'verify': due,
        'verify_prompt_days': account.verification_prompt_days if due else None,
        'deactivate': (staff and account.active and account.id != actor.id
                       and account.deactivation_blocker(actor) is None),
        'delete': actor.is_admin() and account.deletion_blocker(actor) is None,
        'reset_password': actor.is_admin(),
    }


def account_row(account, actor):
    return {
        'id': account.id,
        'uid': account.uid,
        'name': account.name,
        'email': account.email,
        'role': account.role,
        'active': account.active,
        'verification_state': account.verification_state,
        'pfp': account.pfp,
        'sections': [section.abbreviation for section in account.sections],
        'actions': allowed_actions(account, actor),
    }


def picker_row(account, ocs_uid):
    """An account in the list an OCS teacher picks students from. A teacher on OCS is shown as one."""
    return {
        'uid': account.uid,
        'ocs_uid': ocs_uid,
        'name': account.name,
        'role': account.role if account.is_staff() or not ocs_link.is_staff(account) else account_types.ocs_role('teacher'),
        'active': account.active,
        'sections': [section.abbreviation for section in account.sections],
    }


class AdminPanelAPI:

    class _Accounts(Resource):
        @token_required()
        def get(self):
            actor = g.current_user
            query = User.query.options(joinedload(User.ocs_link)).order_by(User.id)
            accounts = query.all() if actor.is_staff() else [actor]
            if ocs_identity.opted_in():
                uids = ocs_link.ocs_uids(account.id for account in accounts)
                return {'accounts': [picker_row(account, uids.get(account.id)) for account in accounts],
                        'is_staff': actor.is_staff(), 'is_admin': False, 'role_options': []}
            for account in accounts:
                if account.active and account.expired():
                    account.deactivate()  # a guest whose time has passed is shown as inactive, its record kept
            closes = guest_window.closes_at()
            return {
                'accounts': [account_row(account, actor) for account in accounts],
                'is_staff': actor.is_staff(),
                'is_admin': actor.is_admin(),
                'role_options': list(actor.grantable_roles()) if actor.is_staff() else [],
                'guest_window': {
                    'closes_at': None if closes is None else closes.isoformat() + 'Z',
                    'max_minutes': account_types.window_max_minutes(),
                },
            }

    class _ResetPassword(Resource):
        @token_required(account_types.admin_role())
        def post(self, uid):
            # The sign-in cookie is sent with requests from any website. Another site's form can't send JSON,
            # and its script needs the CORS check's leave to, so this refuses a reset it tries to make.
            if not request.is_json:
                return {'message': 'Send this request as JSON'}, 415
            account = User.query.filter_by(_uid=uid).first()
            if account is None:
                return {'message': f'User {uid} not found'}, 404
            if not account.update({'password': current_app.config['DEFAULT_PASSWORD']}):
                return {'message': 'Password reset failed'}, 500
            current_app.logger.info("AUDIT password of uid=%r reset by uid=%r", uid, g.current_user.uid)
            return {'message': 'Password reset successfully'}

    api.add_resource(_Accounts, '')
    api.add_resource(_ResetPassword, '/<string:uid>/reset-password')
