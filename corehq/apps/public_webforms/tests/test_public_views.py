import datetime
from unittest import mock
from uuid import uuid4

from django.contrib import messages
from django.test import Client
from django.urls import reverse
from django.utils import timezone

import pytest
from unmagic import fixture, use

from corehq.apps.public_webforms.models import PublicFormSession
from corehq.apps.public_webforms.decorators import (
    PUBLIC_FORM_SESSION_COOKIE_NAME,
)
from corehq.apps.public_webforms.public.views import (
    PublicFormSubmittedView,
    PublicFormView,
    PublicWebformLinkSentView,
    PublicWebformRequestView,
    PublicWebformStartView,
)
from corehq.apps.public_webforms.tests.utils import (
    create_session,
    create_webform,
    public_webforms_available,
    skip_turnstile,
    webform_domain,
)


def _url(urlname, public_id):
    return reverse(urlname, kwargs={'public_id': public_id.hex})


def _get(public_id):
    return Client().get(_url(PublicWebformRequestView.urlname, public_id))


def _request_a_link(public_id, **fields):
    return Client().post(_url(PublicWebformRequestView.urlname, public_id), {
        'delivery': 'email',
        'email': 'respondent@example.com',
        **fields,
    })


@use('db', webform_domain, public_webforms_available)
@pytest.mark.parametrize('expires_in, is_disabled', [
    (datetime.timedelta(days=1), True),
    (datetime.timedelta(days=-1), False),
    (datetime.timedelta(days=-1), True),
], ids=['closed', 'expired', 'expired-and-closed'])
def test_a_webform_not_accepting_requests_says_so(expires_in, is_disabled):
    webform = create_webform(
        expires_at=timezone.now() + expires_in, is_disabled=is_disabled)

    response = _get(webform.public_id)

    assert response.status_code == 404
    # the respondent is told the link is dead, not left with a bare 404
    assert b'Requests Closed' in response.content


@use('db', webform_domain, public_webforms_available)
def test_an_sms_only_webform_is_closed_when_the_project_cannot_send_sms():
    webform = create_webform(allow_email=False, allow_sms=True)

    with mock.patch('corehq.apps.public_webforms.public.forms.domain_can_send_sms', return_value=False):
        response = _get(webform.public_id)

    assert response.status_code == 404
    assert b'Requests Closed' in response.content


@use('db', webform_domain, public_webforms_available)
def test_an_unknown_link_is_not_found():
    response = _get(uuid4())

    assert response.status_code == 404
    assert b'Requests Closed' not in response.content


@use('db', webform_domain, public_webforms_available, skip_turnstile)
def test_a_request_to_a_webform_not_accepting_requests_creates_no_session():
    webform = create_webform(is_disabled=True)

    response = _request_a_link(webform.public_id)

    assert b'Requests Closed' in response.content
    assert not PublicFormSession.objects.filter(public_webform=webform).exists()


@use('db', webform_domain, public_webforms_available, skip_turnstile)
def test_a_requested_link_redirects_to_a_page_saying_it_was_sent():
    webform = create_webform(is_disabled=False)
    with mock.patch('corehq.apps.public_webforms.public.views.get_app', return_value=None):
        response = _request_a_link(webform.public_id)

    assert response.status_code == 302
    assert response.url == _url(
        PublicWebformLinkSentView.urlname, webform.public_id)


@use('db', webform_domain, public_webforms_available, skip_turnstile)
def test_a_requested_link_is_sent():
    webform = create_webform(is_disabled=False)

    with (
        mock.patch('corehq.apps.public_webforms.public.views.get_app', return_value=None),
        mock.patch('corehq.apps.public_webforms.public.views.send_one_time_link') as send
    ):
        _request_a_link(webform.public_id, email='someone@example.com')

    session = PublicFormSession.objects.get(public_webform=webform)
    assert send.call_args.args[0] == session


@fixture
def stub_app_doc():
    with mock.patch(
        'corehq.apps.public_webforms.public.views.get_app_doc',
        return_value={'_id': 'build', 'name': 'Antenatal visit', 'langs': ['en']},
    ):
        yield


def _open_form(public_id, session_id):
    return Client().get(reverse(PublicFormView.urlname, kwargs={
        'public_id': public_id.hex, 'session_id': session_id}))


@use('db', webform_domain, public_webforms_available, stub_app_doc)
def test_public_form_page_context():
    session = create_session(create_webform(), email='respondent@example.com')

    response = _open_form(session.public_webform.public_id, session.id.hex)
    assert response.context['app_build_id'] == session.public_webform.app_build_id
    assert response.context['endpoint_id'] == session.public_webform.endpoint_id
    assert response.context['toggles_dict'] is not None
    assert response.context['previews_dict'] is not None
    assert response.context['submitted_url'] == reverse(
        PublicFormSubmittedView.urlname,
        kwargs={'public_id': session.public_webform.public_id.hex})


@use('db', webform_domain, public_webforms_available, stub_app_doc)
def test_opening_a_one_time_link_sets_public_session_key_cookie():
    session = create_session(create_webform(), email='respondent@example.com')

    response = _open_form(session.public_webform.public_id, session.id.hex)

    cookie = response.cookies[PUBLIC_FORM_SESSION_COOKIE_NAME]
    assert cookie.value == session.session_key.hex
    assert cookie['httponly']
    assert cookie['samesite'] == 'Lax'


@use('db', webform_domain, public_webforms_available, stub_app_doc)
def test_opening_a_one_time_link_puts_the_session_on_the_request():
    # the only request with a session but no couch_user, which is how
    # CloudcareMiddleware knows what to route formplayer on
    session = create_session(create_webform(), email='respondent@example.com')

    response = _open_form(session.public_webform.public_id, session.id.hex)

    assert response.wsgi_request.public_form_session == session


@use('db', webform_domain, public_webforms_available, stub_app_doc)
def test_opening_a_one_time_link_records_when_it_was_opened():
    session = create_session(create_webform(), email='respondent@example.com')

    _open_form(session.public_webform.public_id, session.id.hex)

    session.refresh_from_db()
    assert session.opened_at is not None


@use('db', webform_domain, public_webforms_available)
def test_a_deactivated_project_hides_its_webforms():
    webform = create_webform(is_disabled=False)
    domain_obj = webform_domain()
    domain_obj.is_active = False
    domain_obj.save()

    assert _get(webform.public_id).status_code == 404


@use('db', webform_domain, public_webforms_available, skip_turnstile)
class TestDirectAccessWebform:

    def test_shows_the_start_page_when_no_delivery_channel_is_allowed(self):
        webform = create_webform(
            direct_access=True, is_disabled=False, allow_email=False, allow_sms=False)

        with mock.patch('corehq.apps.public_webforms.public.views.get_app', return_value=None):
            response = Client().get(
                _url(PublicWebformRequestView.urlname, webform.public_id), follow=True)

        assert response.status_code == 200
        assert 'public_webforms/public/webform_start.html' in [t.name for t in response.templates]

    def test_starting_redirects_into_a_new_session(self):
        webform = create_webform(direct_access=True, is_disabled=False)

        response = Client().post(_url(PublicWebformStartView.urlname, webform.public_id))

        session = PublicFormSession.objects.get(public_webform=webform)
        assert response.status_code == 302
        assert response.url == self._form_url(session)

    def test_starting_again_redirects_into_the_session_already_started(self):
        webform = create_webform(direct_access=True, is_disabled=False)
        started = create_session(webform)
        client = Client()
        client.cookies[PUBLIC_FORM_SESSION_COOKIE_NAME] = started.session_key.hex

        response = client.post(_url(PublicWebformStartView.urlname, webform.public_id))

        assert response.url == self._form_url(started)

    @pytest.mark.parametrize('direct_access, is_disabled', [
        (False, False),
        (True, True),
    ], ids=['link-only', 'closed'])
    def test_starting_a_webform_that_cannot_start_directly_redirects_to_its_public_link(
        self, direct_access, is_disabled
    ):
        webform = create_webform(direct_access=direct_access, is_disabled=is_disabled)

        response = Client().post(_url(PublicWebformStartView.urlname, webform.public_id))

        assert response.url == _url(PublicWebformRequestView.urlname, webform.public_id)
        assert not PublicFormSession.objects.filter(public_webform=webform).exists()

    def test_asking_for_a_link_after_the_soft_limit_lifts_still_sends_one(self):
        webform = create_webform(direct_access=True, is_disabled=False)

        with (
            mock.patch('corehq.apps.public_webforms.public.views.get_app', return_value=None),
            mock.patch('corehq.apps.public_webforms.public.views.send_one_time_link') as send,
        ):
            _request_a_link(webform.public_id)

        session = PublicFormSession.objects.get(public_webform=webform)
        assert send.call_args.args[0] == session

    def test_shows_the_link_request_page_when_soft_rate_limited(self):
        webform = create_webform(direct_access=True, is_disabled=False)

        with (
            mock.patch('corehq.apps.public_webforms.public.views.is_soft_rate_limited', return_value=True),
            mock.patch('corehq.apps.public_webforms.public.views.get_app', return_value=None),
        ):
            response = _get(webform.public_id)

        assert 'public_webforms/public/webform_request.html' in [t.name for t in response.templates]
        assert [m.level for m in response.context['messages']] == [messages.INFO]

    def test_starting_when_soft_rate_limited_redirects_to_the_link_request_page(self):
        webform = create_webform(direct_access=True, is_disabled=False)

        with mock.patch('corehq.apps.public_webforms.public.views.is_soft_rate_limited', return_value=True):
            response = Client().post(_url(PublicWebformStartView.urlname, webform.public_id))

        assert response.url == _url(PublicWebformRequestView.urlname, webform.public_id)
        assert not PublicFormSession.objects.filter(public_webform=webform).exists()

    def test_shows_the_busy_page_when_soft_rate_limited_without_a_delivery_channel(self):
        webform = create_webform(
            direct_access=True, is_disabled=False, allow_email=False, allow_sms=False)

        with (
            mock.patch('corehq.apps.public_webforms.public.views.is_soft_rate_limited', return_value=True),
            mock.patch('corehq.apps.public_webforms.public.views.get_app', return_value=None),
        ):
            response = _get(webform.public_id)

        assert response.status_code == 429
        assert 'public_webforms/public/webform_busy.html' in [t.name for t in response.templates]

    def _form_url(self, session):
        return reverse(PublicFormView.urlname, kwargs={
            'public_id': session.public_webform.public_id.hex,
            'session_id': session.id.hex,
        })
