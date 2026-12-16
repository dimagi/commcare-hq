import inspect
from unittest.mock import Mock, patch

import pytest

from django.core import mail
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from corehq.apps.accounting.models import Subscription
from corehq.apps.domain.models import Domain
from corehq.apps.domain.shortcuts import create_domain
from corehq.apps.domain.tests.test_views import BaseAutocompleteTest
from corehq.apps.hqwebapp.models import Alert
from corehq.apps.hqwebapp.views import (
    SolutionsFeatureRequestView,
    _is_new_app_version_available,
    _login,
    _two_factor_needed,
    retrieve_download,
    set_language,
)
from corehq.apps.sso.tests.generator import create_request_session
from corehq.apps.users.dbaccessors import delete_all_users
from corehq.apps.users.models import CommCareUser, WebUser


class TestEmailAuthenticationFormAutocomplete(BaseAutocompleteTest):

    def test_autocomplete_enabled(self):
        self.verify(True, reverse("login"), "auth-username")

    def test_autocomplete_disabled(self):
        self.verify(False, reverse("login"), "auth-username")


class TestBugReport(TestCase):
    domain = 'test-bug-report'

    @classmethod
    def setUpClass(cls):
        super(TestBugReport, cls).setUpClass()
        delete_all_users()
        cls.project = create_domain(cls.domain)
        cls.web_user = WebUser.create(
            cls.domain,
            'bug-dude',
            password='***',
            created_by=None,
            created_via=None,
        )
        cls.web_user.is_superuser = True
        cls.web_user.save()
        cls.commcare_user = CommCareUser.create(
            cls.domain,
            'bug-kid',
            password='***',
            created_by=None,
            created_via=None,
        )
        cls.url = reverse("bug_report")

    @classmethod
    def tearDownClass(cls):
        delete_all_users()
        cls.project.delete()
        super(TestBugReport, cls).tearDownClass()

    def _default_payload(self, username):
        return {
            'subject': 'Bug',
            'username': username,
            'domain': self.domain,
            'url': 'www.bugs.com',
            'message': 'CommCare is broken, help!',
            'app_id': '',
            'cc': '',
            'email': '',
            '500traceback': '',
            'sentry_event_id': '',
        }

    def _post_bug_report(self, payload):
        return self.client.post(
            self.url,
            payload,
            HTTP_USER_AGENT='firefox',
        )

    def test_basic_bug_submit(self):
        self.client.login(username=self.web_user.username, password='***')

        payload = self._default_payload(self.web_user.username)

        response = self._post_bug_report(payload)
        self.assertEqual(response.status_code, 200)

    def test_project_description_web_user(self):
        self.client.login(username=self.web_user.username, password='***')

        payload = self._default_payload(self.web_user.username)
        payload.update({
            'project_description': 'Great NGO, Just Great',
        })

        domain_object = Domain.get_by_name(self.domain)
        self.assertIsNone(domain_object.project_description)

        response = self._post_bug_report(payload)
        self.assertEqual(response.status_code, 200)
        domain_object = Domain.get_by_name(self.domain)
        self.assertEqual(domain_object.project_description, 'Great NGO, Just Great')

        # Don't update if they've made it blank
        payload.update({
            'project_description': '',
        })
        response = self._post_bug_report(payload)
        self.assertEqual(response.status_code, 200)
        domain_object = Domain.get_by_name(self.domain)
        self.assertEqual(domain_object.project_description, 'Great NGO, Just Great')

    def test_project_description_commcare_user(self):
        self.client.login(username=self.commcare_user.username, password='***')

        payload = self._default_payload(self.commcare_user.username)
        payload.update({
            'project_description': 'Great NGO, Just Great',
        })

        domain_object = Domain.get_by_name(self.domain)
        self.assertIsNone(domain_object.project_description)

        response = self._post_bug_report(payload)
        self.assertEqual(response.status_code, 200)
        domain_object = Domain.get_by_name(self.domain)

        # Shouldn't be able to update description as commcare user
        self.assertIsNone(domain_object.project_description)


class TestMaintenanceAlertsView(TestCase):
    domain = 'maintenance-domain'

    @classmethod
    def setUpClass(cls):
        super(TestMaintenanceAlertsView, cls).setUpClass()
        cls.project = create_domain(cls.domain)
        cls.addClassCleanup(cls.project.delete)

        cls.user = WebUser.create(
            cls.domain,
            'maintenance-user',
            password='***',
            created_by=None,
            created_via=None
        )
        cls.user.is_superuser = True
        cls.user.save()
        cls.addClassCleanup(cls.user.delete, cls.domain, deleted_by=None)

    def _alert_with_timezone(self):
        self.client.login(username=self.user.username, password='***')
        params = {
            'alert_text': "Maintenance alert",
            'start_time': '2002-11-12T09:00:00',
            'end_time': '2002-11-12T17:00:00',
            'timezone': 'US/Eastern'
        }
        self.client.post(reverse('create_alert'), params)
        return Alert.objects.latest('created')

    def test_create_alert(self):
        self.client.login(username=self.user.username, password='***')
        self.assertEqual(Alert.objects.count(), 0)

        self.client.post(reverse('create_alert'), {'alert_text': "Maintenance alert"})
        alert = Alert.objects.first()

        self.assertEqual(alert.text, 'Maintenance alert')
        self.assertIsNone(alert.domains)

    def test_create_converts_to_utc(self):
        alert = self._alert_with_timezone()

        # saves UTC-adjusted to database
        self.assertEqual(alert.start_time.isoformat(), '2002-11-12T14:00:00')
        self.assertEqual(alert.end_time.isoformat(), '2002-11-12T22:00:00')

    def test_view_converts_from_utc(self):
        self._alert_with_timezone()
        response = self.client.get(reverse('alerts'))
        alert = response.context['alerts'][0]

        # displays timezone-adjusted to user
        self.assertEqual(alert['start_time'], 'Nov 12, 2002 09:00 EST')
        self.assertEqual(alert['end_time'], 'Nov 12, 2002 17:00 EST')

    def test_post_commands(self):
        self.client.login(username=self.user.username, password='***')
        self.client.post(reverse('create_alert'), {'alert_text': "Maintenance alert"})
        alert = Alert.objects.latest('created')
        self.assertFalse(alert.active)

        self.client.post(reverse('alerts'), {'command': 'activate', 'alert_id': alert.id})
        alert = Alert.objects.get(id=alert.id)
        self.assertTrue(alert.active)

        self.client.post(reverse('alerts'), {'command': 'deactivate', 'alert_id': alert.id})
        alert = Alert.objects.get(id=alert.id)
        self.assertFalse(alert.active)

    def test_view_access_to_global_alerts_only(self):
        global_alert = Alert.objects.create(text='Test!', domains=['test1', 'test2'])
        self.addCleanup(global_alert.delete)

        domain_alert = Alert.objects.create(created_by_domain='dummy_domain')
        self.addCleanup(domain_alert.delete)
        assert domain_alert.pk

        self.client.login(username=self.user.username, password='***')
        response = self.client.get(reverse('alerts'))

        self.assertListEqual(
            response.context['alerts'],
            [{
                'active': False,
                'created': str(global_alert.created),
                'created_by_user': None,
                'domains': 'test1, test2',
                'end_time': None,
                'expired': None,
                'html': 'Test!',
                'id': global_alert.id,
                'start_time': None

            }]
        )

    def test_update_restricted_to_global_alerts(self):
        domain_alert = Alert.objects.create(created_by_domain='dummy_domain')
        self.addCleanup(domain_alert.delete)

        self.client.login(username=self.user.username, password='***')
        with self.assertRaisesMessage(Alert.DoesNotExist,
                                      'Alert matching query does not exist'):
            self.client.post(reverse('alerts'), {'command': 'activate', 'alert_id': domain_alert.id})


class TestSolutionsFeatureRequestView(TestCase):
    domain = 'test-feature-request'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.domain_obj = create_domain(cls.domain)
        cls.web_user = WebUser.create(
            cls.domain,
            'feature-admin',
            password='123',
            created_by=None,
            created_via=None,
        )
        cls.staff_web_user = WebUser.create(
            cls.domain,
            'staff@dimagi.com',
            password='123',
            created_by=None,
            created_via=None,
            is_staff=True,
        )
        cls.url = reverse(SolutionsFeatureRequestView.urlname)

    @classmethod
    def tearDownClass(cls):
        cls.web_user.delete(cls.domain, deleted_by=None)
        cls.domain_obj.delete()
        super().tearDownClass()

    def _default_payload(self, username):
        return {
            'subject': 'Feature Request',
            'username': username,
            'domain': self.domain,
            'url': 'www.features.com',
            'message': 'Improve CommCare!',
            'app_id': '',
            'cc': '',
            'email': '',
            '500traceback': '',
            'sentry_event_id': '',
        }

    def _post_request(self, payload, is_dimagi_env):
        with patch('corehq.apps.hqwebapp.views.settings.IS_DIMAGI_ENVIRONMENT', is_dimagi_env):
            return self.client.post(
                self.url,
                payload,
                HTTP_USER_AGENT='firefox'
            )

    def test_non_staff_email_submission(self):
        self.client.login(username=self.web_user.username, password='123')
        payload = self._default_payload(self.web_user.username)
        response = self._post_request(payload, True)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(mail.outbox), 0)

    def test_non_dimagi_env_submission(self):
        self.client.login(username=self.web_user.username, password='123')
        payload = self._default_payload(self.staff_web_user.username)
        response = self._post_request(payload, False)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(mail.outbox), 0)

    def test_email_submission(self):
        self.client.login(username=self.staff_web_user.username, password='123')
        payload = self._default_payload(self.staff_web_user.username)
        response = self._post_request(payload, True)
        self.assertEqual(response.status_code, 200)

        self.assertEqual(len(mail.outbox), 1)
        test_mail = mail.outbox[0]

        self.assertEqual(test_mail.to, ['solutions-feedback@dimagi.com'])
        expected_subject = f"{payload['subject']} ({self.domain})"
        self.assertEqual(test_mail.subject, expected_subject)
        software_plan = Subscription.get_subscribed_plan_by_domain(self.domain)
        expected_body = (
            "username: staff@dimagi.com\n"
            + "full name: \n"
            + "domain: test-feature-request\n"
            + "url: www.features.com\n"
            + "recipients: \n"
            + f"software plan: {software_plan}\n"
            + "Message:\n\n"
            + "Improve CommCare!\n"
        )
        self.assertEqual(test_mail.body, expected_body)


class TestSetLanguage(SimpleTestCase):

    def test_sets_valid_lang_code(self):
        request = RequestFactory().post(
            reverse('set_language'),
            data={'language': 'es'}
        )
        response = set_language(request)
        assert 'django_language' in response.cookies
        assert response.cookies['django_language'].value == 'es'

    def test_does_not_set_invalid_lang_code(self):
        request = RequestFactory().post(
            reverse('set_language'),
            data={'language': 'xxx'}
        )
        response = set_language(request)
        assert 'django_language' not in response.cookies

    def test_redirect_to_http_referer_if_allowed(self):
        referer_url = RequestFactory().get(reverse('homepage')).build_absolute_uri()
        request = RequestFactory().post(
            reverse('set_language'),
            HTTP_REFERER=referer_url
        )
        response = set_language(request)
        assert response.status_code == 302
        assert response['Location'] == referer_url

    def test_no_redirect_if_referer_disallowed(self):
        request = RequestFactory().post(
            reverse('set_language'),
            HTTP_REFERER='http://bad.url/'
        )
        response = set_language(request)
        assert response.status_code == 204



@pytest.mark.parametrize('domain, next_url, expected', [
    (None, '/a/test-domain/reports/', '/a/test-domain/reports/'),
    (None, 'https://example.com/', 'homepage'),
    (None, '//example.com/', 'homepage'),
    (None, None, 'homepage'),
    ('test-domain', '/a/test-domain/reports/', '/a/test-domain/reports/'),
    ('test-domain', 'https://example.com/', 'domain_homepage'),
    ('test-domain', None, 'domain_homepage'),
])
def test_login_redirects_authenticated_user(domain, next_url, expected):
    params = {'next': next_url} if next_url is not None else {}
    request = RequestFactory().get('/accounts/login/', params)
    request.user = Mock(is_authenticated=True)
    response = _login(request, domain, None)
    if not expected.startswith('/'):
        expected = reverse(expected, args=[domain] if domain else [])
    assert response.status_code == 302
    assert response['Location'] == expected


@pytest.mark.parametrize('next_url, expected', [
    ('/a/test-domain/data/export/', '/a/test-domain/data/export/'),
    ('https://example.com/', None),
    ('javascript:alert(1)', None),
    (None, None),
])
def test_retrieve_download_next_url(next_url, expected):
    params = {'next': next_url} if next_url is not None else {}
    request = RequestFactory().get('/a/test-domain/retreive_download/abc/', params)
    view = inspect.unwrap(retrieve_download)
    with patch('corehq.apps.hqwebapp.views.soil_views') as soil_views:
        view(request, 'test-domain', 'abc')
    extra_context = soil_views.retrieve_download.call_args.kwargs['extra_context']
    if expected is None:
        expected = reverse('my_project_settings', args=['test-domain'])
    assert extra_context['next_url'] == expected


@pytest.mark.parametrize('selected_app_id, copy_of, latest_build_id, flag_enabled_for, expected', [
    ('old-build', 'app-id', 'new-build', [], True),
    ('new-build', 'app-id', 'new-build', [], False),
    ('app-id', None, 'new-build', [], False),
    ('old-build', 'app-id', None, [], False),
    ('old-build', 'app-id', 'new-build', ['test-domain'], False),
    ('old-build', 'app-id', 'new-build', ['user@example.com'], False),
])
def test_is_new_app_version_available(selected_app_id, copy_of, latest_build_id, flag_enabled_for, expected):
    with (
        patch('corehq.apps.hqwebapp.views.CLOUDCARE_LATEST_BUILD') as flag,
        patch('corehq.apps.hqwebapp.views.get_app_cached', return_value={'copy_of': copy_of}),
        patch('corehq.apps.hqwebapp.views.get_latest_released_build_id', return_value=latest_build_id),
    ):
        flag.enabled.side_effect = lambda item: item in flag_enabled_for
        result = _is_new_app_version_available('test-domain', selected_app_id, 'user@example.com')
    assert result is expected


@pytest.mark.parametrize('domain_2fa, user_2fa_disabled, is_superuser, is_verified, sso, expected', [
    (False, False, False, False, None, False), # No 2fa on domain
    (True, False, False, False, None, True), # 2fa enabled
    (True, False, False, True, None, False), # 2fa already supplied
    (True, True, False, False, None, False), # 2fa disabled for user
    (True, False, False, False, 'saml', False), # sso via saml
    (True, False, False, False, 'oidc', False), # sso via oidc
    (False, False, True, False, None, True), # 2fa even for su, ff on
    (False, False, True, False, 'saml', False), # su with sso
])
@override_settings(REQUIRE_TWO_FACTOR_FOR_SUPERUSERS=True)
def test_two_factor_needed(domain_2fa, user_2fa_disabled, is_superuser, is_verified, sso, expected):
    request = RequestFactory().get('/a/test-domain/')
    create_request_session(request, use_saml_sso=sso == 'saml', use_oidc_sso=sso == 'oidc')
    request.couch_user = Mock(two_factor_disabled=user_2fa_disabled, is_superuser=is_superuser)
    request.user = Mock(is_verified=Mock(return_value=is_verified))
    domain_obj = Domain(name='test-domain', two_factor_auth=domain_2fa)
    with patch('corehq.apps.hqwebapp.views.Domain.get_by_name', return_value=domain_obj):
        assert bool(_two_factor_needed('test-domain', request)) is expected


def test_two_factor_needed_without_domain():
    request = RequestFactory().get('/a/missing/')
    with patch('corehq.apps.hqwebapp.views.Domain.get_by_name', return_value=None):
        assert not _two_factor_needed('missing', request)
