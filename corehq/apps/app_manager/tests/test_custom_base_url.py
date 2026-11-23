from unittest.mock import patch

from corehq.apps.app_manager.models import Application
from corehq.util.test_utils import flag_disabled, flag_enabled

DEFAULT_BASE = 'https://www.example.com'
CUSTOM_BASE = 'https://custom.example.org'


@flag_disabled('CUSTOM_APP_BASE_URL')
@patch('corehq.apps.app_manager.models.applications.get_url_base', new=lambda: DEFAULT_BASE)
def test_custom_base_url_ignored_without_toggle():
    app = Application.new_app('test-domain', 'App')
    app.custom_base_url = CUSTOM_BASE

    assert app.url_base == DEFAULT_BASE
    assert app.post_url.startswith(DEFAULT_BASE + '/')


@flag_enabled('CUSTOM_APP_BASE_URL')
@patch('corehq.apps.app_manager.models.applications.get_url_base', new=lambda: DEFAULT_BASE)
def test_custom_base_url_used_with_toggle():
    app = Application.new_app('test-domain', 'App')
    app.custom_base_url = CUSTOM_BASE

    assert app.url_base == CUSTOM_BASE
    assert app.post_url.startswith(CUSTOM_BASE + '/')


@flag_enabled('CUSTOM_APP_BASE_URL')
@patch('corehq.apps.app_manager.models.applications.get_url_base', new=lambda: DEFAULT_BASE)
def test_default_base_url_with_toggle_and_no_custom_url():
    app = Application.new_app('test-domain', 'App')

    assert app.url_base == DEFAULT_BASE
