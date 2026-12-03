from django.test import RequestFactory

import pytest

from corehq.apps.domain.models import ChatbotDomainSettings
from corehq.apps.hqwebapp.chat_access import chatbot_enabled_for_request
from corehq.apps.users.models import DomainMembership, WebUser


@pytest.mark.django_db
@pytest.mark.parametrize(('opted_out', 'expected'), [
    (False, True),
    (True, False),
])
def test_respects_domain_opt_out(opted_out, expected):
    ChatbotDomainSettings.objects.create(domain='project', disabled=opted_out)
    _assert_enabled(_request(), expected)


def _request(domain='project'):
    request = RequestFactory().get('/')
    request.domain = domain
    request.couch_user = WebUser(domain_memberships=[DomainMembership(domain=domain)])
    return request


def _assert_enabled(request, expected):
    assert chatbot_enabled_for_request(request) is expected
