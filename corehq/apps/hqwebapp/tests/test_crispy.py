import pytest
from django.template import Context
from django.utils.html import format_html

from corehq.apps.hqwebapp.crispy import PlainText, SafeHTML

PAYLOAD = '<b>x</b>{{ secret }}{% bogus %}'
ESCAPED_PAYLOAD = '&lt;b&gt;x&lt;/b&gt;{{ secret }}{% bogus %}'


def _render(layout_object):
    return layout_object.render(None, Context({'secret': 'leaked'}))


def test_plain_text_is_escaped_and_not_compiled():
    assert _render(PlainText(PAYLOAD)) == ESCAPED_PAYLOAD


def test_plain_text_escapes_safe_strings_too():
    assert _render(PlainText(format_html('<b>{}</b>', 'x'))) == '&lt;b&gt;x&lt;/b&gt;'


def test_safe_html_is_kept_and_not_compiled():
    html = format_html('<p class="static">{}</p>', PAYLOAD)
    assert _render(SafeHTML(html)) == f'<p class="static">{ESCAPED_PAYLOAD}</p>'


def test_safe_html_rejects_plain_strings():
    with pytest.raises(TypeError):
        SafeHTML('<p>not marked safe</p>')
