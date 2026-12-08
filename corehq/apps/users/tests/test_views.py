import json
import re
from copy import deepcopy
from datetime import datetime
from io import BytesIO
from unittest.mock import Mock, patch

from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.http import Http404, HttpResponseRedirect
from django.test import Client, TestCase
from django.test.client import RequestFactory
from django.urls import reverse

from openpyxl import Workbook

from corehq import privileges
from corehq.apps.accounting.models import SoftwarePlanEdition
from corehq.apps.accounting.tests.utils import DomainSubscriptionMixin
from corehq.apps.accounting.utils import domain_has_privilege
from corehq.apps.domain.shortcuts import create_domain
from corehq.apps.es.apps import app_adapter
from corehq.apps.es.tests.utils import es_test, populate_user_index
from corehq.apps.es.users import user_adapter
from corehq.apps.locations.models import LocationType
from corehq.apps.locations.tests.util import delete_all_locations, make_loc
from corehq.apps.sms.verify import VERIFICATION__WORKFLOW_STARTED
from corehq.apps.user_importer.exceptions import UserUploadError
from corehq.apps.users.audit.change_messages import UserChangeMessage
from corehq.apps.users.dbaccessors import delete_all_users
from corehq.apps.users.exceptions import InvalidRequestException
from corehq.apps.users.models import (
    CommCareUser,
    CouchUser,
    HQApiKey,
    HqPermissions,
    Invitation,
    UserHistory,
    UserRole,
    WebUser,
)
from corehq.apps.users.views import BaseUploadUser, InviteWebUserView
from corehq.apps.users.views.mobile.users import (
    CommCareUserPasswordResetView,
    EditCommCareUserView,
    MobileWorkerListView,
)
from corehq.apps.users.views.role import (
    _delete_user_role,
    _save_user_role,
    _update_role_from_view,
)
from corehq.const import USER_CHANGE_VIA_WEB
from corehq.tests.util.forms import csrf_client, submit_form
from corehq.util.test_utils import flag_enabled, generate_cases, privilege_enabled
from corehq.util.workbook_json.excel import WorkbookJSONError


def get_default_available_permissions(**kwargs):
    permissions = HqPermissions(**kwargs).to_json()
    permissions.pop('manage_domain_alerts')
    return permissions


class TestMobileWorkerListView(TestCase):
    domain = 'mobile-worker-list-view'
    web_username = 'test-webuser'
    password = '***'

    def setUp(self):
        super().setUp()
        self.project = create_domain(self.domain)
        self.web_user = WebUser.create(self.domain, self.web_username, self.password, None, None)

        # We aren't testing permissions for this test
        self.web_user.is_superuser = True
        self.web_user.save()

        self.role = UserRole.create(self.domain, 'default mobile use role', is_commcare_user_default=True)

    def tearDown(self):
        self.project.delete()
        delete_all_users()
        super().tearDown()

    def _remote_invoke(self, route, data):
        self.client.login(username=self.web_username, password=self.password)
        return self.client.post(
            reverse(MobileWorkerListView.urlname, args=[self.domain]),
            json.dumps(data),
            content_type='application/json;charset=UTF-8',
            HTTP_DJNG_REMOTE_METHOD=route,
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

    def test_create_mobile_worker(self):
        resp = self._remote_invoke('create_mobile_worker', {
            "user": {
                "first_name": "Test",
                "last_name": "Test",
                "username": "test.test",
                "password": "123"
            }
        })
        content = json.loads(resp.content)
        self.assertEqual(content['success'], True)
        user = CouchUser.get_by_username(
            '{}@{}.commcarehq.org'.format(
                'test.test',
                self.domain,
            )
        )
        self.assertIsNotNone(user)
        self.assertEqual(user.get_role(self.domain).id, self.role.id)


@generate_cases((
    ('jmoney', False),
    ('jmoney91', False),
    ('j+money', False),
    ('j.money', False),
    ('j_money', False),
    ('j-money', False),
    ('j$', True),
    ('jmoney@something', True),
    ('jmoney...', True),
    ('.jmoney', True),
), TestMobileWorkerListView)
def test_check_usernames_for_invalid_characters(self, username, error):
    resp = self._remote_invoke('check_username', {
        'username': username
    })
    content = json.loads(resp.content)
    self.assertIs('error' in content, error)


class TestUpdateRoleFromView(TestCase):
    domain = "test_update_role"

    BASE_JSON = {
        'domain': domain,
        'name': None,
        'default_landing_page': 'webapps',
        'is_non_admin_editable': False,
        'is_archived': False,
        'upstream_id': None,
        'permissions': get_default_available_permissions(edit_web_users=True),
        'assignable_by': []
    }

    @classmethod
    def setUpTestData(cls):
        cls.role = UserRole(
            domain=cls.domain,
            name="role1",
        )
        cls.role.save()

    @classmethod
    def tearDownClass(cls):
        cls.role.delete()
        super().tearDownClass()

    def tearDown(self):
        for role in UserRole.objects.all():
            if role.id != self.role.id:
                role.delete()

    def test_create_role(self):
        role_data = deepcopy(self.BASE_JSON)
        role_data["name"] = "role2"
        role_data["assignable_by"] = [self.role.couch_id]
        role = _update_role_from_view(self.domain, role_data)
        self.assertEqual(role.name, "role2")
        self.assertEqual(role.default_landing_page, "webapps")
        self.assertFalse(role.is_non_admin_editable)
        self.assertEqual(role.assignable_by, [self.role.couch_id])
        self.assertEqual(role.permissions.to_json(), role_data['permissions'])

    def test_create_role_duplicate_name(self):
        role_data = deepcopy(self.BASE_JSON)
        role_data["name"] = "role1"
        with self.assertRaises(ValueError):
            _update_role_from_view(self.domain, role_data)

    def test_update_role(self):
        role_data = deepcopy(self.BASE_JSON)
        role_data["name"] = "role1"  # duplicate name during update is OK for now
        role_data["default_landing_page"] = None
        role_data["is_non_admin_editable"] = True
        role_data["permissions"] = get_default_available_permissions(
            edit_reports=True, view_report_list=["report1"]
        )
        updated_role = _update_role_from_view(self.domain, role_data, role_id=self.role.get_id)
        self.assertEqual(updated_role.name, "role1")
        self.assertIsNone(updated_role.default_landing_page)
        self.assertTrue(updated_role.is_non_admin_editable)
        self.assertEqual(updated_role.assignable_by, [])
        self.assertEqual(updated_role.permissions.to_json(), role_data['permissions'])

    def test_update_role_for_manage_domain_alerts(self):
        def patch_privilege_check(_domain, privilege_slug):
            if privilege_slug == privileges.CUSTOM_DOMAIN_ALERTS:
                return True
            return domain_has_privilege(_domain, privilege_slug)

        role_data = deepcopy(self.BASE_JSON)
        role_data['permissions']['manage_domain_alerts'] = True
        self.assertFalse(self.role.permissions.to_json()['manage_domain_alerts'])

        role_data['permissions']['manage_domain_alerts'] = True
        with patch('corehq.apps.users.views.domain_has_privilege', side_effect=patch_privilege_check):
            _update_role_from_view(self.domain, role_data, role_id=self.role.get_id)
        self.role.refresh_from_db()
        self.assertTrue(self.role.permissions.to_json()['manage_domain_alerts'])

    def test_landing_page_validation(self):
        role_data = deepcopy(self.BASE_JSON)
        role_data["default_landing_page"] = "bad value"
        with self.assertRaises(ValueError):
            _update_role_from_view(self.domain, role_data)


class TestSaveUserRoleMessage(TestCase):
    domain = 'test-save-role-message'

    def setUp(self):
        for target, value in [('domain_has_privilege', True), ('get_role_user_count', 0)]:
            patcher = patch(f'corehq.apps.users.views.role.{target}', return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_create_role_adds_success_message(self):
        response, messages = self._save({'name': 'Supervisor'})
        assert response.status_code == 200
        assert messages == ['Role "Supervisor" created.']

    def test_update_role_adds_no_message(self):
        role = UserRole.create(self.domain, 'Supervisor')
        response, messages = self._save({'name': 'Supervisor'}, role_id=role.get_id)
        assert response.status_code == 200
        assert messages == []

    def test_duplicate_name_adds_no_message(self):
        UserRole.create(self.domain, 'Supervisor')
        response, messages = self._save({'name': 'Supervisor'})
        assert response.status_code == 400
        assert messages == []

    def _save(self, overrides, role_id=None):
        role_data = {
            'name': None,
            'default_landing_page': None,
            'is_non_admin_editable': False,
            'permissions': get_default_available_permissions(),
            'assignable_by': [],
            **overrides,
        }
        request = RequestFactory().post(
            '/', data=json.dumps(role_data), content_type='application/json'
        )
        request.session = 'session'
        request._messages = FallbackStorage(request)
        response = _save_user_role(request, self.domain, role_id=role_id)
        return response, [str(message) for message in get_messages(request)]


class TestDeleteRole(TestCase):
    domain = 'test-role-delete'

    def test_delete_role(self):
        role = UserRole.create(self.domain, 'test-role')
        _delete_user_role(self.domain, role.get_id)
        self.assertFalse(UserRole.objects.filter(pk=role.id).exists())

    def test_delete_role_not_exist(self):
        with self.assertRaises(Http404):
            _delete_user_role(self.domain, "missing")

    def test_delete_role_with_users(self):
        self.user_count_mock.return_value = 1
        role = UserRole.create(self.domain, 'test-role')
        with self.assertRaisesRegex(InvalidRequestException, "It has 1 user"):
            _delete_user_role(self.domain, role.get_id)

    def test_delete_commcare_user_default_role(self):
        role = UserRole.create(self.domain, 'test-role', is_commcare_user_default=True)
        with self.assertRaisesRegex(InvalidRequestException, "default role for Mobile Users"):
            _delete_user_role(self.domain, role.get_id)

    def test_delete_role_wrong_domain(self):
        role = UserRole.create("other-domain", 'test-role')
        with self.assertRaises(Http404):
            _delete_user_role(self.domain, role.get_id)

    def setUp(self):
        user_count_patcher = patch('corehq.apps.users.views.role.get_role_user_count', return_value=0)
        self.user_count_mock = user_count_patcher.start()
        self.addCleanup(user_count_patcher.stop)


class InvitationViewTestCase(TestCase):
    domain = 'test-invitation-views'
    password = '***'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.project = create_domain(cls.domain)
        cls.admin = WebUser.create(cls.domain, 'admin@example.com', cls.password, None, None, is_admin=True)

    @classmethod
    def tearDownClass(cls):
        cls.admin.delete(cls.domain, deleted_by=None)
        cls.project.delete()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.client.login(username=self.admin.username, password=self.password)

    def create_invitation(self, domain=None):
        return Invitation.objects.create(
            domain=domain or self.domain,
            email='invitee@example.com',
            invited_by='inviter-id',
            invited_on=datetime.utcnow(),
        )


class TestInviteWebUserViewInvitation(InvitationViewTestCase):

    def test_invitation_in_domain(self):
        invitation = self.create_invitation()
        assert self._get_invitation(domain=self.domain, invitation_id=str(invitation.uuid)) == invitation

    def test_invitation_in_other_domain(self):
        invitation = self.create_invitation(domain='other-domain')
        with self.assertRaises(Http404):
            self._get_invitation(domain=self.domain, invitation_id=str(invitation.uuid))

    def test_no_invitation_id(self):
        assert self._get_invitation(domain=self.domain) is None

    def test_post_edits_invitation_in_domain(self):
        invitation = self.create_invitation()
        assert self._post_admin_role(invitation).status_code == 302
        invitation.refresh_from_db()
        assert invitation.role == 'admin'

    def test_post_cannot_edit_invitation_in_other_domain(self):
        invitation = self.create_invitation(domain='other-domain')
        assert self._post_admin_role(invitation).status_code == 404
        invitation.refresh_from_db()
        assert invitation.role is None

    def _get_invitation(self, **kwargs):
        view = InviteWebUserView()
        view.setup(RequestFactory().get('/'), **kwargs)
        return view.invitation

    def _post_admin_role(self, invitation):
        return self.client.post(
            reverse('edit_invitation', args=[self.domain, invitation.uuid]),
            {'email': invitation.email, 'role': 'admin'},
        )


class TestReinviteWebUser(InvitationViewTestCase):

    @patch('corehq.apps.users.models.Invitation.send_activation_email')
    def test_resend_invitation_in_domain(self, send_activation_email):
        self._post(self.create_invitation())
        send_activation_email.assert_called_once()

    @patch('corehq.apps.users.models.Invitation.send_activation_email')
    def test_cannot_resend_invitation_in_other_domain(self, send_activation_email):
        self._post(self.create_invitation(domain='other-domain'))
        send_activation_email.assert_not_called()

    def _post(self, invitation):
        return self.client.post(reverse('reinvite_web_user', args=[self.domain]), {'uuid': invitation.uuid})


class TestDeleteInvitation(InvitationViewTestCase):

    def test_delete_invitation_in_domain(self):
        invitation = self.create_invitation()
        assert self._post(invitation).status_code == 200
        assert not Invitation.objects.filter(pk=invitation.pk).exists()

    def test_cannot_delete_invitation_in_other_domain(self):
        invitation = self.create_invitation(domain='other-domain')
        assert self._post(invitation).status_code == 404
        assert Invitation.objects.filter(pk=invitation.pk).exists()

    def _post(self, invitation):
        return self.client.post(reverse('delete_invitation', args=[self.domain]), {'uuid': invitation.uuid})


class TestDeletePhoneNumberView(TestCase):
    domain = 'test'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.webuser_username = f"webuser@{cls.domain}.commcarehq.org"
        cls.dummy_password = "******"
        cls.project = create_domain(cls.domain)
        cls.web_user = WebUser.create(cls.domain, cls.webuser_username, cls.dummy_password,
                                      None, None)
        cls.web_user.set_role(cls.domain, 'admin')
        cls.web_user.save()
        cls.commcare_user = CommCareUser.create(cls.domain, "test-user", cls.dummy_password, None, None)

    @classmethod
    def tearDownClass(cls):
        cls.commcare_user.delete(cls.domain, deleted_by=None)
        cls.web_user.delete(cls.domain, deleted_by=None)
        cls.project.delete()
        super().tearDownClass()

    def setUp(self):
        self.client.login(username=self.webuser_username, password=self.dummy_password)

    def test_no_phone_number(self):
        response = self.client.post(
            reverse('delete_phone_number', args=[self.domain, self.commcare_user.get_id]),
            {'phone_number': ''}
        )
        self.assertEqual(response.status_code, 404)

    def test_delete_phone_number(self):
        phone_number = '99999999'
        self.client.post(
            reverse('delete_phone_number', args=[self.domain, self.commcare_user.get_id]),
            {'phone_number': phone_number}
        )

        user_history_log = UserHistory.objects.get(user_id=self.commcare_user.get_id)
        self.assertIsNone(user_history_log.message)
        self.assertEqual(user_history_log.change_messages, UserChangeMessage.phone_numbers_removed([phone_number]))
        self.assertEqual(user_history_log.changed_by, self.web_user.get_id)
        self.assertEqual(user_history_log.by_domain, self.domain)
        self.assertEqual(user_history_log.for_domain, self.domain)
        self.assertEqual(user_history_log.changed_via, USER_CHANGE_VIA_WEB)


@patch('corehq.apps.users.views.initiate_sms_verification_workflow',
       return_value=VERIFICATION__WORKFLOW_STARTED)
class TestVerifyPhoneNumberView(TestCase):
    domain = 'test-verify-phone-number'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.project = create_domain(cls.domain)
        cls.addClassCleanup(cls.project.delete)
        cls.admin = WebUser.create(cls.domain, 'verify-phone-admin', 'password', None, None, is_admin=True)
        cls.addClassCleanup(cls.admin.delete, cls.domain, deleted_by=None)
        cls.mobile_user = CommCareUser.create(cls.domain, 'verify-phone-mobile', 'password', None, None)
        cls.addClassCleanup(cls.mobile_user.delete, cls.domain, deleted_by=None)
        cls.url = reverse('verify_phone_number', args=[cls.domain, cls.mobile_user.user_id])

    def setUp(self):
        self.client.login(username='verify-phone-admin', password='password')

    def test_get_is_rejected(self, initiate_verification):
        response = self.client.get(self.url, {'phone_number': '99999999'})
        assert response.status_code == 405
        initiate_verification.assert_not_called()

    def test_post_starts_verification(self, initiate_verification):
        response = self.client.post(self.url, {'phone_number': '99999999'})
        assert response.status_code == 302
        initiate_verification.assert_called_once()
        user, phone_number = initiate_verification.call_args.args
        assert user.user_id == self.mobile_user.user_id
        assert phone_number == '99999999'

    def test_post_without_phone_number(self, initiate_verification):
        response = self.client.post(self.url)
        assert response.status_code == 404
        initiate_verification.assert_not_called()

    @es_test(requires=[app_adapter])  # the edit page looks up app languages
    def test_verify_button_on_edit_page(self, initiate_verification):
        self._submit_verify_button(pending=False)
        initiate_verification.assert_called_once()
        assert initiate_verification.call_args.args[1] == '99999999'

    @es_test(requires=[app_adapter])  # the edit page looks up app languages
    def test_reverify_button_on_edit_page(self, initiate_verification):
        self._submit_verify_button(pending=True, within='reverify_99999999')
        initiate_verification.assert_called_once()
        assert initiate_verification.call_args.args[1] == '99999999'

    def _submit_verify_button(self, pending, within=None):
        user = CommCareUser.create(self.domain, 'verify-phone-page-mobile', 'password', None, None)
        self.addCleanup(user.delete, self.domain, deleted_by=None)
        user.add_phone_number('99999999')
        user.save()
        if pending:
            entry = user.get_or_create_phone_entry('99999999')
            entry.pending_verification = True
            entry.save()
        client = csrf_client('verify-phone-admin', 'password')
        with privilege_enabled(privileges.INBOUND_SMS):
            page = client.get(reverse(EditCommCareUserView.urlname, args=[self.domain, user.user_id]))
            assert page.status_code == 200
            response = submit_form(client, page, 'Verify', within=within)
        assert response.status_code == 302


class TestUndoRemoveWebUserView(TestCase):
    domain = 'test-undo-remove-web-user'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.project = create_domain(cls.domain)
        cls.addClassCleanup(cls.project.delete)
        cls.admin = WebUser.create(cls.domain, 'undo-remove-admin', 'password', None, None, is_admin=True)
        cls.addClassCleanup(cls.admin.delete, cls.domain, deleted_by=None)

    def setUp(self):
        removed = WebUser.create(self.domain, 'undo-remove-member', 'password', None, None)
        self.addCleanup(removed.delete, None, deleted_by=None)
        record = removed.delete_domain_membership(self.domain, create_record=True)
        removed.save()
        self.addCleanup(record.delete)
        self.removed_user_id = removed.user_id
        self.url = reverse('undo_remove_web_user', args=[self.domain, record.get_id])
        self.client.login(username='undo-remove-admin', password='password')

    def test_get_is_rejected(self):
        response = self.client.get(self.url)
        assert response.status_code == 405
        assert not WebUser.get(self.removed_user_id).is_member_of(self.domain)

    def test_post_restores_membership(self):
        response = self.client.post(self.url)
        assert response.status_code == 302
        assert WebUser.get(self.removed_user_id).is_member_of(self.domain)


@es_test(requires=[user_adapter], setup_class=True)
@patch('corehq.apps.users.decorators.can_use_filtered_user_download', return_value=True)
class TestCountWebUsers(TestCase):

    view = 'count_web_users'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.domain = 'test'
        cls.domain_obj = create_domain(cls.domain)

        location_type = LocationType(domain=cls.domain, name='phony')
        location_type.save()

        cls.some_location = make_loc('1', 'some_location', type=location_type, domain=cls.domain_obj.name)

        cls.admin_user = WebUser.create(
            cls.domain_obj.name,
            'edith1@wharton.com',
            'badpassword',
            None,
            None,
            email='edith@wharton.com',
            first_name='Edith',
            last_name='Wharton',
            is_admin=True,
        )

        cls.admin_user_with_location = WebUser.create(
            cls.domain_obj.name,
            'edith2@wharton.com',
            'badpassword',
            None,
            None,
            email='edith2@wharton.com',
            first_name='Edith',
            last_name='Wharton',
            is_admin=True,
        )
        cls.admin_user_with_location.set_location(cls.domain, cls.some_location)

        populate_user_index([
            cls.admin_user_with_location,
            cls.admin_user,
        ])

    @classmethod
    def tearDownClass(cls):
        delete_all_locations()

        cls.admin_user_with_location.delete(cls.domain_obj.name, deleted_by=None)
        cls.admin_user.delete(cls.domain_obj.name, deleted_by=None)

        cls.domain_obj.delete()
        super().tearDownClass()

    def test_admin_user_sees_all_web_users(self, _):
        self.client.login(
            username=self.admin_user.username,
            password='badpassword',
        )
        result = self.client.get(reverse(self.view, kwargs={'domain': self.domain}))
        self.assertEqual(json.loads(result.content)['user_count'], 2)

    def test_admin_location_user_sees_all_web_users(self, _):
        self.client.login(
            username=self.admin_user_with_location.username,
            password='badpassword',
        )
        result = self.client.get(reverse(self.view, kwargs={'domain': self.domain}))
        self.assertEqual(json.loads(result.content)['user_count'], 2)


class BulkUploadCommCareUserAPITest(TestCase, DomainSubscriptionMixin):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.domain_name = 'bulk-user-upload-domain'
        cls.domain = create_domain(cls.domain_name)
        cls.domain.save()
        cls.addClassCleanup(cls.domain.delete)
        cls.setup_subscription(cls.domain_name, SoftwarePlanEdition.STANDARD)
        cls.addClassCleanup(cls.teardown_subscriptions)
        edit_mobile_workers_role = UserRole.create(
            cls.domain_name, 'can-edit-mobile-workers', permissions=HqPermissions(edit_commcare_users=True)
        )
        cls.user = WebUser.create(cls.domain_name, 'test@test.com', 'password', created_by=None, created_via=None,
                                  role_id=edit_mobile_workers_role.get_id)
        cls.addClassCleanup(cls.user.delete, cls.domain_name, deleted_by=None)
        cls.api_key = HQApiKey.objects.create(user=cls.user.get_django_user(), domain=cls.domain_name)

    def setUp(self):
        self.client = Client()
        self.url = reverse('bulk_user_upload_api', args=[self.domain_name])

    @staticmethod
    def _create_valid_workbook():
        workbook = Workbook()
        users_sheet = workbook.create_sheet(title='users')
        users_sheet.append(['username', 'email', 'password'])
        users_sheet.append(['test_user', 'test@example.com', 'password'])

        file = BytesIO()
        workbook.save(file)
        file.seek(0)
        file.name = 'users.xlsx'

        return file

    def _make_post_request(self, file):
        return self.client.post(
            self.url,
            {'bulk_upload_file': file},
            HTTP_AUTHORIZATION=f'ApiKey {self.user.username}:{self.api_key.plaintext_key}',
            format='multipart'
        )

    def test_success(self):
        file = self._create_valid_workbook()

        with patch('corehq.apps.users.views.mobile.users.BaseUploadUser.upload_users'):
            response = self._make_post_request(file)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {'success': True})

    def test_api_no_authentication(self):
        response = self.client.post(self.url, {'bulk_upload_file': 'mock_file'})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.content.decode(), 'Authorization Required')

    def test_api_invalid_authentication(self):
        response = self.client.post(
            self.url,
            {'bulk_upload_file': 'mock_file'},
            HTTP_AUTHORIZATION=f'ApiKey {self.user.username}:invalid_key'
        )
        self.assertEqual(response.status_code, 401)

    def test_no_file_uploaded(self):
        response = self.client.post(
            self.url,
            HTTP_AUTHORIZATION=f'ApiKey {self.user.username}:{self.api_key.plaintext_key}',
            format='multipart'
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {'success': False, 'message': 'no file uploaded'})

    @patch('corehq.apps.users.views.mobile.users.get_workbook')
    def test_invalid_file_format(self, mock_get_workbook):
        mock_get_workbook.side_effect = WorkbookJSONError('Invalid file format')
        file = BytesIO(b'invalid file content')
        file.name = 'invalid_file.txt'
        response = self._make_post_request(file)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {'success': False, 'message': 'Invalid file format'})

    def test_invalid_workbook_headers(self):
        workbook = Workbook()
        users_sheet = workbook.create_sheet(title='users')
        users_sheet.append(['invalid_header', 'email', 'password'])
        users_sheet.append(['test_user', 'test@example.com', 'password'])

        file = BytesIO()
        workbook.save(file)
        file.seek(0)
        file.name = 'users.xlsx'

        response = self._make_post_request(file)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {
            'message': 'The following are required column headers: username.\n'
                       'The following are illegal column headers: invalid_header.',
            'success': False
        })

    @patch('corehq.apps.users.views.mobile.users.BaseUploadUser.upload_users')
    def test_user_upload_error(self, mock_upload_users):
        mock_upload_users.side_effect = UserUploadError('User upload error')
        file = self._create_valid_workbook()

        response = self._make_post_request(file)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {'success': False, 'message': 'User upload error'})

    @patch('corehq.apps.users.views.mobile.users.notify_exception')
    @patch('corehq.apps.users.views.mobile.users.BaseUploadUser.upload_users')
    def test_exception(self, mock_upload_users, mock_notify_exception):
        mock_upload_users.side_effect = Exception('Unexpected error')
        file = self._create_valid_workbook()

        response = self._make_post_request(file)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {'success': False, 'message': 'Unexpected error'})
        mock_notify_exception.assert_called_once_with(None, message='Unexpected error')

    def test_cant_upload_multiple_files(self):
        file1 = self._create_valid_workbook()
        file2 = self._create_valid_workbook()

        response = self.client.post(
            self.url,
            {'bulk_upload_file': file1, 'another_file': file2},
            HTTP_AUTHORIZATION=f'ApiKey {self.user.username}:{self.api_key.plaintext_key}',
            format='multipart'
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {
            'success': False,
            'message': 'only one file can be uploaded at a time'
        })

    def test_requires_edit_commcare_users_permission(self):
        no_permissions = UserRole.create(self.domain_name, 'no-permissions')
        member = WebUser.create(self.domain_name, 'member@test.com', 'password', None, None,
                                role_id=no_permissions.get_id)
        self.addCleanup(member.delete, self.domain_name, deleted_by=None)
        api_key = HQApiKey.objects.create(user=member.get_django_user(), domain=self.domain_name)

        response = self.client.post(
            self.url,
            {'bulk_upload_file': self._create_valid_workbook()},
            HTTP_AUTHORIZATION=f'ApiKey {member.username}:{api_key.plaintext_key}',
        )

        self.assertEqual(response.status_code, 403)

    def test_requires_bulk_user_management_privilege(self):
        free_domain = create_domain('bulk-user-upload-free-domain')
        self.addCleanup(free_domain.delete)
        admin = WebUser.create(free_domain.name, 'admin@test.com', 'password', None, None, is_admin=True)
        self.addCleanup(admin.delete, free_domain.name, deleted_by=None)
        api_key = HQApiKey.objects.create(user=admin.get_django_user(), domain=free_domain.name)

        response = self.client.post(
            reverse('bulk_user_upload_api', args=[free_domain.name]),
            {'bulk_upload_file': self._create_valid_workbook()},
            HTTP_AUTHORIZATION=f'ApiKey {admin.username}:{api_key.plaintext_key}',
        )

        self.assertEqual(response.status_code, 403)


class BulkUploadWebUserTest(TestCase, DomainSubscriptionMixin):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.domain_name = 'bulk-upload-web-user-domain'
        cls.domain = create_domain(cls.domain_name)
        cls.domain.save()
        cls.addClassCleanup(cls.domain.delete)
        cls.setup_subscription(cls.domain_name, SoftwarePlanEdition.STANDARD)
        cls.addClassCleanup(cls.teardown_subscriptions)

    def setUp(self):
        self.client = Client()
        self.url = reverse('upload_web_users', args=[self.domain_name])

    def _create_user(self, username, permissions):
        role = UserRole.create(self.domain_name, username, permissions=permissions)
        user = WebUser.create(self.domain_name, username, 'password', None, None, role_id=role.get_id)
        self.addCleanup(user.delete, self.domain_name, deleted_by=None)
        return user

    def _make_post_request(self, user, file):
        self.client.login(username=user.username, password='password')
        return self.client.post(self.url, {'bulk_upload_file': file})

    @flag_enabled('TABLEAU_USER_SYNCING')
    def test_tableau_role_and_groups_headers(self):
        workbook = Workbook()
        users_sheet = workbook.create_sheet(title='users')
        users_sheet.append(['username', 'email', 'role', 'tableau_role', 'tableau_groups'])
        users_sheet.append(['test_user@example.com', 'test_user@example.com', 'Admin', 'fakerole', 'fakegroup'])

        file = BytesIO()
        workbook.save(file)
        file.seek(0)
        file.name = 'users.xlsx'

        # Test user with permission to edit Tableau Configs
        tableau_editor = self._create_user(
            'tableau-editor@test.com', HqPermissions(edit_web_users=True, edit_user_tableau_config=True)
        )
        download_id = '0' * 32
        with patch('corehq.apps.users.views.BaseUploadUser.upload_users',
                   return_value=Mock(download_id=download_id)):
            response = self._make_post_request(tableau_editor, file)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.url, reverse('web_user_upload_status', args=[self.domain_name, download_id]))

        # Test user without permission to edit Tableau Configs
        user_manager = self._create_user('user-manager@test.com', HqPermissions(edit_web_users=True))
        file.seek(0)
        response = self._make_post_request(user_manager, file)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, self.url)

        expected_pattern = re.compile(
            r"Only users with 'Manage Tableau Configuration' edit permission in domains "
            r"where Tableau User Syncing is enabled can upload files with 'Tableau Role' "
            r"and/or 'Tableau Groups' fields\.\nThe following are illegal column headers: "
            r"(?:tableau_groups, tableau_role|tableau_role, tableau_groups)\.",
        )
        [message] = get_messages(response.wsgi_request)
        self.assertRegex(str(message), expected_pattern)


class BaseUploadUserTest(TestCase):

    mock_couch_user = WebUser(
        username="testuser",
        _id="user123",
        domain="test-domain",
    )

    def setUp(self):
        self.domain = 'test-domain'
        self.factory = RequestFactory()
        self.view = BaseUploadUser()
        self.view.request = self.factory.get('/')
        self.view.args = []
        self.view.kwargs = {'domain': self.domain}
        self.view._domain = self.domain
        self.view.is_web_upload = True

    @patch('corehq.apps.users.views.reverse')
    @patch('corehq.apps.users.views.BaseUploadUser.upload_users')
    @patch('corehq.apps.users.views.BaseUploadUser.process_workbook')
    @patch('corehq.apps.users.views.get_workbook')
    def test_post_success(self, mock_get_workbook, mock_process_workbook, mock_upload_users, mock_reverse):
        mock_get_workbook.return_value = Mock()
        mock_process_workbook.return_value = (Mock(), Mock())
        mock_task_ref = Mock()
        mock_upload_users.return_value = mock_task_ref
        mock_reverse.return_value = '/success/'

        request = self.factory.post('/', {'bulk_upload_file': Mock()})
        request.couch_user = self.mock_couch_user
        response = self.view.post(request)

        mock_reverse.assert_called_once_with(
            'web_user_upload_status',
            args=[self.domain, mock_task_ref.download_id]
        )
        self.assertIsInstance(response, HttpResponseRedirect)
        self.assertEqual(response.url, '/success/')


class TestCommCareUserPasswordResetView(TestCase):
    domain = 'test-password-reset'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.factory = RequestFactory()
        cls.domain_obj = create_domain(cls.domain)
        cls.addClassCleanup(cls.domain_obj.delete)

        cls.editable_user = CommCareUser.create(cls.domain, 'mobile_user1', 'password123',
                                             None, None)
        cls.addClassCleanup(cls.editable_user.delete, cls.domain, deleted_by=None)
        cls.editable_user_id = cls.editable_user.user_id

        cls.url = reverse(
            CommCareUserPasswordResetView.urlname,
            args=[cls.domain, cls.editable_user_id]
        )

    def _create_request(self, data=None):
        request = self.factory.post(self.url, data or {})
        request.domain = self.domain
        return request

    def _mock_commcare_user(self, is_active=True, has_usable_password=True):
        mock_user = Mock()
        mock_user._id = "mock-user-id"
        mock_user.get_email.return_value = "test@example.com"
        mock_django_user = Mock()
        mock_django_user.is_active = is_active
        mock_django_user.has_usable_password.return_value = has_usable_password
        mock_user.get_django_user.return_value = mock_django_user
        return mock_user

    @patch('corehq.apps.users.views.mobile.users.user_can_access_other_user')
    @patch('corehq.apps.users.views.mobile.users.CommCareUser.get_by_user_id')
    @patch('corehq.apps.users.views.mobile.users.reverse')
    @patch('corehq.apps.users.views.mobile.users.messages')
    def test_inactive_user_fails(self, mock_messages, mock_reverse, mock_get_user, mock_user_can_access):
        mock_user_can_access.return_value = True
        mock_reverse.return_value = '/edit/user/url'
        mock_get_user.return_value = self._mock_commcare_user(is_active=False, has_usable_password=True)

        request = self._create_request()

        view = CommCareUserPasswordResetView()
        view.setup(request, domain=self.domain, couch_user_id=self.editable_user_id)

        response = view.post(request)

        self.assertIsInstance(response, HttpResponseRedirect)
        self.assertEqual(response.url, '/edit/user/url#user-password')

        mock_messages.error.assert_called_once()
        error_call_args = mock_messages.error.call_args[0]
        self.assertIn('inactive', str(error_call_args[1]).lower())

    @patch('corehq.apps.users.views.mobile.users.user_can_access_other_user')
    @patch('corehq.apps.users.views.mobile.users.CommCareUser.get_by_user_id')
    @patch('corehq.apps.users.views.mobile.users.reverse')
    @patch('corehq.apps.users.views.mobile.users.messages')
    def test_user_with_unusable_password_fails(self, mock_messages, mock_reverse, mock_get_user,
                                               mock_user_can_access):
        mock_user_can_access.return_value = True
        mock_reverse.return_value = '/edit/user/url'
        mock_get_user.return_value = self._mock_commcare_user(is_active=True, has_usable_password=False)

        request = self._create_request()

        view = CommCareUserPasswordResetView()
        view.setup(request, domain=self.domain, couch_user_id=self.editable_user_id)

        response = view.post(request)

        self.assertIsInstance(response, HttpResponseRedirect)
        self.assertEqual(response.url, '/edit/user/url#user-password')

        mock_messages.error.assert_called_once()
        error_call_args = mock_messages.error.call_args[0]
        self.assertIn('This user account cannot reset the password.', str(error_call_args[1]))

    @patch('corehq.apps.users.views.mobile.users.user_can_access_other_user')
    @patch('corehq.apps.users.views.mobile.users.CommCareUser.get_by_user_id')
    @patch('corehq.apps.users.views.mobile.users.CommCareUserPasswordResetView.get_form')
    @patch('corehq.apps.users.views.mobile.users.reverse')
    @patch('corehq.apps.users.views.mobile.users.messages')
    def test_form_is_valid(self, mock_messages, mock_reverse, mock_form_class,
                        mock_get_user, mock_user_can_access):
        mock_user_can_access.return_value = True
        mock_reverse.return_value = '/edit/user/url'
        mock_get_user.return_value = self._mock_commcare_user()

        mock_form = Mock()
        mock_form.is_valid.return_value = True
        mock_form.save = Mock()
        mock_form_class.return_value = mock_form

        request = self._create_request()
        request.is_secure = Mock(return_value=True)

        view = CommCareUserPasswordResetView()
        view.setup(request, domain=self.domain, couch_user_id=self.editable_user_id)

        response = view.post(request)

        mock_form.save.assert_called_once_with(
            use_https=True,
            request=request
        )

        self.assertIsInstance(response, HttpResponseRedirect)
        self.assertEqual(response.url, '/edit/user/url#user-password')

        mock_messages.success.assert_called_once()
        success_call_args = mock_messages.success.call_args[0]
        self.assertIn('sent', str(success_call_args[1]).lower())


class TestChangePasswordView(TestCase):
    domain = 'test-change-password'
    password = 'Old-passw0rd!'
    new_password = 'N3w-passw0rd!'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.domain_obj = create_domain(cls.domain)
        cls.addClassCleanup(cls.domain_obj.delete)

        cls.mobile_worker = CommCareUser.create(cls.domain, 'mobile-worker', cls.password, None, None)
        cls.addClassCleanup(cls.mobile_worker.delete, cls.domain, deleted_by=None)
        cls.url = reverse('change_password', args=[cls.domain, cls.mobile_worker.user_id])

        cls.editor = cls._make_web_user('editor', HqPermissions(edit_commcare_users=True))
        cls.viewer = cls._make_web_user('viewer', HqPermissions(view_commcare_users=True))
        cls.no_permissions = cls._make_web_user('no-permissions', HqPermissions())

    @classmethod
    def _make_web_user(cls, name, permissions):
        role = UserRole.create(cls.domain, name, permissions=permissions)
        user = WebUser.create(cls.domain, f'{name}@{cls.domain}.com', cls.password, None, None,
                              role_id=role.get_id)
        cls.addClassCleanup(user.delete, cls.domain, deleted_by=None)
        return user

    def _post_new_password(self, user):
        self.client.login(username=user.username, password=self.password)
        return self.client.post(self.url, {
            'new_password1': self.new_password,
            'new_password2': self.new_password,
        })

    def _mobile_worker_password_was_changed(self):
        django_user = CommCareUser.get_by_user_id(self.mobile_worker.user_id).get_django_user()
        return django_user.check_password(self.new_password)

    def test_user_who_can_edit_mobile_workers_can_change_password(self):
        response = self._post_new_password(self.editor)
        assert response.status_code == 200
        assert response.json()['status'] == 'OK'
        assert self._mobile_worker_password_was_changed()

    def test_view_only_user_cannot_change_password(self):
        response = self._post_new_password(self.viewer)
        assert response.status_code == 403
        assert not self._mobile_worker_password_was_changed()

    def test_user_without_permissions_cannot_change_password(self):
        response = self._post_new_password(self.no_permissions)
        assert response.status_code == 403
        assert not self._mobile_worker_password_was_changed()
