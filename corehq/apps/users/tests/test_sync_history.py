from datetime import datetime, timedelta, timezone

from django.test import TestCase

import pytest
from unmagic import use

from casexml.apps.phone.models import SyncLogSQL

from corehq.apps.cloudcare import CLOUDCARE_DEVICE_ID
from corehq.apps.domain.shortcuts import create_domain
from corehq.apps.users.models import CommCareUser, WebUser
from corehq.apps.users.sync_history import (
    get_commcare_version,
    get_last_sync,
    get_mobile_worker_docs,
    get_sync_dates,
)

DOMAIN = 'sync-history-test'
OTHER_DOMAIN = 'sync-history-other'
APP_ID = 'deliver-app'
OTHER_APP_ID = 'learn-app'
USER = 'user-a'
OTHER_USER = 'user-b'

NOW = datetime(2026, 12, 1, 12, 0)
BEFORE = NOW - timedelta(days=2)
AFTER = NOW + timedelta(hours=1)
LATER = NOW + timedelta(days=1)


def make_synclog(date, user_id=USER, domain=DOMAIN, app_id=APP_ID, **kwargs):
    return SyncLogSQL(
        domain=domain,
        user_id=user_id,
        app_id=app_id,
        date=date,
        doc={},
        **kwargs,
    )


def save_synclogs(*synclogs):
    SyncLogSQL.objects.bulk_create(synclogs)


@pytest.mark.parametrize(
    'dates, since, expected',
    [
        pytest.param(
            [BEFORE, LATER, NOW, AFTER],
            NOW,
            (NOW, LATER),
            id='first sync is earliest at or after since',
        ),
        pytest.param(
            [BEFORE, AFTER], None, (None, AFTER), id='no since, no first sync'
        ),
        pytest.param([BEFORE], NOW, (None, BEFORE), id='no sync after since'),
        pytest.param(
            # 12:00 UTC is 14:00 at +02:00, so the 11:30 UTC sync is before it
            [NOW - timedelta(minutes=30), AFTER],
            datetime(2026, 12, 1, 14, 0, tzinfo=timezone(timedelta(hours=2))),
            (AFTER, AFTER),
            id='timezone-aware since is converted to UTC',
        ),
    ],
)
@use('db')
def test_first_and_last_sync(dates, since, expected):
    save_synclogs(*(make_synclog(date) for date in dates))
    assert get_sync_dates(DOMAIN, [USER], since=since) == {USER: expected}


@use('db')
def test_app_id_filters_both_dates():
    save_synclogs(
        make_synclog(AFTER, app_id=APP_ID),
        make_synclog(NOW, app_id=OTHER_APP_ID),
        make_synclog(LATER, app_id=OTHER_APP_ID),
    )
    assert get_sync_dates(DOMAIN, [USER], since=NOW, app_id=APP_ID) == {
        USER: (AFTER, AFTER)
    }


@use('db')
def test_users_are_independent():
    save_synclogs(
        make_synclog(AFTER, user_id=USER),
        make_synclog(BEFORE, user_id=OTHER_USER),
        make_synclog(LATER, user_id=OTHER_USER),
    )
    assert get_sync_dates(DOMAIN, [USER, OTHER_USER], since=NOW) == {
        USER: (AFTER, AFTER),
        OTHER_USER: (LATER, LATER),
    }


@pytest.mark.parametrize(
    'fields',
    [
        pytest.param({'domain': OTHER_DOMAIN}, id='other domain'),
        pytest.param({'user_id': OTHER_USER}, id='user not asked for'),
        pytest.param({'is_formplayer': True}, id='formplayer'),
        pytest.param(
            {'device_id': CLOUDCARE_DEVICE_ID}, id='cloudcare device'
        ),
        pytest.param({'request_user_id': 'supervisor'}, id='login as'),
    ],
)
@use('db')
def test_not_counted(fields):
    save_synclogs(make_synclog(AFTER, **fields))
    assert get_sync_dates(DOMAIN, [USER], since=NOW) == {}


@pytest.mark.parametrize(
    'fields',
    [
        pytest.param(
            {
                'is_formplayer': False,
                'device_id': 'phone-1',
                'request_user_id': USER,
            },
            id='phone restore',
        ),
        pytest.param(
            {
                'is_formplayer': None,
                'device_id': None,
                'request_user_id': None,
            },
            id='unset fields',
        ),
        pytest.param({'had_state_error': True}, id='state error later found'),
    ],
)
@use('db')
def test_counted(fields):
    save_synclogs(make_synclog(AFTER, **fields))
    assert get_sync_dates(DOMAIN, [USER], since=NOW) == {USER: (AFTER, AFTER)}


class TestGetMobileWorkerDocs(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for name in (DOMAIN, OTHER_DOMAIN):
            domain = create_domain(name)
            cls.addClassCleanup(domain.delete)
        cls.worker = cls._mobile_worker(DOMAIN, 'worker')
        cls.other_domain_worker = cls._mobile_worker(
            OTHER_DOMAIN, 'other-worker'
        )
        cls.deleted_worker = cls._mobile_worker(DOMAIN, 'deleted-worker')
        cls.deleted_worker.retire(DOMAIN, deleted_by=None)
        cls.web_user = WebUser.create(
            DOMAIN, 'web@example.com', 'password', None, None
        )
        cls.addClassCleanup(cls.web_user.delete, DOMAIN, deleted_by=None)

    @classmethod
    def _mobile_worker(cls, domain, name):
        user = CommCareUser.create(
            domain, f'{name}@{domain}.commcarehq.org', 'password', None, None
        )
        cls.addClassCleanup(user.delete, domain, deleted_by=None)
        return user

    def test_only_mobile_workers_of_the_domain(self):
        user_ids = [
            self.worker.user_id,
            self.other_domain_worker.user_id,
            self.deleted_worker.user_id,
            self.web_user.user_id,
            'no-such-user',
        ]
        assert list(get_mobile_worker_docs(DOMAIN, user_ids)) == [
            self.worker.user_id
        ]


def _metadata(last_sync_for_user=None, last_syncs=()):
    return {
        'reporting_metadata': {
            'last_sync_for_user': last_sync_for_user,
            'last_syncs': list(last_syncs),
        }
    }


def _sync(app_id, date):
    return {
        'app_id': app_id,
        'sync_date': date.strftime('%Y-%m-%dT%H:%M:%S.%fZ'),
    }


@pytest.mark.parametrize(
    'user_doc, record, app_id, expected',
    [
        pytest.param(
            _metadata(_sync(APP_ID, LATER), [_sync(APP_ID, LATER)]),
            NOW,
            APP_ID,
            NOW,
            id='record wins over metadata',
        ),
        pytest.param(
            _metadata(
                _sync(OTHER_APP_ID, LATER),
                [_sync(APP_ID, NOW), _sync(OTHER_APP_ID, LATER)],
            ),
            None,
            APP_ID,
            NOW,
            id='app sync from metadata',
        ),
        pytest.param(
            _metadata(
                _sync(OTHER_APP_ID, LATER), [_sync(OTHER_APP_ID, LATER)]
            ),
            None,
            APP_ID,
            None,
            id='no metadata for the app',
        ),
        pytest.param(
            _metadata(_sync(OTHER_APP_ID, LATER), [_sync(APP_ID, NOW)]),
            None,
            None,
            LATER,
            id='latest sync from metadata without app',
        ),
        pytest.param(_metadata(), None, None, None, id='empty metadata'),
        pytest.param({}, None, APP_ID, None, id='no metadata'),
    ],
)
def test_get_last_sync(user_doc, record, app_id, expected):
    assert get_last_sync(user_doc, record, app_id=app_id) == expected


def _user_with_versions(submission_version=None, device_version=None):
    return {
        'reporting_metadata': {
            'last_submission_for_user': {
                'commcare_version': submission_version
            }
        },
        'last_device': {'commcare_version': device_version},
    }


@pytest.mark.parametrize(
    'user_doc, expected',
    [
        pytest.param(
            _user_with_versions('2.53.1', '2.52.0'),
            '2.53.1',
            id='last submission wins',
        ),
        pytest.param(
            _user_with_versions(None, '2.52.0'),
            '2.52.0',
            id='falls back to last device',
        ),
        pytest.param(_user_with_versions(), None, id='no versions'),
        pytest.param({}, None, id='no metadata'),
    ],
)
def test_get_commcare_version(user_doc, expected):
    assert get_commcare_version(user_doc) == expected
