import string

from django.http import QueryDict
from django.test import SimpleTestCase, TestCase

from corehq.apps.domain.forms import clean_password
from corehq.apps.domain.shortcuts import create_domain
from corehq.apps.enterprise.tests.utils import create_enterprise_permissions
from corehq.apps.users.models import WebUser
from corehq.pillows.utils import MOBILE_USER_TYPE

from ..forms import STRONG_PASSWORD_LEN, UserFilterForm, generate_strong_password


class TestGenerateStrongPassword(SimpleTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.password = generate_strong_password()

    def test_length(self):
        self.assertEqual(len(self.password), STRONG_PASSWORD_LEN)

    def test_contains_lower(self):
        self.assertTrue(any(c.islower() for c in self.password))

    def test_contains_upper(self):
        self.assertTrue(any(c.isupper() for c in self.password))

    def test_contains_digit(self):
        self.assertTrue(any(c.isdigit() for c in self.password))

    def test_contains_punc(self):
        self.assertTrue(any(c in string.punctuation for c in self.password))

    def test_passes_password_validation(self):
        assert clean_password(self.password) == self.password


class TestUserFilterFormDomains(TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for name in ['filter-source', 'filter-linked', 'filter-unlinked', 'filter-other']:
            domain_obj = create_domain(name)
            cls.addClassCleanup(domain_obj.delete)
        create_enterprise_permissions(
            'filter@example.com',
            'filter-source',
            domains=['filter-linked'],
            other_domains=['filter-unlinked'],
        )
        cls.user = WebUser.create(
            'filter-source',
            'filter-admin@example.com',
            'secret',
            None,
            None,
            is_admin=True,
        )
        cls.addClassCleanup(cls.user.delete, None, deleted_by=None)

    def _clean_domains(self, query_string, domain='filter-source'):
        form = UserFilterForm(
            QueryDict(query_string),
            domain=domain,
            couch_user=self.user,
            user_type=MOBILE_USER_TYPE,
        )
        if not form.is_valid():
            return None
        return form.cleaned_data['domains']

    def test_defaults_to_current_domain(self):
        assert self._clean_domains('') == ['filter-source']

    def test_accepts_current_domain(self):
        assert self._clean_domains('domains=filter-source') == ['filter-source']

    def test_accepts_linked_domain(self):
        assert self._clean_domains('domains=filter-source&domains=filter-linked') == [
            'filter-linked',
            'filter-source',
        ]

    def test_all_project_spaces_expands_to_linked_domains(self):
        assert self._clean_domains('domains=all_project_spaces') == [
            'filter-linked',
            'filter-source',
        ]

    def test_rejects_unrelated_domain(self):
        assert self._clean_domains('domains=filter-other') is None

    def test_rejects_unlinked_domain_in_same_account(self):
        assert self._clean_domains('domains=filter-unlinked') is None

    def test_rejects_linked_domain_from_non_source_domain(self):
        assert self._clean_domains('domains=filter-source', domain='filter-linked') is None

    def test_ignores_bracketed_domains_param(self):
        assert self._clean_domains('domains[]=filter-other') == ['filter-source']
