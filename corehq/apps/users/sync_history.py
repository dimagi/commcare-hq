"""
Mobile worker sync dates for the user sync history API.

Web Apps, app preview and "login as" restores are not counted. Sync
records are not a full history: ``delete_synclogs`` removes a device's
older records when a form is submitted, and ``prune_synclogs`` drops
records after about 56 days. So ``first_sync`` can be later than the
real first sync, never earlier.
"""

from datetime import timezone

from django.db.models import F, Max, Min, Q

from casexml.apps.phone.models import SyncLogSQL
from dimagi.utils.couch.database import iter_docs
from dimagi.utils.couch.undo import DELETED_SUFFIX
from dimagi.utils.parsing import string_to_utc_datetime

from corehq.apps.cloudcare import CLOUDCARE_DEVICE_ID
from corehq.apps.reports.util import (
    get_commcare_version_and_date_from_last_usage,
)
from corehq.apps.users.models import CommCareUser


def get_mobile_worker_docs(domain, user_ids):
    return {
        doc['_id']: doc
        for doc in iter_docs(CommCareUser.get_db(), list(user_ids))
        if _is_mobile_worker_of(doc, domain)
    }


def _is_mobile_worker_of(doc, domain):
    return (
        doc.get('doc_type') == 'CommCareUser'
        and not doc.get('base_doc', '').endswith(DELETED_SUFFIX)
        and doc.get('domain') == domain
    )


def get_sync_dates(domain, user_ids, since=None, app_id=None):
    """Return ``{user_id: (first_sync, last_sync)}`` in naive UTC.

    ``first_sync`` is the earliest counted sync at or after ``since``, or
    ``None``. ``last_sync`` ignores ``since``. Users with no counted sync
    are left out.
    """
    counted = (
        SyncLogSQL.objects.filter(domain=domain, user_id__in=list(user_ids))
        .exclude(is_formplayer=True)
        .exclude(device_id=CLOUDCARE_DEVICE_ID)
        .filter(
            Q(request_user_id__isnull=True) | Q(request_user_id=F('user_id'))
        )
    )
    if app_id:
        counted = counted.filter(app_id=app_id)
    aggregates = {'last': Max('date')}
    if since is not None:
        aggregates['first'] = Min(
            'date', filter=Q(date__gte=to_naive_utc(since))
        )
    rows = counted.values('user_id').annotate(**aggregates).order_by()
    return {row['user_id']: (row.get('first'), row['last']) for row in rows}


def get_last_sync(user_doc, last_sync_record, app_id=None):
    """The latest sync record, else the user's reporting metadata.

    The metadata also counts Web Apps and "login as" restores, can lag,
    and may use the device's clock.
    """
    if last_sync_record is not None:
        return last_sync_record
    metadata = user_doc.get('reporting_metadata') or {}
    if app_id:
        last_sync = next(
            (
                sync
                for sync in metadata.get('last_syncs') or []
                if sync.get('app_id') == app_id
            ),
            None,
        )
    else:
        last_sync = metadata.get('last_sync_for_user')
    if last_sync and last_sync.get('sync_date'):
        return string_to_utc_datetime(last_sync['sync_date'])
    return None


def get_commcare_version(user_doc):
    """The CommCare version the worker last used, as HQ's reports show it:
    from their last form submission, else their last used device."""
    metadata = user_doc.get('reporting_metadata') or {}
    version, _ = get_commcare_version_and_date_from_last_usage(
        metadata.get('last_submission_for_user'), user_doc.get('last_device')
    )
    return version


def to_naive_utc(value):
    """Convert to naive UTC, as sync dates are stored. Naive values are
    taken to be UTC already."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)
