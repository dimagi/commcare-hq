from pillowtop.logger import pillow_logging

from corehq.apps.es.index.settings import IndexSettingsKey
from corehq.apps.es.migration_operations import CreateIndex

XFORM_HQ_INDEX_NAME = IndexSettingsKey.FORMS
CASE_HQ_INDEX_NAME = IndexSettingsKey.CASES
USER_HQ_INDEX_NAME = IndexSettingsKey.USERS
DOMAIN_HQ_INDEX_NAME = IndexSettingsKey.DOMAINS
APP_HQ_INDEX_NAME = IndexSettingsKey.APPS
GROUP_HQ_INDEX_NAME = IndexSettingsKey.GROUPS
SMS_HQ_INDEX_NAME = IndexSettingsKey.SMS
CASE_SEARCH_HQ_INDEX_NAME = IndexSettingsKey.CASE_SEARCH


def set_index_reindex_settings(adapter):
    """
    Set a more optimized setting setup for fast reindexing
    """
    return adapter.manager.index_configure_for_reindex(adapter.index_name)


def set_index_normal_settings(adapter):
    """
    Normal indexing configuration
    """
    return adapter.manager.index_configure_for_standard_ops(adapter.index_name)


def initialize_index_and_mapping(adapter):
    if not adapter.manager.index_exists(adapter.index_name):
        initialize_index(adapter)


def initialize_index(adapter):
    pillow_logging.info("Initializing elasticsearch index for [%s]" % adapter.type)
    metadata = CreateIndex.render_index_metadata(
        adapter.type,
        adapter.mapping,
        adapter.analysis,
        adapter.settings_key,
        comment=None,
    )
    adapter.manager.index_create(adapter.index_name, metadata)
    adapter.manager.index_configure_for_standard_ops(adapter.index_name)
