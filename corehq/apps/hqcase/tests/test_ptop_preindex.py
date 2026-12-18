from unittest.mock import MagicMock, patch

from django.core.management import call_command


@patch('corehq.apps.hqcase.management.commands.ptop_preindex.get_all_expected_es_indices')
def test_checks_each_index_on_its_own_cluster(get_indices):
    adapter = MagicMock(index_name='forms-new')
    adapter.manager.index_exists.return_value = True
    get_indices.return_value = [adapter]

    call_command('ptop_preindex')

    adapter.manager.index_exists.assert_called_once_with('forms-new')
