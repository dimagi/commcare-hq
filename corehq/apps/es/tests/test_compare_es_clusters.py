import doctest
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

from corehq.apps.es.client import ElasticMultiplexAdapter
from corehq.apps.es.management.commands import compare_es_clusters
from corehq.apps.es.management.commands.compare_es_clusters import (
    compare_docs,
    count_without_tombstones,
    sample_doc_ids,
)

from .utils import TestDoc, TestDocumentAdapter, es_test, temporary_index

primary = TestDocumentAdapter("test_compare-primary", "test_doc")
secondary = TestDocumentAdapter("test_compare-secondary", "test_doc")


def compare(adapter, *args):
    stdout = StringIO()
    with patch.object(compare_es_clusters, "doc_adapter_from_cname", return_value=adapter):
        call_command("compare_es_clusters", "cases", *args, stdout=stdout)
    return stdout.getvalue()


@es_test
class TestCompareEsClusters(SimpleTestCase):

    def setUp(self):
        for adapter in [primary, secondary]:
            self.enterContext(temporary_index(adapter.index_name, adapter.type, adapter.mapping))
        multiplexer = ElasticMultiplexAdapter(primary, secondary)
        multiplexer.bulk_index([TestDoc(str(i), f"value {i}") for i in range(20)], refresh=True)

    def test_identical_copies(self):
        doc_ids = sample_doc_ids(primary, 10, seed=1)
        self.assertEqual(len(doc_ids), 10)
        self.assertEqual(compare_docs(primary, secondary, doc_ids), [])

    def test_sample_is_repeatable(self):
        self.assertEqual(sample_doc_ids(primary, 5, seed=7), sample_doc_ids(primary, 5, seed=7))

    def test_differences(self):
        secondary.index(TestDoc("3", "zz"), refresh=True)
        secondary.delete("4", refresh=True)
        self.assertEqual(compare_docs(primary, secondary, ["2", "3", "4", "missing"]), [
            ("3", "fields differ: entropy, value"),
            ("4", f"missing from {secondary.index_name}"),
        ])

    def test_password_left_in_the_secondary(self):
        _, source = secondary.from_python(TestDoc("3", "value 3"))
        source["password"] = "x"
        secondary._backend.index(secondary.index_name, secondary.type, "3", source, refresh=True)
        self.assertEqual(compare_docs(primary, secondary, ["3"]), [
            ("3", f"password not removed in {secondary.index_name}"),
        ])

    def test_count_ignores_tombstones(self):
        ElasticMultiplexAdapter(primary, secondary).delete("5", refresh=True)
        self.assertEqual(primary.count({}), 19)
        self.assertEqual(secondary.count({}), 20)
        self.assertEqual(count_without_tombstones(secondary), 19)

    def test_command_passes_when_the_copies_match(self):
        output = compare(ElasticMultiplexAdapter(primary, secondary), "--sample", "20")
        self.assertIn("Compared 20 sampled documents", output)
        self.assertIn("cases: the copies match", output)

    def test_command_fails_when_the_copies_differ(self):
        secondary.delete("4", refresh=True)
        with self.assertRaisesRegex(CommandError, "cases: the copies differ"):
            compare(ElasticMultiplexAdapter(primary, secondary), "--sample", "20")


def test_command_refuses_an_index_that_is_not_multiplexed():
    with pytest.raises(CommandError, match="cases is not multiplexed"):
        compare(primary)


@pytest.mark.parametrize("sample", ["0", "10001"])
def test_command_refuses_a_sample_size_out_of_range(sample):
    with pytest.raises(CommandError, match="--sample must be between 1 and 10000"):
        compare(ElasticMultiplexAdapter(primary, secondary), "--sample", sample)


def test_doctests():
    results = doctest.testmod(compare_es_clusters)
    assert results.failed == 0
