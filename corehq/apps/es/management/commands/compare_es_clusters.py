"""Compare a multiplexed index's primary and secondary copies.

After ``elastic_sync_multiplexed start`` copies an index (to another cluster,
during an upgrade to a new Elasticsearch major version), this checks the copy
before reads are swapped to it: it compares document counts, then fetches a
random sample of documents from both copies and compares their ``_source``.
"""
import random

from django.core.management.base import BaseCommand, CommandError

from corehq.apps.es.client import ElasticMultiplexAdapter, Tombstone
from corehq.apps.es.transient_util import doc_adapter_from_cname, iter_index_cnames
from corehq.util.markup import SimpleTableWriter, TableRowFormatter

# Fields the reindex adds (doc_id) or removes (users' password) on purpose,
# and the time each copy was written, which the multiplexer sets per copy.
IGNORED_FIELDS = {"doc_id", "password", "inserted_at", "@indexed_on"}
# Elasticsearch's default limit on from + size (index.max_result_window)
MAX_SAMPLE_SIZE = 10_000


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("index_cname", choices=list(iter_index_cnames()))
        parser.add_argument(
            "--sample", type=int, default=1000,
            help=f"Number of random documents to compare (at most {MAX_SAMPLE_SIZE}). Default 1000.",
        )
        parser.add_argument("--seed", type=int, help="Random seed, to repeat a sample.")
        parser.add_argument(
            "--show", type=int, default=10, help="Number of differing documents to print. Default 10.",
        )

    def handle(self, index_cname, sample, seed, show, **options):
        adapter = doc_adapter_from_cname(index_cname)
        if not isinstance(adapter, ElasticMultiplexAdapter):
            raise CommandError(f"{index_cname} is not multiplexed: there is no second copy to compare.")
        if not 0 < sample <= MAX_SAMPLE_SIZE:
            raise CommandError(f"--sample must be between 1 and {MAX_SAMPLE_SIZE}")
        if seed is None:
            seed = random.randrange(2**31)
        primary, secondary = adapter.primary, adapter.secondary

        counts = [primary.count({}), count_without_tombstones(secondary)]
        SimpleTableWriter(self.stdout, TableRowFormatter([40, 12, 15])).write_table(
            ["Index", "Cluster", "Documents"],
            [[a.index_name, a.cluster, str(n)] for a, n in zip([primary, secondary], counts)],
        )

        doc_ids = sample_doc_ids(primary.export_adapter(), sample, seed)
        differences = compare_docs(primary, secondary, doc_ids)
        self.stdout.write(
            f"\nCompared {len(doc_ids)} sampled documents (--seed {seed}): {len(differences)} differ."
        )
        for doc_id, problem in differences[:show]:
            self.stdout.write(f"  {doc_id}: {problem}")
        if counts[0] != counts[1] or differences:
            raise CommandError(f"{index_cname}: the copies differ")
        self.stdout.write(self.style.SUCCESS(f"{index_cname}: the copies match"))


def count_without_tombstones(adapter):
    return adapter.count({
        "query": {"bool": {"must_not": {"exists": {"field": Tombstone.PROPERTY_NAME}}}},
    })


def sample_doc_ids(adapter, size, seed):
    """Return the ids of up to ``size`` random documents."""
    result = adapter.search({
        "query": {"function_score": {
            "query": {"match_all": {}},
            "random_score": {"seed": seed, "field": "_seq_no"},
        }},
        "_source": False,
        "size": size,
    })
    return [hit["_id"] for hit in result["hits"]["hits"]]


def compare_docs(primary, secondary, doc_ids):
    """Return ``[(doc_id, problem), ...]`` for documents whose ``_source``
    differs between the two adapters' indexes.
    """
    primary_docs = {doc["_id"]: doc for doc in primary.get_docs(doc_ids)}
    secondary_docs = {doc["_id"]: doc for doc in secondary.get_docs(doc_ids)}
    differences = []
    for doc_id in doc_ids:
        if doc_id not in primary_docs:
            continue  # deleted since it was sampled
        if doc_id not in secondary_docs:
            differences.append((doc_id, f"missing from {secondary.index_name}"))
            continue
        if "password" in secondary_docs[doc_id]:
            differences.append((doc_id, f"password not removed in {secondary.index_name}"))
            continue
        fields = diff_fields(primary_docs[doc_id], secondary_docs[doc_id])
        if fields:
            differences.append((doc_id, f"fields differ: {', '.join(fields)}"))
    return differences


def diff_fields(doc1, doc2):
    """Return the sorted top-level fields whose values differ.

    >>> diff_fields({"a": 1, "b": 2, "doc_id": "x", "inserted_at": "t1"},
    ...             {"a": 1, "b": 3, "c": 4, "inserted_at": "t2"})
    ['b', 'c']
    """
    keys = (doc1.keys() | doc2.keys()) - IGNORED_FIELDS
    return sorted(key for key in keys if doc1.get(key) != doc2.get(key))
