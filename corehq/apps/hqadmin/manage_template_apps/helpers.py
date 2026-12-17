from corehq.apps.app_manager.const import TEMPLATE_APP_SOURCE_DOMAIN
from corehq.apps.domain.models import Domain
from corehq.apps.es import AppES


class TemplateAppSourceDomainMissing(Exception):
    """The template app source domain does not exist in this environment."""


def source_domain_exists():
    return Domain.get_by_name(TEMPLATE_APP_SOURCE_DOMAIN) is not None


def get_released_source_applications():
    if not source_domain_exists():
        raise TemplateAppSourceDomainMissing
    apps = (
        AppES()
        .domain(TEMPLATE_APP_SOURCE_DOMAIN)
        .is_build(False)
        .doc_type('Application')
        .doc_id(_get_released_app_ids())
        .values_list('_id', 'name')
    )
    return {app_id: {'name': name} for app_id, name in apps}


def _get_released_app_ids():
    query = (
        AppES()
        .domain(TEMPLATE_APP_SOURCE_DOMAIN)
        .is_build()
        .is_released()
        .terms_aggregation('copy_of', 'app_id')
        .size(0)
    )
    return query.run().aggregations.app_id.keys
