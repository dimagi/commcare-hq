import inspect
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory

from corehq.apps.document_templates.case_documents import CaseDocumentError, Failure
from corehq.apps.document_templates.views import render_document

DOMAIN = 'document-templates-test'
PDF = b'%PDF one'
RENDER = 'corehq.apps.document_templates.views.render_case_documents'
GET_USER = 'corehq.apps.document_templates.views.CouchUser.get_by_username'
IS_PERMITTED = 'corehq.apps.document_templates.views.is_permitted_to_restore'
COUCH_USER = SimpleNamespace(get_id='user-1')
LOGIN_AS_USER = SimpleNamespace(get_id='user-2')


def _post(case_ids, restore_as=None):
    body = json.dumps({'case_ids': case_ids, 'restore_as': restore_as})
    request = RequestFactory().post('/', body, content_type='application/json')
    request.couch_user = COUCH_USER
    return inspect.unwrap(render_document)(request, DOMAIN)


def test_request_errors_are_returned_as_400():
    with patch(RENDER, side_effect=CaseDocumentError('Nope')):
        response = _post(['abc'])
    assert response.status_code == 400
    assert json.loads(response.content) == {'error': 'Nope', 'failed': []}


def test_failed_cases_are_returned_as_400():
    failures = [Failure('abc', '', 'Case not found'), Failure('def', 'Bob', 'body: x is undefined')]
    with patch(RENDER, side_effect=CaseDocumentError('2 of 2 cases cannot be rendered', failures)):
        response = _post(['abc', 'def'])
    assert response.status_code == 400
    assert json.loads(response.content) == {
        'error': '2 of 2 cases cannot be rendered',
        'failed': [
            {'case_id': 'abc', 'name': '', 'reason': 'Case not found'},
            {'case_id': 'def', 'name': 'Bob', 'reason': 'body: x is undefined'},
        ],
    }


def test_case_ids_are_passed_in_order():
    with patch(RENDER, return_value=PDF) as build:
        _post(['abc', 'def', 'ghi'])
    build.assert_called_once_with(DOMAIN, ['abc', 'def', 'ghi'], COUCH_USER)


def test_the_pdf_is_returned():
    with patch(RENDER, return_value=PDF):
        response = _post(['abc'])
    assert response.getvalue() == PDF
    assert response['Content-Type'] == 'application/pdf'
    assert response['Content-Disposition'] == 'inline; filename="document.pdf"'
    assert response['X-Content-Type-Options'] == 'nosniff'


def test_cases_are_rendered_for_the_login_as_user():
    with (
        patch(GET_USER, return_value=LOGIN_AS_USER) as get_user,
        patch(IS_PERMITTED, return_value=(True, None)) as is_permitted,
        patch(RENDER, return_value=PDF) as build,
    ):
        _post(['abc'], restore_as='worker')
    get_user.assert_called_once_with(f'worker@{DOMAIN}.commcarehq.org')
    is_permitted.assert_called_once_with(DOMAIN, COUCH_USER, LOGIN_AS_USER)
    build.assert_called_once_with(DOMAIN, ['abc'], LOGIN_AS_USER)


def test_unknown_login_as_user_is_a_403():
    with patch(GET_USER, return_value=None), patch(RENDER) as build:
        response = _post(['abc'], restore_as='nobody')
    assert response.status_code == 403
    assert json.loads(response.content) == {'error': 'Invalid login-as user nobody', 'failed': []}
    build.assert_not_called()


def test_login_as_user_not_permitted_is_a_403():
    with (
        patch(GET_USER, return_value=LOGIN_AS_USER),
        patch(IS_PERMITTED, return_value=(False, 'Not allowed')),
        patch(RENDER) as build,
    ):
        response = _post(['abc'], restore_as='worker')
    assert response.status_code == 403
    assert json.loads(response.content) == {'error': 'Not allowed', 'failed': []}
    build.assert_not_called()
