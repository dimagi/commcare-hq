"""User sync history API. See ``docs/api/user-sync-history.rst``."""

from datetime import datetime

from django.http import JsonResponse
from django.views.decorators.http import require_GET

from dimagi.utils.parsing import json_format_datetime

from corehq import privileges, toggles
from corehq.apps.accounting.decorators import requires_privilege_json_response
from corehq.apps.api.decorators import api_throttle
from corehq.apps.domain.decorators import api_key_auth_header_only
from corehq.apps.users.decorators import require_api_permission
from corehq.apps.users.models import HqPermissions
from corehq.apps.users.sync_history import (
    get_last_sync,
    get_mobile_worker_docs,
    get_sync_dates,
    to_naive_utc,
)

MAX_USER_IDS = 100


class UserError(Exception):
    pass


@require_GET
@api_key_auth_header_only
@toggles.COMMCARE_CONNECT.required_decorator(plain_message='Not found')
@require_api_permission(HqPermissions.view_commcare_users)
@requires_privilege_json_response(privileges.API_ACCESS)
@api_throttle
def user_sync_history(request, domain):
    if not can_access_all_locations(request, domain):
        return JsonResponse(
            {
                'error': 'This API is not available to location-restricted users'
            },
            status=403,
        )
    try:
        user_ids, since, app_id = parse_params(request.GET)
    except UserError as e:
        return JsonResponse({'error': str(e)}, status=400)
    return JsonResponse(
        {'users': get_user_sync_history(domain, user_ids, since, app_id)}
    )


def can_access_all_locations(request, domain):
    # LocationAccessMiddleware runs before API key auth, and a key's
    # role can be narrower than its user's
    if not request.couch_user.has_permission(domain, 'access_all_locations'):
        return False
    api_key = getattr(request, 'api_key', None)
    if api_key and api_key.role:
        return api_key.role.permissions.access_all_locations
    return True


def parse_params(params):
    user_ids = list(
        dict.fromkeys(uid for uid in params.getlist('user_id') if uid)
    )
    if not user_ids:
        raise UserError("At least one 'user_id' is required")
    if len(user_ids) > MAX_USER_IDS:
        raise UserError(f"At most {MAX_USER_IDS} 'user_id' values are allowed")
    since = params.get('since') or None
    if since is not None:
        try:
            since = to_naive_utc(datetime.fromisoformat(since))
        except (ValueError, OverflowError):
            raise UserError("'since' must be an ISO 8601 date or datetime")
    app_id = params.get('app_id') or None
    return user_ids, since, app_id


def get_user_sync_history(domain, user_ids, since=None, app_id=None):
    user_docs = get_mobile_worker_docs(domain, user_ids)
    sync_dates = get_sync_dates(
        domain, user_docs.keys(), since=since, app_id=app_id
    )
    users = []
    for user_id in user_ids:
        if user_id not in user_docs:
            continue
        first_sync, last_sync_record = sync_dates.get(user_id, (None, None))
        last_sync = get_last_sync(
            user_docs[user_id], last_sync_record, app_id=app_id
        )
        users.append(
            {
                'user_id': user_id,
                'first_sync': _format(first_sync),
                'last_sync': _format(last_sync),
            }
        )
    return users


def _format(value):
    return json_format_datetime(value) if value is not None else None
