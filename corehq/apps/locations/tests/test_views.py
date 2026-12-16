import inspect
import json

from django.contrib.messages import get_messages
import pytest
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from io import BytesIO
from openpyxl import Workbook
from unittest import mock

from corehq.apps.domain.shortcuts import create_domain
from corehq.apps.es.tests.utils import es_test
from corehq.apps.es.users import user_adapter
from corehq.apps.locations.exceptions import LocationConsistencyError
from corehq.apps.locations.models import LocationType
from corehq.apps.locations.tests.util import make_loc
from corehq.apps.locations.views import LocationTypesView, LocationImportView, unassign_users
from corehq.apps.users.dbaccessors import delete_all_users
from corehq.apps.users.models import CommCareUser, HqPermissions, HQApiKey, UserRole, WebUser
from corehq.util.test_utils import flag_enabled
from corehq.util.workbook_json.excel import WorkbookJSONError


OTHER_DETAILS = {
    'expand_from': None,
    'expand_to': None,
    'expand_from_root': False,
    'include_without_expanding': None,
    'include_only': [],
    'parent_type': '',
    'administrative': '',
    'shares_cases': False,
    'view_descendants': False,
    'expand_view_child_data_to': None,
    'has_users': True,
}


@es_test(requires=[user_adapter])
class LocationTypesViewTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super(LocationTypesViewTest, cls).setUpClass()
        cls.domain = "test-domain"
        cls.project = create_domain(cls.domain)
        cls.couch_user = WebUser.create(cls.domain, "test", "foobar", None, None)
        cls.couch_user.add_domain_membership(cls.domain, is_admin=True)
        cls.couch_user.set_role(cls.domain, "admin")
        cls.couch_user.save()
        cls.loc_type1 = LocationType(domain=cls.domain, name='type1', code='code1')
        cls.loc_type1.save()
        cls.loc_type2 = LocationType(domain=cls.domain, name='type2', code='code2')
        cls.loc_type2.save()

    def setUp(self):
        self.url = reverse(LocationTypesView.urlname, args=[self.domain])
        self.client = Client()
        self.client.login(username='test', password='foobar')

    @classmethod
    def tearDownClass(cls):
        cls.couch_user.delete(cls.domain, deleted_by=None)
        cls.project.delete()
        super(LocationTypesViewTest, cls).tearDownClass()

    @mock.patch('django_prbac.decorators.has_privilege', return_value=True)
    def send_request(self, data, _):
        return self.client.post(self.url, {'json': json.dumps(data)})

    def test_missing_property(self):
        with self.assertRaises(LocationConsistencyError):
            self.send_request({'loc_types': [{}]})

    def test_swap_name(self):
        loc_type1 = OTHER_DETAILS.copy()
        loc_type2 = OTHER_DETAILS.copy()
        loc_type1.update({'name': self.loc_type2.name, 'pk': self.loc_type1.pk})
        loc_type2.update({'name': self.loc_type1.name, 'pk': self.loc_type2.pk})
        data = {'loc_types': [loc_type1, loc_type2]}
        response = self.send_request(data)
        messages = list(get_messages(response.wsgi_request))
        self.assertEqual(
            str(messages[0].message),
            'Looks like you are assigning a location name/code to a different location in the same request. '
            'Please do this in two separate updates by using a temporary name to free up the name/code to be '
            're-assigned.'
        )

    def test_swap_code(self):
        loc_type1 = OTHER_DETAILS.copy()
        loc_type2 = OTHER_DETAILS.copy()
        loc_type1.update({'name': self.loc_type1.name, 'pk': self.loc_type1.pk, 'code': self.loc_type2.code})
        loc_type2.update({'name': self.loc_type2.name, 'pk': self.loc_type2.pk, 'code': self.loc_type1.code})
        data = {'loc_types': [loc_type1, loc_type2]}
        response = self.send_request(data)
        messages = list(get_messages(response.wsgi_request))
        self.assertEqual(
            str(messages[0].message),
            'Looks like you are assigning a location name/code to a different location in the same request. '
            'Please do this in two separate updates by using a temporary name to free up the name/code to be '
            're-assigned.'
        )

    def test_valid_update(self):
        loc_type1 = OTHER_DETAILS.copy()
        loc_type2 = OTHER_DETAILS.copy()
        loc_type1.update({'name': "new name", 'pk': self.loc_type1.pk, 'code': self.loc_type1.code})
        loc_type2.update({'name': "new name 2", 'pk': self.loc_type2.pk, 'code': self.loc_type2.code})
        data = {'loc_types': [loc_type1, loc_type2]}
        response = self.send_request(data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, self.url)

    def test_hierarchy(self):
        loc_type1 = OTHER_DETAILS.copy()
        loc_type2 = OTHER_DETAILS.copy()
        loc_type1.update({'name': "new name", 'pk': self.loc_type1.pk, 'code': self.loc_type1.code})
        loc_type2.update({'name': "new name 2", 'pk': self.loc_type2.pk, 'parent_type': self.loc_type1.pk,
                          'code': self.loc_type2.code})
        data = {'loc_types': [loc_type1, loc_type2]}
        response = self.send_request(data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, self.url)

    def test_child_data(self):
        loc_type1 = OTHER_DETAILS.copy()
        loc_type2 = OTHER_DETAILS.copy()
        loc_type1.update({'name': "new name", 'pk': self.loc_type1.pk,
                          'view_descendants': True, 'expand_view_child_data_to': self.loc_type2.pk,
                          'code': self.loc_type1.code, 'shares_cases': True, 'has_users': True})
        loc_type2.update({'name': "new name 2", 'pk': self.loc_type2.pk, 'parent_type': self.loc_type1.pk,
                          'code': self.loc_type2.code})
        data = {'loc_types': [loc_type1, loc_type2]}
        response = self.send_request(data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, self.url)

    def test_invalid_child_data(self):
        loc_type1 = OTHER_DETAILS.copy()
        loc_type2 = OTHER_DETAILS.copy()
        loc_type1.update({'name': "new name", 'pk': self.loc_type1.pk, 'code': self.loc_type1.code})
        loc_type2.update({'name': "new name 2", 'pk': self.loc_type2.pk, 'parent_type': self.loc_type1.pk,
                          'view_descendants': True, 'expand_view_child_data_to': self.loc_type1.pk,
                          'code': self.loc_type2.code})
        data = {'loc_types': [loc_type1, loc_type2]}
        with self.assertRaises(LocationConsistencyError):
            self.send_request(data)

    @flag_enabled('USH_RESTORE_FILE_LOCATION_CASE_SYNC_RESTRICTION')
    @mock.patch('corehq.apps.locations.views.does_location_type_have_users', return_value=True)
    def test_invalid_remove_has_users(self, _):
        loc_type1 = OTHER_DETAILS.copy()
        loc_type2 = OTHER_DETAILS.copy()
        loc_type1.update({'name': "new name", 'pk': self.loc_type1.pk, 'code': self.loc_type1.code,
                          'has_users': False})
        loc_type2.update({'name': "new name 2", 'pk': self.loc_type2.pk, 'parent_type': self.loc_type1.pk,
                          'code': self.loc_type2.code})
        data = {'loc_types': [loc_type1, loc_type2]}
        with self.assertRaises(LocationConsistencyError):
            self.send_request(data)


class LocationsSearchViewTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super(LocationsSearchViewTest, cls).setUpClass()
        cls.domain = "test-domain"
        cls.project = create_domain(cls.domain)
        cls.username = "request-er"
        cls.password = "foobar"
        cls.web_user = WebUser.create(cls.domain, cls.username, cls.password, None, None)
        cls.web_user.add_domain_membership(cls.domain, is_admin=True)
        cls.web_user.set_role(cls.domain, "admin")
        cls.web_user.save()
        cls.loc_type1 = LocationType(domain=cls.domain, name='type1', code='code1')
        cls.loc_type1.save()
        cls.loc1 = make_loc(
            'loc_1', type=cls.loc_type1, domain=cls.domain
        )
        cls.loc2 = make_loc(
            'loc_2', type=cls.loc_type1, domain=cls.domain
        )

    def setUp(self):
        self.client.login(username=self.username, password=self.password)

    @classmethod
    def tearDownClass(cls):
        cls.project.delete()
        delete_all_users()
        return super().tearDownClass()

    @mock.patch('django_prbac.decorators.has_privilege', return_value=True)
    def send_request(self, url, data, _):
        return self.client.get(url, {'json': json.dumps(data)})

    def test_search_view_basic(self):
        url = reverse('location_search', args=[self.domain])
        data = {'q': 'loc'}
        response = self.send_request(url, data)
        self.assertEqual(response.status_code, 200)
        results = json.loads(response.content)['results']
        expected = {self.loc1.location_id, self.loc2.location_id}
        self.assertEqual({r['id'] for r in results}, expected)

    @flag_enabled('USH_RESTORE_FILE_LOCATION_CASE_SYNC_RESTRICTION')
    def test_search_view_has_users_only(self):
        loc_type2 = LocationType(domain=self.domain, name='type2', code='code2')
        loc_type2.has_users = False
        loc_type2.save()
        self.loc3 = make_loc(
            'loc_3', type=loc_type2, domain=self.domain
        )
        self.loc3 = make_loc(
            'loc_4', type=loc_type2, domain=self.domain
        )
        url = reverse('location_search_has_users_only', args=[self.domain])
        data = {'q': 'loc'}
        response = self.send_request(url, data)
        self.assertEqual(response.status_code, 200)
        results = json.loads(response.content)['results']
        expected = {self.loc1.location_id, self.loc2.location_id}
        self.assertEqual({r['id'] for r in results}, expected)


@mock.patch('django_prbac.decorators.has_privilege', new=lambda *args, **kwargs: True)
class BulkLocationUploadAPITest(TestCase):
    @classmethod
    def setUpClass(cls):
        super(BulkLocationUploadAPITest, cls).setUpClass()
        cls.domain_name = 'bulk-upload-domain'
        cls.domain = create_domain(cls.domain_name)
        cls.domain.save()
        cls.addClassCleanup(cls.domain.delete)
        editor_role = UserRole.create(
            cls.domain_name, 'Location Editor', permissions=HqPermissions(edit_locations=True),
        )

        cls.user = WebUser.create(
            cls.domain_name, 'test@test.com', 'password', created_by=None, created_via=None,
            role_id=editor_role.get_id,
        )
        cls.addClassCleanup(cls.user.delete, cls.domain_name, deleted_by=None)
        cls.api_key = HQApiKey.objects.create(user=cls.user.get_django_user(), domain=cls.domain_name)

    def setUp(self):
        self.client = Client()
        self.url = reverse('bulk_location_upload_api', args=[self.domain_name])

    @staticmethod
    def _create_mock_file():
        workbook = Workbook()
        file = BytesIO()
        workbook.save(file)
        file.seek(0)
        file.name = 'mock_file.xlsx'
        return file

    def _make_post_request(self, file):
        return self.client.post(
            self.url,
            {'bulk_upload_file': file},
            HTTP_AUTHORIZATION=f'ApiKey {self.user.username}:{self.api_key.plaintext_key}',
            format='multipart'
        )

    @mock.patch('corehq.apps.locations.views.import_locations_async')
    @mock.patch('corehq.apps.locations.views.LocationImportView.cache_file')
    def test_success(self, mock_cache_file, mock_import_locations_async):
        mock_file_ref = mock.MagicMock()
        mock_file_ref.download_id = 'mock_download_id'
        mock_file_ref.set_task = mock.MagicMock()
        mock_cache_file.return_value = LocationImportView.Ref(mock_file_ref)
        mock_import_locations_async.delay.return_value = None

        file = self._create_mock_file()

        response = self._make_post_request(file)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'success': True})

        mock_cache_file.assert_called_once()
        _, call_args, call_kwargs = mock_cache_file.mock_calls[0]
        self.assertEqual(call_args[1], self.domain_name)
        self.assertEqual(call_args[2].name, 'mock_file.xlsx')

        mock_import_locations_async.delay.assert_called_once_with(
            self.domain_name, 'mock_download_id', self.user.user_id
        )
        mock_file_ref.set_task.assert_called_once()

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

    @mock.patch('corehq.apps.locations.views.get_workbook')
    def test_invalid_file_format(self, mock_get_workbook):
        mock_get_workbook.side_effect = WorkbookJSONError('Invalid file format')
        file = BytesIO(b'invalid file content')
        file.name = 'invalid_file.txt'

        response = self._make_post_request(file)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {'success': False, 'message': 'Invalid file format'})

    @mock.patch('corehq.apps.locations.views.get_redis_lock')
    def test_concurrent_update_in_progress(self, mock_get_redis_lock):
        mock_lock = mock.MagicMock()
        mock_lock.acquire.return_value = False
        mock_get_redis_lock.return_value = mock_lock

        file = self._create_mock_file()

        response = self._make_post_request(file)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            'success': False,
            'message': 'Some of the location edits are still in progress, '
                       'please wait until they finish and then try again'
        })

    @mock.patch('corehq.apps.locations.views.notify_exception')
    @mock.patch('corehq.apps.locations.views.get_workbook')
    def test_exception_notification(self, mock_get_workbook, mock_notify_exception):
        mock_get_workbook.side_effect = Exception('Some error')
        file = self._create_mock_file()

        response = self._make_post_request(file)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {'success': False, 'message': 'Some error'})
        mock_notify_exception.assert_called_once_with(None, message='Some error')

    def test_web_user_without_edit_locations_is_rejected(self):
        role = UserRole.create(self.domain_name, 'No Permissions', permissions=HqPermissions())
        user = WebUser.create(
            self.domain_name, 'no-permissions@test.com', 'password', created_by=None, created_via=None,
            role_id=role.get_id,
        )
        self.addCleanup(user.delete, self.domain_name, deleted_by=None)
        api_key = HQApiKey.objects.create(user=user.get_django_user(), domain=self.domain_name)

        response = self.client.post(
            self.url,
            {'bulk_upload_file': self._create_mock_file()},
            HTTP_AUTHORIZATION=f'ApiKey {user.username}:{api_key.plaintext_key}',
            format='multipart'
        )

        assert response.status_code == 403

    def test_cant_upload_multiple_files(self):
        file1 = self._create_mock_file()
        file2 = self._create_mock_file()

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


class TestUnassignUsersView(TestCase):
    domain = 'test-unassign-users-view'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.project = create_domain(cls.domain)
        cls.addClassCleanup(cls.project.delete)
        cls.admin = WebUser.create(cls.domain, 'unassign-admin', 'password', None, None, is_admin=True)
        cls.addClassCleanup(cls.admin.delete, cls.domain, deleted_by=None)
        loc_type = LocationType.objects.create(domain=cls.domain, name='city')
        cls.location = make_loc('city1', type=loc_type, domain=cls.domain)

    def setUp(self):
        self.mobile_user = CommCareUser.create(self.domain, 'mobile', 'password', None, None)
        self.addCleanup(self.mobile_user.delete, self.domain, deleted_by=None)
        self.mobile_user.set_location(self.location)
        self.client.login(username='unassign-admin', password='password')
        self.url = reverse('unassign_users', args=[self.domain])

    def test_get_is_rejected(self):
        response = self.client.get(self.url)
        assert response.status_code == 405
        assert CommCareUser.get(self.mobile_user.user_id).location_id == self.location.location_id

    def test_post_unassigns_users(self):
        response = self.client.post(self.url)
        assert response.status_code == 302
        assert CommCareUser.get(self.mobile_user.user_id).location_id is None


@mock.patch('django_prbac.decorators.has_privilege', new=lambda *args, **kwargs: True)
class TestArchiveLocationViews(TestCase):
    domain = 'test-archive-location-views'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.project = create_domain(cls.domain)
        cls.addClassCleanup(cls.project.delete)
        cls.admin = WebUser.create(cls.domain, 'archive-loc-admin', 'password', None, None, is_admin=True)
        cls.addClassCleanup(cls.admin.delete, cls.domain, deleted_by=None)
        cls.loc_type = LocationType.objects.create(domain=cls.domain, name='city')

    def setUp(self):
        self.client.login(username='archive-loc-admin', password='password')

    def test_archive_get_is_rejected(self):
        location = make_loc('archive-get', type=self.loc_type, domain=self.domain)
        response = self.client.get(reverse('archive_location', args=[self.domain, location.location_id]))
        assert response.status_code == 405
        location.refresh_from_db()
        assert not location.is_archived

    def test_archive_post(self):
        location = make_loc('archive-post', type=self.loc_type, domain=self.domain)
        response = self.client.post(reverse('archive_location', args=[self.domain, location.location_id]))
        assert response.status_code == 200
        location.refresh_from_db()
        assert location.is_archived

    def test_unarchive_get_is_rejected(self):
        location = make_loc('unarchive-get', type=self.loc_type, domain=self.domain, is_archived=True)
        response = self.client.get(reverse('unarchive_location', args=[self.domain, location.location_id]))
        assert response.status_code == 405
        location.refresh_from_db()
        assert location.is_archived

    def test_unarchive_post(self):
        location = make_loc('unarchive-post', type=self.loc_type, domain=self.domain, is_archived=True)
        response = self.client.post(reverse('unarchive_location', args=[self.domain, location.location_id]))
        assert response.status_code == 200
        location.refresh_from_db()
        assert not location.is_archived


@pytest.mark.parametrize('redirect, expected', [
    ('/a/test-domain/settings/', '/a/test-domain/settings/'),
    ('https://example.com/', None),
    (None, None),
])
def test_unassign_users_redirect(redirect, expected):
    data = {'redirect': redirect} if redirect is not None else {}
    request = RequestFactory().post('/a/test-domain/settings/locations/unassign_users/', data)
    view = inspect.unwrap(unassign_users)
    with (
        mock.patch('corehq.apps.locations.views.get_users_assigned_to_locations', return_value=[]),
        mock.patch('corehq.apps.locations.views.messages'),
    ):
        response = view(request, 'test-domain')
    if expected is None:
        expected = reverse('users_default', args=['test-domain'])
    assert response.status_code == 302
    assert response['Location'] == expected
