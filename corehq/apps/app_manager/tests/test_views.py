import base64
import doctest
import json
import re
from contextlib import contextmanager
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from corehq import privileges
from corehq.apps.app_manager.exceptions import XFormValidationError
from corehq.apps.app_manager.models import (
    AdvancedModule,
    Application,
    ConditionalCaseUpdate,
    FormDatum,
    FormLink,
    Module,
    ReportModule,
    ShadowModule,
    SortElement,
)
from corehq.apps.app_manager.tests.util import add_build, get_simple_form
from corehq.apps.app_manager.views import (
    AppCaseSummaryView,
    AppFormSummaryView,
)
from corehq.apps.app_manager.views.forms import (
    _get_form_links,
    _get_linkable_forms_context,
    get_apps_modules,
)
from corehq.apps.builds.models import BuildSpec
from corehq.apps.case_search.models import CaseSearchEndpoint
from corehq.apps.domain.models import Domain
from corehq.apps.es.apps import app_adapter
from corehq.apps.es.tests.utils import es_test
from corehq.apps.linked_domain.applications import create_linked_app
from corehq.apps.users.models import HQApiKey, WebUser
from corehq.tests.util.forms import csrf_client, submit_form
from corehq.util.test_utils import (
    flag_disabled,
    flag_enabled,
    has_permissions,
    timelimit,
)

from .app_factory import AppFactory
from .test_form_versioning import INVALID_TEMPLATE

User = get_user_model()


class ViewsBase(TestCase):
    domain = 'test-views-base'
    username = 'dolores.umbridge'
    password = 'bumblesn0re'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.domain_obj = Domain.get_or_create_with_name(
            cls.domain,
            is_active=True,
        )
        cls.build = add_build(version='2.7.0', build_number=20655)

        cls.user = WebUser.create(
            cls.domain,
            cls.username,
            cls.password,
            created_by=None,
            created_via=None,
            is_active=True,
        )
        cls.user.is_superuser = True
        cls.user.save()

    @classmethod
    def tearDownClass(cls):
        cls.user.delete(cls.domain, deleted_by=None)
        cls.build.delete()
        cls.domain_obj.delete()
        super().tearDownClass()


@flag_enabled('CUSTOM_PROPERTIES')
@patch('corehq.apps.app_manager.models.forms.validate_xform', return_value=None)
@es_test(requires=[app_adapter], setup_class=True)
class TestViews(ViewsBase):
    domain = 'app-manager-testviews-domain'
    username = 'cornelius'
    password = 'fudge'

    def setUp(self):
        self.app = Application.new_app(self.domain, "TestApp")
        self.app.build_spec = BuildSpec.from_string('2.7.0/latest')
        self.client.login(username=self.username, password=self.password)

    def tearDown(self):
        if self.app._id:
            self.app.delete()

    def test_download_file_bad_xform_404(self, mock):
        '''
        This tests that the `download_file` view returns
        HTTP code 404 for XML that cannot be generated...
        in some sense it does not exist.
        '''

        module = self.app.add_module(Module.new_module("Module0", "en"))

        # These builds are checked in to the repo for use in tests
        build1 = {'version': '1.2.0', 'build_number': 7106}
        build2 = {'version': '2.7.0', 'build_number': 20655}

        add_build(**build1)
        add_build(**build2)

        self.app.new_form(module.id, name="Form0-0", lang="en")
        self.app.save()

        mock.side_effect = XFormValidationError('')
        response = self.client.get(reverse('app_download_file', kwargs=dict(domain=self.domain,
                                                                            app_id=self.app.get_id,
                                                                            path='modules-0/forms-0.xml')))
        self.assertEqual(response.status_code, 404)

    def _post_custom_base_url(self, custom_base_url):
        self.app.save()
        response = self.client.post(
            reverse('edit_app_attr', args=[self.domain, self.app._id, 'all']),
            json.dumps({'hq': {'custom_base_url': custom_base_url}}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        return Application.get(self.app._id)

    @flag_disabled('CUSTOM_APP_BASE_URL')
    def test_edit_app_attr_ignores_custom_base_url_without_toggle(self, mock):
        app = self._post_custom_base_url('https://custom.example.org')
        self.assertIsNone(app.custom_base_url)

    @flag_enabled('CUSTOM_APP_BASE_URL')
    def test_edit_app_attr_sets_custom_base_url_with_toggle(self, mock):
        app = self._post_custom_base_url('https://custom.example.org')
        self.assertEqual(app.custom_base_url, 'https://custom.example.org')

    def test_edit_commcare_profile(self, mock):
        app2 = Application.new_app(self.domain, "TestApp2")
        app2.save()
        self.addCleanup(lambda: Application.get_db().delete_doc(app2.id))
        data = {
            "custom_properties": {
                "random": "value",
                "another": "value"
            }
        }

        response = self.client.post(reverse('edit_commcare_profile', args=[self.domain, app2._id]),
                                    json.dumps(data),
                                    content_type='application/json')

        content = json.loads(response.content)
        custom_properties = content["changed"]["custom_properties"]

        self.assertEqual(custom_properties["random"], "value")
        self.assertEqual(custom_properties["another"], "value")

        data = {
            "custom_properties": {
                "random": "changed",
            }
        }

        response = self.client.post(reverse('edit_commcare_profile', args=[self.domain, app2._id]),
                                    json.dumps(data),
                                    content_type='application/json')

        content = json.loads(response.content)
        custom_properties = content["changed"]["custom_properties"]

        self.assertEqual(custom_properties["random"], "changed")

    def _test_status_codes(self, names, kwargs, follow=False):
        for name in names:
            response = self.client.get(reverse(name, kwargs=kwargs), follow=follow)
            self.assertEqual(response.status_code, 200)

    def _json_content_from_get(self, name, kwargs, data={}):
        response = self.client.get(reverse(name, kwargs=kwargs), data)
        self.assertEqual(response.status_code, 200)
        return json.loads(response.content)

    def _send_to_es(self, app):
        app_adapter.index(app, refresh=True)

    @timelimit(90)
    @patch('corehq.apps.app_manager.views.formdesigner.form_has_submissions', return_value=True)
    def test_basic_app(self, mock1, mock2):
        module = self.app.add_module(Module.new_module("Module0", "en"))
        form = self.app.new_form(module.id, "Form0", "en", attachment=get_simple_form(xmlns='xmlns-0.0'))
        self.app.save()
        self._send_to_es(self.app)

        kwargs = {
            'domain': self.domain,
            'app_id': self.app.id,
        }
        self._test_status_codes([
            'view_app',
            'release_manager',
            AppCaseSummaryView.urlname,
            AppFormSummaryView.urlname,
        ], kwargs)

        build = self.app.make_build()
        build.save()
        self._send_to_es(build)

        content = self._json_content_from_get('current_app_version', {
            'domain': self.domain,
            'app_id': self.app.id,
        })
        self.assertEqual(content['currentVersion'], 1)
        self.app.save()
        self._send_to_es(self.app)

        content = self._json_content_from_get('current_app_version', {
            'domain': self.domain,
            'app_id': self.app.id,
        })
        self.assertEqual(content['currentVersion'], 2)

        content = self._json_content_from_get('paginate_releases', {
            'domain': self.domain,
            'app_id': self.app.id,
        }, {'limit': 5})
        self.assertEqual(len(content['apps']), 1)
        content = content['apps'][0]
        self.assertEqual(content['copy_of'], self.app.id)

        kwargs['module_unique_id'] = module.unique_id
        self._test_status_codes(['view_module'], kwargs)

        del kwargs['module_unique_id']
        kwargs['form_unique_id'] = form.unique_id
        self._test_status_codes(['view_form', 'form_source'], kwargs)

        mock2.side_effect = XFormValidationError('')
        bad_form = self.app.new_form(module.id, "Form1", "en",
                                     attachment=INVALID_TEMPLATE.format(xmlns='xmlns-0.0'))
        kwargs['form_unique_id'] = bad_form.unique_id
        self.app.save()
        self._test_status_codes(['view_form', 'form_source'], kwargs)

        bad_form = self.app.new_form(module.id, "Form1", "en",
                                     attachment="this is not xml")
        kwargs['form_unique_id'] = bad_form.unique_id
        self.app.save()
        self._test_status_codes(['view_form', 'form_source'], kwargs)

    def test_advanced_module(self, mock):
        module = self.app.add_module(AdvancedModule.new_module("Module0", "en"))
        self.app.save()
        self._test_status_codes(['view_module'], {
            'domain': self.domain,
            'app_id': self.app.id,
            'module_unique_id': module.unique_id,
        })

    def test_report_module(self, mockh):
        module = self.app.add_module(ReportModule.new_module("Module0", "en"))
        self.app.save()
        self._test_status_codes(['view_module'], {
            'domain': self.domain,
            'app_id': self.app.id,
            'module_unique_id': module.unique_id,
        })

    def test_shadow_module(self, mockh):
        module = self.app.add_module(ShadowModule.new_module("Module0", "en"))
        self.app.save()
        self._test_status_codes(['view_module'], {
            'domain': self.domain,
            'app_id': self.app.id,
            'module_unique_id': module.unique_id,
        })

    def test_default_new_app(self, mock):
        response = self.client.get(reverse('default_new_app', kwargs={
            'domain': self.domain,
        }), follow=False)

        self.assertEqual(response.status_code, 302)
        redirect_location = response['Location']
        [app_id] = re.compile(r'[a-fA-F0-9]{32}').findall(redirect_location)
        expected = '/apps/view/{}/'.format(app_id)
        self.assertTrue(redirect_location.endswith(expected))
        self.addCleanup(lambda: Application.get_db().delete_doc(app_id))

    def test_get_apps_modules(self, mock):
        with apps_modules_setup(self):
            apps_modules = get_apps_modules(self.domain)

            names = sorted([a['name'] for a in apps_modules])
            self.assertEqual(
                names, ['OtherApp', 'TestApp'],
                'get_apps_modules should only return normal Applications'
            )
            self.assertTrue(
                all(len(app['modules']) == 1 for app in apps_modules),
                'Each app should only have one module'
            )
            self.assertEqual(
                apps_modules[0]['modules'][0]['name'], 'Module0',
                'Module name should be translated'
            )

    def test_get_apps_modules_doc_types(self, mock):
        with apps_modules_setup(self):
            apps_modules = get_apps_modules(
                self.domain, app_doc_types=('Application', 'LinkedApplication')
            )
            names = sorted([a['name'] for a in apps_modules])
            self.assertEqual(names, ['LinkedApp', 'OtherApp', 'TestApp'])

    def test_form_linking_context(self, _):
        factory = AppFactory(build_version='2.9.0')
        m0, m0f0 = factory.new_basic_module('m0', 'frog')
        m1, m2f0 = factory.new_basic_module('m1', 'frog')
        m1.case_details.short.multi_select = True
        # shadow module
        factory.new_shadow_module('m2', m0, with_form=False)
        # module with different case type
        factory.new_basic_module('m3', 'rabbit')

        linkables = _get_linkable_forms_context(m0, factory.app.langs)
        self.assertEqual(linkables, [
            {
                'allow_manual_linking': False,
                'auto_link': True,
                'name': 'm0 module',
                'unique_id': 'm0_module'
            },
            {
                'allow_manual_linking': True,
                'auto_link': True,
                'name': 'm0 module > m0 form 0',
                'unique_id': 'm0_module.m0_form_0'
            },
            {
                'allow_manual_linking': False,
                'auto_link': True,
                'name': 'm1 module',
                'unique_id': 'm1_module'
            },
            {
                'allow_manual_linking': True,
                'auto_link': True,
                'name': 'm1 module > m1 form 0',
                'unique_id': 'm1_module.m1_form_0'
            },
            {
                'allow_manual_linking': False,
                'auto_link': True,
                'name': 'm2 module',
                'unique_id': 'm2_module'
            },
            {
                'allow_manual_linking': True,
                'auto_link': True,
                'name': 'm2 module > m0 form 0',
                'unique_id': 'm2_module.m0_form_0'
            },
            {
                'allow_manual_linking': False,
                'auto_link': True,
                'name': 'm3 module',
                'unique_id': 'm3_module'
            },
            {
                'allow_manual_linking': True,
                'auto_link': False,  # can't autolink to a form with a different case type
                'name': 'm3 module > m3 form 0',
                'unique_id': 'm3_module.m3_form_0'
            }
        ])

    def test_form_linking_context_multi_select(self, _):
        factory = AppFactory(build_version='2.9.0')
        factory.new_basic_module('m0', 'frog')

        m1, m2f0 = factory.new_basic_module('m1', 'frog')
        m1.case_details.short.multi_select = True

        linkables = _get_linkable_forms_context(m1, factory.app.langs)

        # no auto linking allowed
        self.assertEqual(linkables, [
            {
                'allow_manual_linking': False,
                'auto_link': True,
                'name': 'm0 module',
                'unique_id': 'm0_module'
            },
            {
                'allow_manual_linking': True,
                'auto_link': False,
                'name': 'm0 module > m0 form 0',
                'unique_id': 'm0_module.m0_form_0'
            },
            {
                'allow_manual_linking': False,
                'auto_link': True,
                'name': 'm1 module',
                'unique_id': 'm1_module'
            },
            {
                'allow_manual_linking': True,
                'auto_link': False,
                'name': 'm1 module > m1 form 0',
                'unique_id': 'm1_module.m1_form_0'
            },
        ])

    def test_form_links_context(self, _):
        self.maxDiff = None
        factory = AppFactory(build_version='2.9.0')
        m0, m0f0 = factory.new_basic_module('m0', 'frog')
        m1, m1f0 = factory.new_basic_module('m1', 'frog')
        m0f0.form_links = [
            FormLink(xpath="true()", form_id=m1f0.unique_id, form_module_id=m1.unique_id, datums=[
                FormDatum(name="case_id", xpath="instance('commcaresession')/session/data/case_id")
            ]),
            FormLink(xpath="true()", form_id=m1f0.unique_id),
            FormLink(xpath="true()", form_id="DELETED_ID"),  # this won't appear in the context
            FormLink(module_unique_id=m1.unique_id),
        ]
        links = _get_form_links(factory.app, m0f0)
        self.assertEqual(links, [
            {
                'datums': [
                    {
                        'doc_type': 'FormDatum',
                        'name': 'case_id',
                        'xpath': "instance('commcaresession')/session/data/case_id"
                    }
                ],
                'doc_type': 'FormLink',
                'form_id': 'm1_form_0',
                'form_module_id': 'm1_module',
                'module_unique_id': None,
                'uniqueId': 'm1_module.m1_form_0',
                'xpath': 'true()'
            },
            # legacy data still produced the correct uniqueId
            {
                'datums': [],
                'doc_type': 'FormLink',
                'form_id': 'm1_form_0',
                'form_module_id': None,
                'module_unique_id': None,
                'uniqueId': 'm1_module.m1_form_0',
                'xpath': 'true()'
            },
            {
                'datums': [],
                'doc_type': 'FormLink',
                'form_id': None,
                'form_module_id': None,
                'module_unique_id': 'm1_module',
                'uniqueId': 'm1_module',
                'xpath': None
            }
        ])

    def test_copy_regular_app(self, _):
        other_domain = Domain.get_or_create_with_name('other-domain', is_active=True)
        self.addCleanup(other_domain.delete)

        module = self.app.add_module(Module.new_module("Module0", "en"))
        self.app.new_form(module.id, "Form0", "en", attachment=get_simple_form(xmlns='xmlns-0.0'))
        self.app.save()

        copy_data = {
            'app': self.app.id,
            'domain': other_domain.name,
            'name': 'Copy App',
            'linked': False,
        }
        response = self.client.post(reverse('copy_app', args=[self.domain]), copy_data)
        self.assertEqual(response.status_code, 302)

        copied_app = other_domain.full_applications()[0]
        self.assertEqual(copied_app.name, 'Copy App')
        self.assertEqual(copied_app.doc_type, 'Application')

        copied_module = copied_app.modules[0]
        copied_form = list(copied_module.get_forms())[0]
        self.assertEqual(copied_module.name['en'], "Module0")
        self.assertEqual(copied_form.name['en'], "Form0")

        copied_app.delete()

    def test_copy_linked_app_to_different_domain(self, _):
        other_domain = Domain.get_or_create_with_name('other-domain', is_active=True)
        self.addCleanup(other_domain.delete)

        module = self.app.add_module(Module.new_module("Module0", "en"))
        self.app.new_form(module.id, "Form0", "en", attachment=get_simple_form(xmlns='xmlns-0.0'))
        self.app.save()
        build = self.app.make_build()
        build.is_released = True
        build.save()

        copy_data = {
            'app': self.app.id,
            'domain': other_domain.name,
            'name': 'Linked App',
            'linked': True,
            'build_id': build.id,
        }
        with patch('corehq.apps.app_manager.forms.can_domain_access_linked_domains', return_value=True):
            response = self.client.post(reverse('copy_app', args=[self.domain]), copy_data)
        self.assertEqual(response.status_code, 302)

        linked_app = other_domain.full_applications()[0]
        self.assertEqual(linked_app.name, 'Linked App')
        self.assertEqual(linked_app.doc_type, 'LinkedApplication')

        linked_module = linked_app.modules[0]
        linked_form = list(linked_module.get_forms())[0]
        self.assertEqual(linked_module.name['en'], "Module0")
        self.assertEqual(linked_form.name['en'], "Form0")

        linked_app.delete()

    def test_cannot_copy_linked_app_to_same_domain(self, _):
        module = self.app.add_module(Module.new_module("Module0", "en"))
        self.app.new_form(module.id, "Form0", "en", attachment=get_simple_form(xmlns='xmlns-0.0'))
        self.app.save()
        build = self.app.make_build()
        build.is_released = True
        build.save()

        copy_data = {
            'app': self.app.id,
            'domain': self.domain,
            'name': 'Same Domain Link',
            'linked': True,
            'build_id': build.id,
        }
        with patch('corehq.apps.app_manager.forms.can_domain_access_linked_domains', return_value=True):
            response = self.client.post(reverse('copy_app', args=[self.domain]), copy_data)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            ['Creating linked app failed. '
             'You cannot create a linked app in the same project space as the upstream app.'],
            [m.message for m in response.wsgi_request._messages]
        )

    def test_copy_regular_app_toggles(self, _):
        other_domain = Domain.get_or_create_with_name('other-domain', is_active=True)
        self.addCleanup(other_domain.delete)

        module = self.app.add_module(Module.new_module("Module0", "en"))
        self.app.new_form(module.id, "Form0", "en", attachment=get_simple_form(xmlns='xmlns-0.0'))
        self.app.save()

        from corehq.toggles import NAMESPACE_DOMAIN, StaticToggle, TAG_INTERNAL
        from corehq.toggles.shortcuts import set_toggle

        TEST_TOGGLE = StaticToggle(
            'test_toggle',
            'This is for tests',
            TAG_INTERNAL,
            [NAMESPACE_DOMAIN],
        )
        set_toggle(TEST_TOGGLE.slug, other_domain.name, False, namespace=NAMESPACE_DOMAIN)
        copy_data = {
            'app': self.app.id,
            'domain': other_domain.name,
            'name': 'Copy App',
            'toggles': 'test_toggle',
        }
        with patch('corehq.toggles.all_toggles_by_name', return_value={'test_toggle': TEST_TOGGLE}):
            self.client.post(reverse('copy_app', args=[self.domain]), copy_data)
        self.assertFalse(TEST_TOGGLE.enabled(other_domain.name))


@contextmanager
def apps_modules_setup(test_case):
    """
    Additional setUp and tearDown for get_apps_modules tests
    """
    test_case.app.add_module(Module.new_module("Module0", "en"))
    test_case.app.save()

    test_case.other_app = Application.new_app(test_case.domain, "OtherApp")
    test_case.other_app.add_module(Module.new_module("Module0", "en"))
    test_case.other_app.save()

    test_case.deleted_app = Application.new_app(test_case.domain, "DeletedApp")
    test_case.deleted_app.add_module(Module.new_module("Module0", "en"))
    test_case.deleted_app.save()
    test_case.deleted_app.delete_app()
    test_case.deleted_app.save()  # delete_app() changes doc_type. This save() saves that.

    test_case.linked_app = create_linked_app(test_case.domain, test_case.app.id,
                                             test_case.domain, 'LinkedApp')
    try:
        yield
    finally:
        Application.get_db().delete_doc(test_case.linked_app.id)
        Application.get_db().delete_doc(test_case.deleted_app.id)
        Application.get_db().delete_doc(test_case.other_app.id)


@patch('corehq.apps.app_manager.models.forms.validate_xform', return_value=None)
@es_test(requires=[app_adapter], setup_class=True)
class TestViewGeneric(ViewsBase):
    domain = 'test-view-generic'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.app = Application.new_app(cls.domain, "TestApp")
        cls.app.build_spec = BuildSpec.from_string('2.7.0/latest')
        cls.module = cls.app.add_module(Module.new_module("Module0", "en"))
        cls.form = cls.app.new_form(
            cls.module.id, "Form0", "en",
            attachment=get_simple_form(xmlns='xmlns-0.0'))
        cls.app.save()
        app_adapter.index(cls.app, refresh=True)  # Send to ES

    def setUp(self):
        self.client.login(username=self.username, password=self.password)

    @classmethod
    def tearDownClass(cls):
        cls.app.delete()
        super().tearDownClass()

    def test_view_app(self, mock1):
        url = reverse('view_app', kwargs={
            'domain': self.domain,
            'app_id': self.app.id,
        })
        response = self.client.get(url)
        assert response.status_code == 200
        assert set(response.context.keys()) >= self.expected_keys_app

    def test_view_module(self, mock1):
        url = reverse('view_module', kwargs={
            'domain': self.domain,
            'app_id': self.app.id,
            'module_unique_id': self.module.unique_id,
        })
        response = self.client.get(url)
        assert response.status_code == 200
        assert set(response.context.keys()) >= self.expected_keys_module

    def test_view_module_legacy(self, mock1):
        url = reverse('view_module_legacy', kwargs={
            'domain': self.domain,
            'app_id': self.app.id,
            'module_id': self.module.id,
        })
        response = self.client.get(url)
        assert response.status_code == 200
        assert set(response.context.keys()) >= self.expected_keys_module

    def test_view_form(self, mock1):
        url = reverse('view_form', kwargs={
            'domain': self.domain,
            'app_id': self.app.id,
            'form_unique_id': self.form.unique_id,
        })
        response = self.client.get(url)
        assert response.status_code == 200
        assert set(response.context.keys()) >= self.expected_keys_form

    def test_view_form_legacy(self, mock1):
        url = reverse('view_form_legacy', kwargs={
            'domain': self.domain,
            'app_id': self.app.id,
            'module_id': self.module.id,
            'form_id': self.form.id,
        })
        response = self.client.get(url)
        assert response.status_code == 200
        assert set(response.context.keys()) >= self.expected_keys_form

    expected_keys_app = {
        'None', 'perms', 'practice_users', 'EULA_COMPLIANCE', 'bulk_ui_translation_form',
        'latest_released_version', 'show_live_preview', 'can_view_app_diff', 'bulk_app_translation_form',
        'sms_contacts', 'DEFAULT_MESSAGE_LEVELS', 'PRIVACY_EMAIL', 'user', 'privileges',
        'MAPBOX_ACCESS_TOKEN', 'release_manager', 'can_send_sms', 'tabs', 'base_template',
        'STATIC_URL', 'tab', 'smart_lang_display_enabled', 'latest_commcare_version', 'MEDIA_URL', 'element_id',
        'app', 'prompt_settings_url', 'is_remote_app', 'show_biometric', 'linked_name',
        'selected_form', 'module', 'MINIMUM_PASSWORD_LENGTH', 'MINIMUM_ZXCVBN_SCORE',
        'SUPPORT_EMAIL', 'app_view_options', 'show_advanced', 'role_version', 'custom_assertions',
        'is_app_settings_page', 'domain_names', 'ANALYTICS_CONFIG',
        'csrf_token', 'LANGUAGE_CODE', 'app_name', 'sub', 'is_saas_environment', 'js_entry',
        'selected_module', 'add_ons_layout', 'is_dimagi_environment', 'TIME_ZONE', 'env', 'add_ons',
        'show_shadow_forms', 'can_edit_apps', 'ANALYTICS_IDS', 'active_tab', 'current_url_name',
        'show_release_mode', 'application_profile_url', 'linkable_domains', 'domain_links',
        'show_all_projects_link', 'releases_active', 'settings_active', 'menu', 'allow_report_an_issue', 'app_id',
        'INVOICING_CONTACT_EMAIL', 'False', 'IS_DOMAIN_BILLING_ADMIN', 'translations',
        'SALES_EMAIL', 'linked_version', 'confirm', 'show_report_modules', 'lang', 'can_view_cloudcare',
        'title_block', 'CUSTOM_LOGO_URL', 'items', 'request', 'messages', 'build_profile_access', 'form', 'error',
        'alerts', 'prompt_settings_form', 'submenu', 'domain', 'metrics_domain', 'enable_update_prompts',
        'show_shadow_modules', 'sentry', 'bulk_ui_translation_upload', 'toggles_dict', 'True', 'full_name',
        'latest_build_id', 'previews_dict', 'copy_app_form', 'show_status_page', 'is_linked_app',
        'show_shadow_module_v1', 'use_bootstrap5', 'limit_to_linked_domains', 'add_ons_privileges',
        'LANGUAGE_BIDI', 'page_title_block', 'LANGUAGES', 'block', 'app_subset',
        'restrict_domain_creation', 'login_template', 'enterprise_mode',
        'commcare_hq_names', 'langs', 'title_context_block', 'timezone', 'has_mobile_workers',
        'multimedia_state', 'bulk_app_translation_upload', 'show_training_modules', 'forloop', 'secure_cookies',
        'IS_ANALYTICS_ENVIRONMENT', 'module_type', 'icon_class', 'form_submit_history_url', 'btn_style',
        'ACCOUNTS_EMAIL', 'all_add_ons_enabled', 'CHATBOT_ID', 'CHATBOT_TOKEN'
    }

    expected_keys_module = {
        'show_advanced', 'session_endpoints_enabled', 'show_advanced_settings', 'toggles_dict',
        'show_release_mode', 'linked_name', 'linked_version', 'latest_commcare_version',
        'nav_menu_media_specifics', 'user', 'TIME_ZONE', 'domain', 'metrics_domain', 'module_brief', 'timezone',
        'active_tab', 'data_registry_enabled', 'confirm', 'messages', 'releases_active', 'show_status_page',
        'show_search_workflow', 'data_registries', 'label', 'forloop', 'show_shadow_modules',
        'SUPPORT_EMAIL', 'valid_parents_for_child_module', 'parent_case_modules', 'js_entry',
        'current_url_name', 'LANGUAGE_BIDI', 'DEFAULT_MESSAGE_LEVELS', 'show_report_modules',
        'app_id', 'request', 'MINIMUM_PASSWORD_LENGTH', 'type', 'is_saas_environment', 'show_all_projects_link',
        'enterprise_mode', 'csrf_token', 'is_dimagi_environment', 'domain_names',
        'IS_DOMAIN_BILLING_ADMIN', 'tabs', 'perms', 'show_training_modules', 'AUDIO_LABEL', 'app',
        'show_shadow_module_v1', 'practice_users', 'add_ons', 'module_custom_icon', 'SALES_EMAIL', 'domain_links',
        'app_subset', 'show_biometric', 'case_list_form_options', 'MINIMUM_ZXCVBN_SCORE', 'ICON_LABEL', 'app_name',
        'linkable_domains', 'alerts', 'show_shadow_forms', 'data_registry_workflow_choices', 'use_bootstrap5',
        'title_block', 'login_template', 'base_template', 'MEDIA_URL', 'lang', 'show_live_preview',
        'edit_name_url', 'case_types', 'js_options', 'privileges',
        'settings_active', 'commcare_hq_names', 'add_ons_layout', 'limit_to_linked_domains', 'module', 'True',
        'multimedia', 'MAPBOX_ACCESS_TOKEN', 'all_case_modules', 'LANGUAGES',
        'allow_report_an_issue', 'ANALYTICS_CONFIG', 'custom_icon', 'page_title_block', 'INVOICING_CONTACT_EMAIL',
        'form', 'error', 'previews_dict', 'copy_app_form', 'LANGUAGE_CODE', 'menu', 'add_ons_privileges',
        'shadow_parent', 'restrict_domain_creation', 'PRIVACY_EMAIL',
        'custom_assertions', 'form_endpoint_options', 'title_context_block', 'secure_cookies',
        'langs', 'details', 'None', 'CUSTOM_LOGO_URL', 'selected_form', 'slug', 'env', 'False', 'id',
        'ANALYTICS_IDS', 'STATIC_URL', 'selected_module', 'role_version', 'EULA_COMPLIANCE', 'sentry',
        'case_list_form_not_allowed_reasons', 'child_module_enabled', 'block', 'IS_ANALYTICS_ENVIRONMENT',
        'formats_supporting_case_list_optimizations', 'module_type', 'icon_class', 'form_submit_history_url',
        'btn_style', 'ACCOUNTS_EMAIL', 'CHATBOT_ID', 'CHATBOT_TOKEN'
    }

    expected_keys_form = {
        'show_advanced', 'is_module_filter_enabled', 'session_endpoints_enabled', 'toggles_dict',
        'show_release_mode', 'linked_name', 'linked_version', 'latest_commcare_version',
        'nav_menu_media_specifics', 'user', 'TIME_ZONE', 'domain', 'metrics_domain', 'case_config_options',
        'timezone', 'root_requires_same_case', 'active_tab', 'confirm', 'messages', 'releases_active',
        'show_status_page', 'form_filter_patterns', 'form_workflows', 'label', 'forloop',
        'SUPPORT_EMAIL', 'current_url_name', 'LANGUAGE_BIDI', 'DEFAULT_MESSAGE_LEVELS', 'show_report_modules',
        'xform_languages', 'app_id', 'request', 'allow_usercase', 'MINIMUM_PASSWORD_LENGTH', 'type',
        'is_saas_environment', 'show_all_projects_link', 'enterprise_mode', 'module_is_multi_select', 'csrf_token',
        'nav_form', 'xform_validation_errored', 'allow_form_filtering',
        'is_dimagi_environment', 'domain_names', 'IS_DOMAIN_BILLING_ADMIN', 'tabs', 'perms', 'js_entry',
        'show_training_modules', 'AUDIO_LABEL', 'show_shadow_module_v1', 'practice_users', 'add_ons', 'app',
        'module_custom_icon', 'custom_instances', 'SALES_EMAIL', 'domain_links', 'form_errors', 'app_subset',
        'show_biometric', 'MINIMUM_ZXCVBN_SCORE', 'ICON_LABEL', 'app_name', 'linkable_domains', 'alerts',
        'show_shadow_forms', 'use_bootstrap5', 'form_custom_icon', 'title_block', 'login_template',
        'base_template', 'MEDIA_URL', 'lang', 'show_live_preview',
        'edit_name_url', 'privileges', 'settings_active', 'commcare_hq_names', 'add_ons_layout',
        'limit_to_linked_domains', 'module', 'is_case_list_form', 'True', 'multimedia', 'MAPBOX_ACCESS_TOKEN',
        'xform_validation_missing', 'LANGUAGES', 'allow_report_an_issue',
        'ANALYTICS_CONFIG', 'is_training_module', 'custom_icon', 'page_title_block', 'INVOICING_CONTACT_EMAIL',
        'form', 'error', 'previews_dict', 'copy_app_form', 'LANGUAGE_CODE', 'menu', 'add_ons_privileges',
        'restrict_domain_creation', 'PRIVACY_EMAIL',
        'is_allowed_to_be_release_notes_form', 'custom_assertions', 'title_context_block', 'id',
        'secure_cookies', 'langs', 'None', 'CUSTOM_LOGO_URL', 'allow_form_copy', 'selected_form', 'slug',
        'env', 'False', 'ANALYTICS_IDS', 'STATIC_URL', 'selected_module', 'role_version', 'allow_usercase',
        'module_loads_registry_case', 'EULA_COMPLIANCE', 'sentry', 'show_shadow_modules',
        'block', 'IS_ANALYTICS_ENVIRONMENT', 'module_type', 'icon_class', 'case_property_warning',
        'form_submit_history_url', 'btn_style', 'ACCOUNTS_EMAIL', 'CHATBOT_ID', 'CHATBOT_TOKEN'
    }


class TestModuleViewsBase(ViewsBase):
    domain = 'test-module-views'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        factory = AppFactory(domain=cls.domain)
        cls.app = factory.app
        cls.module = factory.new_basic_module('open_case', 'house', with_form=False)
        cls.app.save()

    @classmethod
    def tearDownClass(cls):
        cls.app.delete()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.client.login(username=self.username, password=self.password)


class TestEditModuleDetailScreens(TestModuleViewsBase):
    def _post_case_search_endpoint(self, endpoint_id):
        url = reverse('edit_module_detail_screens', kwargs={
            'domain': self.app.domain,
            'app_id': self.app.id,
            'module_unique_id': self.module.unique_id,
        })
        return self.client.post(url, {
            "type": "case",
            "search_properties": json.dumps({
                "properties": [{"name": "name", "label": "Name"}],
                "default_properties": [],
                "custom_sort_properties": [],
                "case_search_endpoint_id": endpoint_id,
            }),
        })

    @flag_enabled("CASE_SEARCH_ENDPOINTS")
    def test_case_search_endpoint_in_domain(self):
        endpoint = CaseSearchEndpoint.objects.create(domain=self.domain, name='mine')
        self.addCleanup(endpoint.delete)

        response = self._post_case_search_endpoint(endpoint.id)

        assert response.status_code == 200
        module = Application.get(self.app.id).get_module_by_unique_id(self.module.unique_id)
        assert module.search_config.case_search_endpoint_id == endpoint.id

    @flag_enabled("CASE_SEARCH_ENDPOINTS")
    def test_case_search_endpoint_in_other_domain_is_rejected(self):
        endpoint = CaseSearchEndpoint.objects.create(domain='other-domain', name='theirs')
        self.addCleanup(endpoint.delete)

        response = self._post_case_search_endpoint(endpoint.id)

        assert response.status_code == 400

    @flag_enabled("CASE_SEARCH_ENDPOINTS")
    def test_inactive_case_search_endpoint_is_rejected(self):
        endpoint = CaseSearchEndpoint.objects.create(
            domain=self.domain, name='inactive', is_active=False)
        self.addCleanup(endpoint.delete)

        response = self._post_case_search_endpoint(endpoint.id)

        assert response.status_code == 400

    @flag_enabled("CASE_SEARCH_ENDPOINTS")
    def test_non_numeric_case_search_endpoint_is_rejected(self):
        response = self._post_case_search_endpoint("not-a-number")

        assert response.status_code == 400

    def test_edit_module_detail_screens(self, *args):
        url = reverse('edit_module_detail_screens', kwargs={
            'domain': self.app.domain,
            'app_id': self.app.id,
            'module_unique_id': self.module.unique_id,
        })
        update_params = {
            "type": "case",
            "sort_elements": json.dumps([
                {
                    "field": "",
                    "type": "plain",
                    "direction": "ascending",
                    "blanks": "first",
                    "display": "First",
                    "sort_calculation": ""
                }
            ])
        }
        response = self.client.post(url, update_params)
        self.assertEqual(response.status_code, 200)

    @flag_enabled("SORT_CALCULATION_IN_CASE_LIST")
    def test_sort_property(self, *args):
        url = reverse('edit_module_detail_screens', kwargs={
            'domain': self.app.domain,
            'app_id': self.app.id,
            'module_unique_id': self.module.unique_id,
        })
        update_params = {
            "type": "case",
            "sort_elements": json.dumps([
                {
                    "field": "",
                    "type": "plain",
                    "direction": "ascending",
                    "blanks": "first",
                    "display": "First",
                    "sort_calculation": "now()"
                }
            ])
        }

        response = self.client.post(url, update_params)
        self.assertEqual(response.status_code, 200)

    @flag_enabled("SORT_CALCULATION_IN_CASE_LIST")
    def test_sort_property_validations(self, *args):
        url = reverse('edit_module_detail_screens', kwargs={
            'domain': self.app.domain,
            'app_id': self.app.id,
            'module_unique_id': self.module.unique_id,
        })
        update_params = {
            "type": "case",
            "sort_elements": json.dumps([
                {
                    "field": "",
                    "type": "plain",
                    "direction": "ascending",
                    "blanks": "first",
                    "display": "First",
                    "sort_calculation": ""
                }
            ])
        }
        response = self.client.post(url, update_params)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.content.decode('utf-8'), 'Sort property needs a property or a calculation')

    @flag_enabled("SORT_CALCULATION_IN_CASE_LIST")
    def test_sort_property_translations_retention(self):
        self.app = Application.get(self.app._id)
        self.app.modules[0].case_details.short.sort_elements = [
            SortElement(
                field='name',
                type='string',
                direction='ascending',
                blanks='first',
                display={'en': 'Name', 'hin': 'Naam'},
                sort_calculation=''
            ),
            SortElement(
                field='',
                type='int',
                direction='descending',
                blanks='last',
                display={'en': 'Age', 'hin': 'Umar'},
                sort_calculation='if(age>5,1,2)'
            )
        ]
        self.app.save()
        url = reverse('edit_module_detail_screens', kwargs={
            'domain': self.app.domain,
            'app_id': self.app.id,
            'module_unique_id': self.module.unique_id,
        })
        update_params = {
            "type": "case",
            "sort_elements": json.dumps([
                {
                    "field": "name",
                    "type": "string",
                    "direction": "ascending",
                    "blanks": "first",
                    "display": "Nameeee",
                    "sort_calculation": ""
                },
                {
                    "field": "",
                    "type": "int",
                    "direction": "descending",
                    "blanks": "first",
                    "display": "Ageee",
                    "sort_calculation": "if(age>5,1,2)"
                }
            ])
        }
        response = self.client.post(url, update_params)
        self.assertEqual(response.status_code, 200)
        app = Application.get(self.app._id)
        new_sort_elements = app.modules[0].case_details.short.sort_elements
        self.assertEqual(
            new_sort_elements[0].display,
            {'en': 'Nameeee', 'hin': 'Naam'}
        )
        self.assertEqual(
            new_sort_elements[1].display,
            {'en': 'Ageee', 'hin': 'Umar'}
        )


class TestDropUsercaseView(ViewsBase):
    domain = 'test-drop-usercase-view'

    def setUp(self):
        super().setUp()
        factory = AppFactory(domain=self.domain)
        __, form = factory.new_basic_module('m0', 'house')
        form.source = get_simple_form()
        AppFactory.form_uses_usercase(form, update={
            'name': ConditionalCaseUpdate(question_path='/data/question1'),
        })
        self.app = factory.app
        self.app.save()
        self.addCleanup(self.app.delete)
        self.url = reverse('drop_usercase', args=[self.domain, self.app.get_id])
        self.client.login(username=self.username, password=self.password)

    def _usercase_update(self):
        app = Application.get(self.app.get_id)
        return app.get_module(0).get_form(0).actions.usercase_update.update

    def test_get_is_rejected(self):
        response = self.client.get(self.url)
        assert response.status_code == 405
        assert list(self._usercase_update()) == ['name']

    def test_post_drops_usercase(self):
        response = self.client.post(self.url)
        assert response.status_code == 302
        assert self._usercase_update() == {}

    @es_test(requires=[app_adapter])
    @patch('corehq.apps.app_manager.models.forms.validate_xform', return_value=None)
    def test_button_on_form_page(self, validate_xform):
        client = csrf_client(self.username, self.password)
        form = self.app.get_module(0).get_form(0)
        # The button is offered when the project has lost the User Properties privilege
        with patch('corehq.apps.app_manager.views.forms.domain_has_privilege',
                   lambda domain, privilege: privilege != privileges.USERCASE):
            page = client.get(reverse('view_form', args=[self.domain, self.app.get_id, form.unique_id]))
        assert page.status_code == 200

        response = submit_form(client, page, 'Remove User Properties')

        assert response.status_code == 302
        assert self._usercase_update() == {}


@patch('corehq.apps.app_manager.views.apps.load_app_from_slug')
class TestAppFromTemplateView(ViewsBase):
    domain = 'test-app-from-template-view'

    def setUp(self):
        super().setUp()
        self.url = reverse('app_from_template', args=[self.domain, 'health'])
        self.client.login(username=self.username, password=self.password)

    def test_get_is_rejected(self, load_app_from_slug):
        response = self.client.get(self.url)
        assert response.status_code == 405
        load_app_from_slug.assert_not_called()

    def test_post_creates_app(self, load_app_from_slug):
        load_app_from_slug.return_value._id = 'abc123'
        response = self.client.post(self.url)
        assert response.status_code == 302
        load_app_from_slug.assert_called_once_with(self.domain, self.username, 'health')


class TestUpgradeShadowModuleView(ViewsBase):
    domain = 'test-upgrade-shadow-module-view'

    def setUp(self):
        super().setUp()
        factory = AppFactory(domain=self.domain)
        parent, __ = factory.new_basic_module('parent', 'house')
        factory.new_basic_module('child', 'house', parent_module=parent)
        shadow = factory.new_shadow_module('shadow', parent, with_form=False, shadow_module_version=1)
        self.app = factory.app
        self.app.save()
        self.addCleanup(self.app.delete)
        self.shadow_id = shadow.unique_id
        self.url = reverse('upgrade_shadow_module', args=[self.domain, self.app.get_id, self.shadow_id])
        self.client.login(username=self.username, password=self.password)

    def _shadow_module_version(self):
        app = Application.get(self.app.get_id)
        return app.get_module_by_unique_id(self.shadow_id).shadow_module_version

    def test_get_is_rejected(self):
        response = self.client.get(self.url)
        assert response.status_code == 405
        assert self._shadow_module_version() == 1

    def test_post_upgrades_module(self):
        response = self.client.post(self.url)
        assert response.status_code == 302
        assert self._shadow_module_version() == 2

    @es_test(requires=[app_adapter])
    def test_button_on_module_page(self):
        client = csrf_client(self.username, self.password)
        page = client.get(reverse('view_module', args=[self.domain, self.app.get_id, self.shadow_id]))
        assert page.status_code == 200

        response = submit_form(client, page, 'Upgrade to version 2')

        assert response.status_code == 302
        assert self._shadow_module_version() == 2


class TestDownloadCaseSummaryViewByAPIKey(TestCase):
    """Test that the DownloadCaseSummaryView can be accessed with an API key."""

    @classmethod
    def setUpClass(cls):
        # Set up a domain and an app.
        super().setUpClass()
        cls.domain = Domain(name="test-domain", is_active=True)
        cls.domain.save()
        cls.addClassCleanup(cls.domain.delete)

        cls.app = Application.new_app("test-domain", "TestApp")
        cls.app.save()
        cls.addClassCleanup(cls.app.delete)

        # Set up the cls.web_user: set password and give access to the cls.domain.
        # old_web_user = WebUser.get_by_username("test_user")
        # if old_web_user:
        #     old_web_user.delete(cls.domain.name, deleted_by=None)
        cls.web_user = WebUser.create(
            cls.domain.name, "test_user", "my_password", None, None, is_active=True
        )
        cls.addClassCleanup(cls.web_user.delete, None, None)

        # Generate an API key for the cls.web_user.
        cls.web_user_api_key = HQApiKey.objects.get_or_create(
            user=cls.web_user.get_django_user()
        )[0]
        cls.web_user_api_key.save()

        # The URL that tests in this class will use.
        cls.url = reverse(
            "download_case_summary",
            kwargs={"domain": cls.domain.name, "app_id": cls.app.get_id},
        )

    def _encode_basic_credentials(self, username, password):
        """Base64-encode a username and password."""
        return base64.b64encode(
            "{}:{}".format(username, password).encode("utf-8")
        ).decode("utf-8")

    @has_permissions(view_apps=True)
    def test_correct_api_key(self):
        """Sending a correct API key returns a response with the case summary file."""
        response = self.client.get(
            self.url,
            HTTP_AUTHORIZATION=f"ApiKey {self.web_user.username}:{self.web_user_api_key.plaintext_key}",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-type'], "application/vnd.ms-excel")

    @has_permissions(view_apps=True)
    def test_incorrect_api_key(self):
        """Sending an incorrect (or missing) API key returns a 401 response."""
        with self.subTest("Missing API key"):
            response = self.client.get(
                self.url, HTTP_AUTHORIZATION=f"ApiKey {self.web_user.username}:"
            )
            self.assertEqual(response.status_code, 401)

        with self.subTest("Missing username"):
            response = self.client.get(
                self.url, HTTP_AUTHORIZATION=f"ApiKey :{self.web_user_api_key.plaintext_key}"
            )
            self.assertEqual(response.status_code, 401)

        with self.subTest("Missing header"):
            response = self.client.get(self.url)
            self.assertEqual(response.status_code, 401)

        with self.subTest("Incorrect API key"):
            response = self.client.get(
                self.url,
                HTTP_AUTHORIZATION=f"ApiKey {self.web_user.username}:Incorrectkey",
            )
            self.assertEqual(response.status_code, 401)

    @has_permissions(view_apps=True)
    def test_already_authenticated_does_not_need_api_key(self):
        """If a user is already authenticated, then the user does not need to send an API key."""
        # Authenticate the user.
        self.client.force_login(self.web_user.get_django_user())

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-type'], "application/vnd.ms-excel")

    @has_permissions(view_apps=True)
    def test_unsupported_request_methods(self):
        """Test sending requests by unsupported HTTP methods to the view."""
        unsupported_methods = ["POST", "PUT", "PATCH", "DELETE"]
        for method_name in unsupported_methods:
            with self.subTest(method_name=method_name):
                request_method = getattr(self.client, method_name.lower())
                response = request_method(self.url)
                self.assertEqual(response.status_code, 405)

    @has_permissions(view_apps=True)
    def test_correct_credentials(self):
        """Sending valid or invalid username & password does not succeed."""
        with self.subTest("Valid credentials"):
            valid_credentials = self._encode_basic_credentials(
                self.web_user.username, "my_password"
            )
            response = self.client.get(
                self.url, HTTP_AUTHORIZATION=f"Basic {valid_credentials}"
            )
            self.assertEqual(response.status_code, 401)

        with self.subTest("Invalid credentials"):
            invalid_credentials = self._encode_basic_credentials(
                self.web_user.username, "not_the_correct_password"
            )
            response = self.client.get(
                self.url, HTTP_AUTHORIZATION=f"Basic {invalid_credentials}"
            )
            self.assertEqual(response.status_code, 401)

    @has_permissions(view_apps=False)
    def test_inadequate_permissions(self):
        response = self.client.get(
            self.url,
            HTTP_AUTHORIZATION=f"ApiKey {self.web_user.username}:{self.web_user_api_key.plaintext_key}",
        )

        self.assertEqual(response.status_code, 403)


class TestGetSpecificMedia(SimpleTestCase):
    domain = 'test-specific-media'

    def _qualifiers(self, result):
        return [entry.get('qualifier') for entry in result]

def test_doctests():
    import corehq.apps.app_manager.views.view_generic as module

    results = doctest.testmod(module)
    assert results.failed == 0
