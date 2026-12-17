"""Create the ES9 indexes for the ES6 -> ES9 upgrade.

Pinned to ``es_versions=[9]``: it runs against whichever configured cluster
runs ES9 (the secondary cluster during the upgrade, or the default cluster on
a fresh ES9 install) and is skipped when no cluster runs ES9.

PROTOTYPE: mappings are taken from the adapters at migration time rather than
being frozen into this file, as ``make_elastic_migration`` would do.
"""
from django.conf import settings
from django.db import migrations

from corehq.apps.es import const
from corehq.apps.es.migration_operations import CreateIndex, DeleteOnlyIfIndexExists
from corehq.apps.es.utils import index_runtime_name


def _index_specs():
    from corehq.apps.es.apps import ElasticApp
    from corehq.apps.es.case_search import ElasticCaseSearch
    from corehq.apps.es.case_search_sub import (
        ElasticCaseSearchBha,
        ElasticCaseSearchCCPerf,
        ElasticCaseSearchPhillyUbr,
    )
    from corehq.apps.es.cases import ElasticCase
    from corehq.apps.es.domains import ElasticDomain
    from corehq.apps.es.forms import ElasticForm
    from corehq.apps.es.groups import ElasticGroup
    from corehq.apps.es.sms import ElasticSMS
    from corehq.apps.es.users import ElasticUser
    specs = [
        (ElasticApp, const.HQ_APPS_SECONDARY_INDEX_NAME, "app"),
        (ElasticCaseSearch, const.HQ_CASE_SEARCH_SECONDARY_INDEX_NAME, "case"),
        (ElasticCase, const.HQ_CASES_SECONDARY_INDEX_NAME, "case"),
        (ElasticDomain, const.HQ_DOMAINS_SECONDARY_INDEX_NAME, "hqdomain"),
        (ElasticForm, const.HQ_FORMS_SECONDARY_INDEX_NAME, "xform"),
        (ElasticGroup, const.HQ_GROUPS_SECONDARY_INDEX_NAME, "group"),
        (ElasticSMS, const.HQ_SMS_SECONDARY_INDEX_NAME, "sms"),
        (ElasticUser, const.HQ_USERS_SECONDARY_INDEX_NAME, "user"),
    ]
    if settings.ENABLE_BHA_CASE_SEARCH_ADAPTER:
        specs += [
            (ElasticCaseSearchBha, const.HQ_CASE_SEARCH_BHA_SECONDARY_INDEX_NAME, "case"),
            (ElasticCaseSearchCCPerf, const.HQ_CASE_SEARCH_CC_PERF_SECONDARY_INDEX_NAME, "case"),
            (ElasticCaseSearchPhillyUbr, const.HQ_CASE_SEARCH_PHILLY_UBR_SECONDARY_INDEX_NAME, "case"),
        ]
    return specs


def _create_es9_indices(apps, schema_editor):
    for cls, name, type_ in _index_specs():
        adapter = cls(index_runtime_name(name), type_)
        CreateIndex(
            name=adapter.index_name,
            type_=type_,
            mapping=adapter.mapping,
            analysis=adapter.analysis,
            settings_key=adapter.settings_key,
            es_versions=[9],
        ).run()


def _reverse(apps, schema_editor):
    for cls, name, type_ in _index_specs():
        DeleteOnlyIfIndexExists(index_runtime_name(name)).run()


class Migration(migrations.Migration):

    dependencies = [
        ('es', '0018_add_new_index_for_philly_ubr'),
    ]

    operations = [
        migrations.RunPython(_create_es9_indices, reverse_code=_reverse),
    ]
