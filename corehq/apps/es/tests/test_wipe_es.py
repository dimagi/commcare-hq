from unittest.mock import patch

from corehq.apps.es.management.commands.wipe_es import wipe_es

MANAGER = "corehq.apps.es.management.commands.wipe_es.manager"


def test_wipe_es_deletes_listed_indexes_on_commit():
    with patch(MANAGER) as manager:
        manager.indices_info.return_value = {"forms-1": {}, "cases-1": {}}
        wipe_es(commit=True)
    assert [c.args for c in manager.index_delete.call_args_list] == [("cases-1",), ("forms-1",)]


def test_wipe_es_deletes_nothing_without_commit():
    with patch(MANAGER) as manager:
        manager.indices_info.return_value = {"forms-1": {}}
        wipe_es(commit=False)
    manager.index_delete.assert_not_called()
