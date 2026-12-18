from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import SimpleTestCase, override_settings

from corehq.apps.es.index.settings import IndexSettingsKey

COMMAND = "pillowtop.management.commands.update_es_settings"


class TestUpdateEsSettings(SimpleTestCase):

    @override_settings(ES_SETTINGS={IndexSettingsKey.FORMS: {"number_of_replicas": 2}})
    def test_uses_the_index_settings_key(self):
        adapter = MagicMock(
            index_name="xforms_2016-07-07",
            settings_key=IndexSettingsKey.FORMS,
            canonical_name="forms",
        )
        with (
            patch(f"{COMMAND}.get_all_expected_es_indices", return_value=[adapter]),
            patch(f"{COMMAND}.es_manager") as manager,
        ):
            manager.index_get_settings.return_value = {"number_of_replicas": "1"}
            manager._index_put_settings.return_value = {"acknowledged": True}
            call_command("update_es_settings", noinput=True)

        manager._index_put_settings.assert_called_once_with(
            "xforms_2016-07-07", {"index.number_of_replicas": 2})
