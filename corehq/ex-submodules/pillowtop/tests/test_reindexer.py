from unittest.mock import Mock, call, patch

import pytest

from corehq.apps.es.migration_operations import CreateIndex

from ..reindexer.reindexer import (
    PillowChangeProviderReindexer,
    Reindexer,
    ResumableBulkElasticPillowReindexer,
    clean_index,
    prepare_index_for_reindex,
    prepare_index_for_usage,
    supports_clean,
)


class NoCleanReindexer(Reindexer):
    def reindex(self):
        pass


class CleanReindexer(NoCleanReindexer):
    def clean(self):
        pass


class NotAReindexer:
    def reindex(self):
        pass


@pytest.mark.parametrize("reindexer_class, expected", [
    (NoCleanReindexer, False),
    (CleanReindexer, True),
    (NotAReindexer, False),
])
def test_supports_clean(reindexer_class, expected):
    assert supports_clean(reindexer_class()) is expected


@pytest.mark.parametrize("reindexer_class, expected", [
    (PillowChangeProviderReindexer, False),
    (ResumableBulkElasticPillowReindexer, True),
])
def test_supports_clean_for_reindexer_classes(reindexer_class, expected):
    reindexer = object.__new__(reindexer_class)
    assert supports_clean(reindexer) is expected


def make_adapter(index_exists):
    """Return a document adapter whose index lives on its manager's cluster."""
    adapter = Mock(index_name="index")
    adapter.manager.index_exists.return_value = index_exists
    return adapter


def test_prepare_index_for_reindex_on_the_adapters_cluster():
    adapter = make_adapter(index_exists=False)
    with patch.object(CreateIndex, "render_index_metadata", return_value={"mappings": {}}):
        prepare_index_for_reindex(adapter)
    assert adapter.manager.mock_calls == [
        call.index_exists("index"),
        call.index_create("index", {"mappings": {}}),
        call.index_configure_for_standard_ops("index"),
        call.index_configure_for_reindex("index"),
    ]


def test_prepare_index_for_usage_on_the_adapters_cluster():
    adapter = make_adapter(index_exists=True)
    prepare_index_for_usage(adapter)
    assert adapter.manager.mock_calls == [
        call.index_configure_for_standard_ops("index"),
        call.index_refresh("index"),
    ]


def test_clean_index_on_the_adapters_cluster():
    adapter = make_adapter(index_exists=True)
    clean_index(adapter)
    assert adapter.manager.mock_calls == [call.index_exists("index"), call.index_delete(index="index")]
