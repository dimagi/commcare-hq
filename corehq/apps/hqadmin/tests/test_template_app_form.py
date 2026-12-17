import pytest

from corehq.apps.accounting.models import SoftwarePlanEdition
from corehq.apps.app_manager.const import TEMPLATE_APP_SOURCE_DOMAIN
from corehq.apps.app_manager.models import ExchangeApplication
from corehq.apps.hqadmin.manage_template_apps.forms import TemplateAppForm


def make_template_app(app_id):
    return ExchangeApplication.objects.create(
        domain=TEMPLATE_APP_SOURCE_DOMAIN,
        app_id=app_id,
        category=ExchangeApplication.Category.STARTER_APP,
        minimum_plan_edition=SoftwarePlanEdition.STANDARD,
    )


@pytest.mark.django_db
def test_app_choices_exclude_registered_apps_and_ignore_case_when_sorting():
    make_template_app('registered-app')
    applications = {
        'beta-app': {'name': 'Beta'},
        'registered-app': {'name': 'Registered'},
        'alpha-app': {'name': 'alpha'},
    }
    choices = TemplateAppForm(applications=applications).fields['app_id'].choices
    assert choices[1:] == [('alpha-app', 'alpha'), ('beta-app', 'Beta')]
