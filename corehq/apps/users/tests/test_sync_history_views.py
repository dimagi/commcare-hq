import base64
from contextlib import contextmanager
from datetime import datetime, timedelta

from django.http import QueryDict
from django.test import TestCase
from django.urls import resolve, reverse

import pytest

from casexml.apps.phone.models import SyncLogSQL

from corehq import privileges
from corehq.apps.domain.shortcuts import create_domain
from corehq.apps.users.models import (
    CommCareUser,
    HQApiKey,
    HqPermissions,
    LastSync,
    UserRole,
    WebUser,
)
from corehq.apps.users.views.sync_history import (
    MAX_USER_IDS,
    UserError,
    parse_params,
)
from corehq.util.test_utils import flag_enabled, privilege_enabled

DOMAIN = 'sync-history-view-test'
USERNAME = 'sync-api-user@example.com'
PASSWORD = '************'
APP_ID = 'deliver-app'
FULL_PERMISSIONS = {'view_commcare_users': True, 'access_api': True}


@pytest.mark.parametrize('slash', ['/', ''])
def test_url_is_not_shadowed_by_the_user_resource(slash):
    match = resolve(f'/a/{DOMAIN}/api/user-sync-history/v1{slash}')
    assert match.url_name == 'user_sync_history'


@pytest.mark.parametrize(
    'query, expected',
    [
        ('user_id=a', (['a'], None, None)),
        ('user_id=a&user_id=b&user_id=a', (['a', 'b'], None, None)),
        (
            'user_id=a&since=2026-12-01T06:00:00Z&app_id=x',
            (['a'], datetime(2026, 12, 1, 6), 'x'),
        ),
        (
            'user_id=a&since=2026-12-01T08:00:00%2B02:00',
            (['a'], datetime(2026, 12, 1, 6), None),
        ),
        ('user_id=a&since=2026-12-01', (['a'], datetime(2026, 12, 1), None)),
        ('user_id=a&since=&app_id=', (['a'], None, None)),
    ],
)
def test_parse_params(query, expected):
    assert parse_params(QueryDict(query)) == expected


@pytest.mark.parametrize(
    'query',
    [
        '',
        'user_id=',
        '&'.join(f'user_id={i}' for i in range(MAX_USER_IDS + 1)),
        'user_id=a&since=yesterday',
        'user_id=a&since=2026-13-01',
        'user_id=a&since=0001-01-01T00:00:00%2B01:00',
    ],
)
def test_parse_params_errors(query):
    with pytest.raises(UserError):
        parse_params(QueryDict(query))


class SyncHistoryApiTestBase(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.domain = create_domain(DOMAIN)
        cls.addClassCleanup(cls.domain.delete)
        cls.worker = CommCareUser.create(
            DOMAIN, f'worker@{DOMAIN}.commcarehq.org', PASSWORD, None, None
        )
        cls.addClassCleanup(cls.worker.delete, DOMAIN, deleted_by=None)

    @contextmanager
    def logged_in(self, permissions=None, key_role=None):
        role = UserRole.create(
            DOMAIN,
            'sync-history-role',
            permissions=HqPermissions(**(permissions or FULL_PERMISSIONS)),
        )
        user = WebUser.create(
            DOMAIN, USERNAME, PASSWORD, None, None, role_id=role.get_id
        )
        api_key = HQApiKey.objects.create(
            user=user.get_django_user(),
            name='sync-history-test-key',
            domain=DOMAIN if key_role else '',
            role_id=key_role.get_id if key_role else '',
        )
        self.client.defaults['HTTP_AUTHORIZATION'] = (
            f'ApiKey {USERNAME}:{api_key.plaintext_key}'
        )
        try:
            yield user
        finally:
            del self.client.defaults['HTTP_AUTHORIZATION']
            user.delete(DOMAIN, deleted_by=None)
            role.delete()

    def get(self, **params):
        params.setdefault('user_id', self.worker.user_id)
        return self.client.get(
            reverse('user_sync_history', args=[DOMAIN]), params
        )


@flag_enabled('API_THROTTLE_WHITELIST')
@flag_enabled('COMMCARE_CONNECT')
@privilege_enabled(privileges.API_ACCESS)
class TestSyncHistoryApi(SyncHistoryApiTestBase):
    def tearDown(self):
        SyncLogSQL.objects.all().delete()
        super().tearDown()

    def test_returns_sync_dates(self):
        since = datetime.utcnow() - timedelta(days=1)
        SyncLogSQL.objects.bulk_create(
            [
                SyncLogSQL(
                    domain=DOMAIN,
                    user_id=self.worker.user_id,
                    app_id=APP_ID,
                    date=date,
                    doc={},
                )
                for date in (
                    since - timedelta(hours=1),
                    since + timedelta(hours=1),
                    since + timedelta(hours=2),
                )
            ]
        )
        with self.logged_in():
            response = self.get(
                user_id=[self.worker.user_id, 'unknown-user'],
                since=since.isoformat() + 'Z',
                app_id=APP_ID,
            )

        assert response.status_code == 200
        assert response.json() == {
            'users': [
                {
                    'user_id': self.worker.user_id,
                    'first_sync': (since + timedelta(hours=1)).strftime(
                        '%Y-%m-%dT%H:%M:%S.%fZ'
                    ),
                    'last_sync': (since + timedelta(hours=2)).strftime(
                        '%Y-%m-%dT%H:%M:%S.%fZ'
                    ),
                    'commcare_version': None,
                }
            ]
        }

    def test_reads_last_sync_and_commcare_version_from_user(self):
        worker = CommCareUser.create(
            DOMAIN,
            f'synced-long-ago@{DOMAIN}.commcarehq.org',
            PASSWORD,
            None,
            None,
        )
        self.addCleanup(worker.delete, DOMAIN, deleted_by=None)
        worker.reporting_metadata.last_sync_for_user = LastSync(
            app_id=APP_ID, sync_date=datetime(2026, 9, 1, 8, 30)
        )
        worker.update_device_id_last_used('phone-1', commcare_version='2.53.1')
        worker.save()
        with self.logged_in():
            response = self.get(user_id=worker.user_id, since='2026-12-01')
        assert response.json() == {
            'users': [
                {
                    'user_id': worker.user_id,
                    'first_sync': None,
                    'last_sync': '2026-09-01T08:30:00.000000Z',
                    'commcare_version': '2.53.1',
                }
            ]
        }

    def test_rejects_basic_auth(self):
        credentials = base64.b64encode(
            f'{USERNAME}:{PASSWORD}'.encode()
        ).decode()
        with self.logged_in():
            response = self.client.get(
                reverse('user_sync_history', args=[DOMAIN]),
                {'user_id': self.worker.user_id},
                HTTP_AUTHORIZATION=f'Basic {credentials}',
            )
        assert response.status_code == 401

    def test_bad_params_are_400(self):
        with self.logged_in():
            response = self.get(since='not-a-date')
        assert response.status_code == 400
        assert 'error' in response.json()

    def test_only_get_is_allowed(self):
        # The test client skips CSRF; a real POST gets the CSRF 403 first
        with self.logged_in():
            response = self.client.post(
                reverse('user_sync_history', args=[DOMAIN])
            )
        assert response.status_code == 405

    def test_requires_authentication(self):
        assert self.get().status_code == 401

    def test_requires_view_commcare_users(self):
        with self.logged_in(
            {'view_commcare_users': False, 'access_api': True}
        ):
            assert self.get().status_code == 403

    def test_requires_access_api(self):
        with self.logged_in(
            {'view_commcare_users': True, 'access_api': False}
        ):
            assert self.get().status_code == 403

    def test_rejects_key_scoped_to_location_restricted_role(self):
        key_role = UserRole.create(
            DOMAIN,
            'location-restricted-key-role',
            permissions=HqPermissions(
                **FULL_PERMISSIONS, access_all_locations=False
            ),
        )
        self.addCleanup(key_role.delete)
        with self.logged_in(key_role=key_role):
            assert self.get().status_code == 403

    def test_allows_key_scoped_to_unrestricted_role(self):
        key_role = UserRole.create(
            DOMAIN,
            'unrestricted-key-role',
            permissions=HqPermissions(**FULL_PERMISSIONS),
        )
        self.addCleanup(key_role.delete)
        with self.logged_in(key_role=key_role):
            assert self.get().status_code == 200

    def test_rejects_location_restricted_user(self):
        with self.logged_in(
            FULL_PERMISSIONS | {'access_all_locations': False}
        ):
            assert self.get().status_code == 403


@flag_enabled('API_THROTTLE_WHITELIST')
@flag_enabled('COMMCARE_CONNECT')
class TestSyncHistoryApiWithoutPrivilege(SyncHistoryApiTestBase):
    def test_requires_api_access_privilege(self):
        with self.logged_in():
            response = self.get()
        assert response.status_code == 403
        assert response['Content-Type'] == 'application/json'


@flag_enabled('API_THROTTLE_WHITELIST')
@privilege_enabled(privileges.API_ACCESS)
class TestSyncHistoryApiWithoutToggle(SyncHistoryApiTestBase):
    def test_is_not_found(self):
        with self.logged_in():
            assert self.get().status_code == 404
