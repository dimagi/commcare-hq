import json
from datetime import datetime
from unittest.mock import patch

import elasticsearch6
import elasticsearch6.helpers
import elasticsearch9
import elasticsearch9.helpers
import pytest
from elastic_transport import ApiResponseMeta, HttpHeaders, ObjectApiResponse

from corehq.apps.es.backends import Es6Backend, Es9Backend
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


def make_es9():
    return Es9Backend([("localhost", 9200)], timeout=1)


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


@pytest.mark.parametrize("make_backend", [make_es6, make_es9])
def test_hq_errors_pass_through(make_backend):
    backend = make_backend()
    with patch.object(backend.client, "info", side_effect=ValueError("not a library error")):
        with pytest.raises(ValueError):
            backend.info()


def es9_meta(status):
    return ApiResponseMeta(status, "1.1", HttpHeaders(), 0.0, None)


@pytest.mark.parametrize("lib_error, hq_class", [
    (elasticsearch9.NotFoundError("index_not_found_exception", es9_meta(404), {"status": 404}), ESNotFound),
    (elasticsearch9.ConflictError("version_conflict_engine_exception", es9_meta(409), {}), ESConflict),
    (elasticsearch9.BadRequestError("illegal_argument_exception", es9_meta(400), {}), ESRequestError),
    (elasticsearch9.AuthorizationException("security_exception", es9_meta(403), {}), ESAuthorizationError),
    (elasticsearch9.ApiError("es_rejected_execution_exception", es9_meta(429), {}), ESTransportError),
])
def test_es9_api_errors_are_translated(lib_error, hq_class):
    es9 = make_es9()
    with patch.object(es9.client, "info", side_effect=lib_error):
        with pytest.raises(hq_class) as raised:
            es9.info()
    assert type(raised.value) is hq_class
    assert raised.value.status_code == lib_error.meta.status
    assert raised.value.error == lib_error.message
    assert raised.value.info == lib_error.body
    assert raised.value.__cause__ is lib_error


@pytest.mark.parametrize("lib_error, hq_class", [
    (elasticsearch9.ConnectionTimeout("timed out"), ESConnectionTimeout),
    (elasticsearch9.ConnectionError("refused"), ESConnectionError),
])
def test_es9_connection_errors_are_translated(lib_error, hq_class):
    es9 = make_es9()
    with patch.object(es9.client, "info", side_effect=lib_error):
        with pytest.raises(hq_class) as raised:
            es9.info()
    assert type(raised.value) is hq_class
    assert raised.value.status_code == "N/A"
    assert raised.value.__cause__ is lib_error


def test_es9_bulk_index_error_keeps_errors():
    es9 = make_es9()
    errors = [{"index": {"_id": "1", "status": 400}}]
    lib_error = elasticsearch9.helpers.BulkIndexError("1 document(s) failed to index.", errors)
    with patch.object(elasticsearch9.helpers, "bulk", side_effect=lib_error):
        with pytest.raises(ESBulkIndexError) as raised:
            es9.bulk([])
    assert raised.value.errors == errors


def test_es9_responses_are_dicts():
    es9 = make_es9()
    response = ObjectApiResponse({"cluster_name": "hq"}, es9_meta(200))
    with patch.object(es9.client, "info", return_value=response):
        info = es9.info()
    assert type(info) is dict
    assert info == {"cluster_name": "hq"}


def test_es9_search_body():
    es9 = make_es9()
    query = {"aggs": {"d": {"date_histogram": {"field": "date", "interval": "1d"}}}}
    with patch.object(es9.client, "search", return_value={}) as search:
        es9.search("index", "type", query, size=10, scroll="1m")
    assert search.call_args.kwargs == {
        "index": "index",
        "body": {
            "aggs": {"d": {"date_histogram": {"field": "date", "calendar_interval": "1d"}}},
            "track_total_hits": True,
            "size": 10,
        },
        "scroll": "1m",
        "rest_total_hits_as_int": True,
    }
    assert query == {"aggs": {"d": {"date_histogram": {"field": "date", "interval": "1d"}}}}


def test_es9_update_can_return_the_doc():
    es9 = make_es9()
    payload = {"doc": {"a": 1}}
    with patch.object(es9.client, "update", return_value={}) as update:
        es9.update("index", "type", "id", payload, return_doc=True, refresh=True)
    assert update.call_args.kwargs == {
        "index": "index", "id": "id", "body": {"doc": {"a": 1}, "_source": True}, "refresh": True,
    }
    assert payload == {"doc": {"a": 1}}


def test_es9_bulk_actions_are_typeless():
    action = {"_index": "index", "_op_type": "delete", "_id": "1"}
    assert make_es9().bulk_action(dict(action), "type") == action


def test_es9_serializes_like_es6():
    doc = {"received_on": datetime(2024, 1, 2, 3, 4, 5)}
    es6_json = make_es6().client.transport.serializer.dumps(doc)
    es9_json = make_es9().client.transport.serializers.dumps(doc, "application/json")
    assert json.loads(es9_json) == json.loads(es6_json) == {"received_on": "2024-01-02T03:04:05.000000Z"}
