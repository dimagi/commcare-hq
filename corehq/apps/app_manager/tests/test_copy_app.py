from django.test import TestCase
from django.urls import reverse

from corehq.apps.app_manager.forms import CopyApplicationForm
from corehq.apps.app_manager.models import Application
from corehq.apps.domain.models import Domain
from corehq.apps.domain.shortcuts import create_domain
from corehq.apps.users.models import HqPermissions, WebUser
from corehq.apps.users.models_role import UserRole


def _make_app(domain, name, add_cleanup, copy_of=None):
    app = Application.new_app(domain, name)
    app.copy_of = copy_of
    app.save()
    add_cleanup(app.delete)
    return app


class TestCopyApplicationFormBuildId(TestCase):
    domain = 'copy-form-build-id'
    other_domain = 'copy-form-build-id-other'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for name in (cls.domain, cls.other_domain):
            domain = create_domain(name)
            cls.addClassCleanup(domain.delete)

        def make(domain, name, copy_of=None):
            return _make_app(domain, name, cls.addClassCleanup, copy_of)

        cls.app = make(cls.domain, 'App')
        cls.build = make(cls.domain, 'App', copy_of=cls.app.get_id)
        foreign = make(cls.other_domain, 'Foreign')
        cls.foreign_build = make(
            cls.other_domain, 'Foreign', copy_of=foreign.get_id
        )

    def _form(self, build_id):
        data = {'domain': self.domain, 'name': 'Copy', 'build_id': build_id}
        return CopyApplicationForm(self.domain, self.app, data)

    def test_accepts_no_build_id(self):
        assert self._form('').is_valid()

    def test_accepts_build_of_this_app(self):
        assert self._form(self.build.get_id).is_valid()

    def test_rejects_ids_that_are_not_builds_of_this_app(self):
        cases = {
            'the app itself': self.app.get_id,
            'build from another domain': self.foreign_build.get_id,
            'unknown id': 'does-not-exist',
        }
        for case, build_id in cases.items():
            with self.subTest(case):
                assert 'build_id' in self._form(build_id).errors


class TestCopyAppViewAccess(TestCase):
    source_domain = 'copy-app-access-source'
    dest_domain = 'copy-app-access-dest'
    username = 'copy-app-access@example.com'
    password = '***'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for name in (cls.source_domain, cls.dest_domain):
            domain = create_domain(name)
            cls.addClassCleanup(domain.delete)
        cls.app = _make_app(cls.source_domain, 'Source App', cls.addClassCleanup)

    def setUp(self):
        self.user = WebUser.create(self.source_domain, self.username, self.password, None, None)
        self.user.set_role(self.source_domain, self._app_editor_role(self.source_domain))
        self.user.add_domain_membership(self.dest_domain)
        self.user.save()
        self.addCleanup(self.user.delete, self.source_domain, deleted_by=None)

    def _app_editor_role(self, domain):
        role = UserRole.create(
            domain, 'App Editor', permissions=HqPermissions(edit_apps=True, view_apps=True)
        )
        return role.get_qualified_id()

    def _copy(self, **data):
        self.client.login(username=self.username, password=self.password)
        data = {'app': self.app.get_id, 'domain': self.dest_domain, 'name': 'Copy', **data}
        return self.client.post(reverse('copy_app', args=[self.source_domain]), data)

    def test_copy_requires_edit_apps_in_destination(self):
        response = self._copy()

        assert response.status_code == 403
        assert Domain.get_by_name(self.dest_domain).full_applications() == []
