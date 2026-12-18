import doctest

from corehq.apps.es.management.commands import es_version_for_index


def test_doctests():
    results = doctest.testmod(es_version_for_index)
    assert results.failed == 0
    assert results.attempted
