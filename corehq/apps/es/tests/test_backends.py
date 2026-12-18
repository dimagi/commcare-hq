from unittest.mock import patch

import elasticsearch6
import elasticsearch6.helpers
import pytest

from corehq.apps.es.backends import Es6Backend
from corehq.apps.es.exceptions import (
    ESAuthorizationError,
    ESBulkIndexError,
    ESConflict,
    ESConnectionError,
    ESConnectionTimeout,
    ESNotFound,
    ESRequestError,
    ESTransportError,
)


def make_es6():
    return Es6Backend([("localhost", 9200)], timeout=1)


@pytest.mark.parametrize("lib_error, hq_class", [
    (elasticsearch6.ConnectionTimeout("TIMEOUT", "timed out", None), ESConnectionTimeout),
    (elasticsearch6.ConnectionError("N/A", "refused", None), ESConnectionError),
    (elasticsearch6.NotFoundError(404, "index_not_found_exception", {"status": 404}), ESNotFound),
    (elasticsearch6.ConflictError(409, "version_conflict_engine_exception", {}), ESConflict),
    (elasticsearch6.RequestError(400, "illegal_argument_exception", {}), ESRequestError),
    (elasticsearch6.AuthorizationException(403, "cluster_block_exception", {}), ESAuthorizationError),
    (elasticsearch6.TransportError(429, "es_rejected_execution_exception", {}), ESTransportError),
])
def test_es6_errors_are_translated(lib_error, hq_class):
    es6 = make_es6()
    with patch.object(es6.client, "info", side_effect=lib_error):
        with pytest.raises(hq_class) as raised:
            es6.info()
    assert type(raised.value) is hq_class
    assert raised.value.status_code == lib_error.status_code
    assert raised.value.error == lib_error.error
    assert raised.value.info == lib_error.info
    assert raised.value.__cause__ is lib_error


def test_es6_bulk_index_error_keeps_errors():
    es6 = make_es6()
    errors = [{"index": {"_id": "1", "status": 400}}]
    lib_error = elasticsearch6.helpers.BulkIndexError("1 document(s) failed to index.", errors)
    with patch.object(elasticsearch6.helpers, "bulk", side_effect=lib_error):
        with pytest.raises(ESBulkIndexError) as raised:
            es6.bulk([])
    assert raised.value.errors == errors


def test_hq_errors_pass_through():
    es6 = make_es6()
    with patch.object(es6.client, "info", side_effect=ValueError("not a library error")):
        with pytest.raises(ValueError):
            es6.info()
