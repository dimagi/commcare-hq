import json

from unittest.mock import patch

import pytest
from tastypie.bundle import Bundle
from testil import Regex

from corehq.apps.api.resources import v0_4
from corehq.apps.app_manager.models import Application
from corehq.apps.app_manager.tests.app_factory import AppFactory
from corehq.apps.app_manager.xform_builder import XFormBuilder
from .utils import APIResourceTest


class TestAppResource(APIResourceTest):

    resource = v0_4.ApplicationResource

    @classmethod
    def setUpClass(cls):
        super(TestAppResource, cls).setUpClass()
        cls.apps = [cls.make_app(), cls.make_app()]

        with patch('corehq.apps.app_manager.models.forms.validate_xform', return_value=None):
            cls.apps[0].make_build().save()

    @classmethod
    def make_app(cls, name="API App"):
        factory = AppFactory(domain=cls.domain.name, name=name, build_version='2.11.0')
        module1, form1 = factory.new_basic_module('open_case', 'house')
        form1.source = XFormBuilder().new_question("name", "name").form.tostring()
        factory.form_opens_case(form1)

        module2, form2 = factory.new_basic_module('update_case', 'person')
        form2.source = XFormBuilder().new_question("name", "name").form.tostring()
        factory.form_requires_case(form2, case_type='house')
        factory.form_opens_case(form2, case_type="person", is_subcase=True)

        app = factory.app
        app.save()
        return app

    def test_get_list(self):
        response = self._assert_auth_get_resource(self.list_endpoint, allow_session_auth=True)
        self.assertEqual(response.status_code, 200)
        content = json.loads(response.content)
        self.assertEqual(content["meta"], {
            'limit': None, 'next': None, 'offset': 0, 'previous': None,
            'total_count': 2
        })
        self.assertEqual(content["objects"], [
            self.get_expected_structure(with_version=True),
            self.get_expected_structure(with_version=False),
        ])

    def test_get_list_cache_bug(self):
        self.test_get_list()
        # subsequent requests use cached data which does not have the `_parent` refs set
        self.test_get_list()

    def test_get_list_null_sorting(self):
        another_app = self.make_app()
        another_app.date_created = None
        another_app.save()
        self.addCleanup(another_app.delete)
        response = self._assert_auth_get_resource(self.list_endpoint, allow_session_auth=True)
        content = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(content["meta"], {
            'limit': None, 'next': None, 'offset': 0, 'previous': None,
            'total_count': 3
        })

    def test_get_list_light_mode(self):
        released_app = self._make_app_with_build("B light", is_released=True)
        unreleased_app = self._make_app_with_build("a light", is_released=False)

        response = self._assert_auth_get_resource(
            f"{self.list_endpoint}?light_mode=true", allow_session_auth=True)

        self.assertEqual(response.status_code, 200)
        content = json.loads(response.content)
        self.assertEqual(content["meta"]["total_count"], 4)
        fixture_apps = sorted(self.apps, key=lambda app: app._id)
        # Sorted by name case-insensitively, then by id for apps with the same name
        self.assertEqual(content["objects"], [
            self._light_structure(unreleased_app, has_released_build=False),
            self._light_structure(fixture_apps[0], has_released_build=False),
            self._light_structure(fixture_apps[1], has_released_build=False),
            self._light_structure(released_app, has_released_build=True),
        ])

    def test_get_list_light_mode_false(self):
        response = self._assert_auth_get_resource(
            f"{self.list_endpoint}?light_mode=false", allow_session_auth=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)["objects"], [
            self.get_expected_structure(with_version=True),
            self.get_expected_structure(with_version=False),
        ])

    def test_get_single_ignores_light_mode(self):
        response = self._assert_auth_get_resource(
            f"{self.single_endpoint(self.apps[0]._id)}?light_mode=true", allow_session_auth=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content), self.get_expected_structure(with_version=True))

    def _make_app_with_build(self, name, is_released):
        app = self.make_app(name=name)
        self.addCleanup(app.delete)
        with patch('corehq.apps.app_manager.models.forms.validate_xform', return_value=None):
            build = app.make_build()
        build.is_released = is_released
        build.save()
        self.addCleanup(build.delete)
        return app

    def _light_structure(self, app, has_released_build):
        return {
            "id": app._id,
            "name": app.name,
            "has_released_build": has_released_build,
            "resource_uri": "",
        }

    def test_get_single(self):
        response = self._assert_auth_get_resource(self.single_endpoint(self.apps[0]._id), allow_session_auth=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content), self.get_expected_structure(with_version=True))

    def get_expected_structure(self, with_version=False):
        xmlns = Regex(r"http://openrosa.org/formdesigner/[a-fA-F0-9\-]{36}")
        unique_id = Regex(r"[a-f0-9]{32}")
        questions = [
            {"comment": None, "constraint": None, "group": None, "hashtagValue": "#form/name", "is_group": False,
             "label": "name", "label_ref": "name-label", "relevant": None, "repeat": None, "required": False,
             "setvalue": None, "tag": "input", "translations": {"en": "name"}, "type": "Text",
             "value": "/data/name"}
        ]
        if with_version:
            versions = [{
                "id": unique_id, "build_comment": None,
                "built_on": Regex(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}.\d{6}Z"),
                "is_released": False, "version": 1
            }]
        else:
            versions = []
        return {
            "name": "API App", "resource_uri": "", "version": 1,
            "build_comment": None, "built_from_app_id": None, "built_on": None, "id": unique_id,
            "versions": versions,
            "is_released": False, "modules": [
                {
                    "name": {"en": "open_case module"},
                    "unique_id": "open_case_module",
                    "case_type": "house",
                    "case_properties": ["name"],
                    "forms": [{
                        "unique_id": "open_case_form_0", "name": {"en": "open_case form 0"},
                        "questions": questions, "xmlns": xmlns
                    }],
                },
                {
                    "name": {'en': 'update_case module'},
                    "unique_id": "update_case_module",
                    "case_type": "person",
                    "case_properties": ["name"], "forms": [{
                        "unique_id": "update_case_form_0", "name": {"en": "update_case form 0"},
                        "questions": questions, "xmlns": xmlns
                    }],
                }
            ],
        }


@pytest.mark.parametrize('copy_of, expected', [
    (None, None),
    ('abc123', 'abc123'),
    ('abc123__public_webform', 'abc123'),
], ids=['app', 'build', 'public-webform-build'])
def test_built_from_app_id(copy_of, expected):
    bundle = Bundle(obj=Application(_id='def456', copy_of=copy_of))
    assert v0_4.ApplicationResource.dehydrate_built_from_app_id(bundle) == expected


def test_get_light_apps():
    brief_docs = [
        {'_id': 'id-c', 'name': 'beta'},
        {'_id': 'id-b', 'name': 'Alpha'},
        {'_id': 'id-a', 'name': 'Alpha'},
        {'_id': 'id-d', 'name': 'alpaca'},
    ]
    with (
        patch.object(v0_4, 'get_brief_app_docs_in_domain', return_value=brief_docs) as get_docs,
        patch.object(v0_4, 'get_latest_released_build_ids_by_app_id', return_value={'id-b': 'build-1'}),
    ):
        apps = v0_4.get_light_apps('test-domain')

    get_docs.assert_called_once_with('test-domain', include_remote=False)
    assert apps == [
        v0_4.LightApp(_id='id-d', name='alpaca', has_released_build=False),
        v0_4.LightApp(_id='id-a', name='Alpha', has_released_build=False),
        v0_4.LightApp(_id='id-b', name='Alpha', has_released_build=True),
        v0_4.LightApp(_id='id-c', name='beta', has_released_build=False),
    ]


def test_get_light_apps_empty_domain():
    with (
        patch.object(v0_4, 'get_brief_app_docs_in_domain', return_value=[]),
        patch.object(v0_4, 'get_latest_released_build_ids_by_app_id', return_value={}),
    ):
        assert v0_4.get_light_apps('test-domain') == []
