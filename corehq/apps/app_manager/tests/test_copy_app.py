from django.test import TestCase

from corehq.apps.app_manager.forms import CopyApplicationForm
from corehq.apps.app_manager.models import Application
from corehq.apps.domain.shortcuts import create_domain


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
