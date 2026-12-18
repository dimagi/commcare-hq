"""Elasticsearch client backends.

HQ talks to Elasticsearch through adapters (``client.py``). Adapters do not
call a client library directly: they call a backend, which knows how to speak
to one Elasticsearch major version with the matching client library.

- ``ElasticBackend``: calls written the same way for every client library
  (keyword arguments only).
- ``Es6Backend``: the ``elasticsearch6`` library and typed APIs
  (``doc_type``).
- ``Es9Backend``: the ``elasticsearch9`` library and typeless APIs. Responses
  are normalised to what HQ expects from ES6 (plain ``dict`` objects, an
  integer ``hits.total``), and request bodies are rewritten where ES6 DSL has
  no ES9 equivalent (see ``es9_dialect``).

Every public backend method raises HQ's exceptions (``exceptions.py``), never
the client library's.
"""
import functools
import warnings
from contextlib import contextmanager

import elasticsearch6
import elasticsearch6.helpers
import elasticsearch9
import elasticsearch9.helpers
from elasticsearch9 import serializer as es9_serializer

from corehq.util.json import CommCareJSONEncoder

from . import es9_dialect
from .exceptions import (
    ESAuthorizationError,
    ESBulkIndexError,
    ESConflict,
    ESConnectionError,
    ESConnectionTimeout,
    ESNotFound,
    ESRequestError,
    ESTransportError,
)


def _translate_errors(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kw):
        try:
            return method(self, *args, **kw)
        except self.lib_errors as exc:
            raise self.translate_error(exc) from exc
    return wrapper


def _wrap_public_methods(cls):
    for name, value in list(vars(cls).items()):
        if not name.startswith("_") and name != "translate_error" and callable(value):
            setattr(cls, name, _translate_errors(value))


class ElasticBackend:
    """Calls shared by every backend.

    Subclasses set ``lib`` (the client library module) and create
    ``self.client``.
    """
    major_version = None
    lib = None
    lib_errors = ()  # library exception classes to translate

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        _wrap_public_methods(cls)

    def __init__(self, hosts, *, timeout, for_export=False):
        """
        :param hosts: list of ``(host, port)`` tuples
        :param timeout: request timeout in seconds
        :param for_export: configure the client for slow export queries
        """
        self.client = self._make_client(hosts, timeout, for_export)

    def _make_client(self, hosts, timeout, for_export):
        raise NotImplementedError

    def __repr__(self):
        return f"<{type(self).__name__} {self.client!r}>"

    @staticmethod
    def _response(response):
        """Return a library response as plain Python objects."""
        return response

    def translate_error(self, exc):
        """Return the HQ exception for a client library exception."""
        raise NotImplementedError

    def bulk(self, payload, **kw):
        return self.lib.helpers.bulk(self.client, payload, **kw)

    def info(self):
        return self._response(self.client.info())

    def ping(self):
        return self.client.ping()

    def indices_get(self, index, **kw):
        return self._response(self.client.indices.get(index=index, **kw))

    def indices_get_alias(self):
        return self._response(self.client.indices.get_alias())

    def indices_doc_stats(self):
        return self._response(self.client.indices.stats(level="shards", metric="docs"))

    def cluster_health(self, index=None):
        return self._response(self.client.cluster.health(index=index))

    def nodes_info(self, node_id, metric):
        return self._response(self.client.nodes.info(node_id=node_id, metric=metric))

    def tasks_get(self, task_id):
        return self._response(self.client.tasks.get(task_id=task_id))

    def tasks_cancel(self, task_id):
        return self._response(self.client.tasks.cancel(task_id=task_id))

    def indices_create(self, index, metadata):
        self.client.indices.create(index=index, body=metadata)

    def indices_delete(self, index):
        self.client.indices.delete(index=index)

    def indices_refresh(self, index):
        self.client.indices.refresh(index=index, expand_wildcards="none")

    def indices_flush(self, index):
        self.client.indices.flush(index=index, expand_wildcards="none")

    def indices_open(self, index):
        self.client.indices.open(index=index)

    def indices_close(self, index, expand_wildcards="none"):
        self.client.indices.close(index=index, expand_wildcards=expand_wildcards)

    def cat_indices(self):
        return self._response(self.client.cat.indices(format="json", bytes="b"))

    def indices_update_aliases(self, actions):
        self.client.indices.update_aliases(body=actions)

    def indices_put_settings(self, index, settings):
        return self._response(self.client.indices.put_settings(index=index, body=settings))

    def indices_get_settings(self, index):
        return self._response(self.client.indices.get_settings(index=index, expand_wildcards="none"))

    def indices_validate_query(self, index, query, params):
        return self._response(self.client.indices.validate_query(index=index, body=query, params=params))

    def reindex(self, body, **kw):
        return self._response(self.client.reindex(body=body, **kw))

    def snapshot_restore(self, repository, snapshot, body=None, **kw):
        return self._response(self.client.snapshot.restore(
            repository=repository, snapshot=snapshot, body=body, **kw))


_wrap_public_methods(ElasticBackend)


class Es6Backend(ElasticBackend):
    major_version = 6
    disabled_routing = "none"
    lib = elasticsearch6
    lib_errors = (elasticsearch6.ElasticsearchException, elasticsearch6.helpers.BulkIndexError)
    _error_classes = [  # most specific first
        (elasticsearch6.ConnectionTimeout, ESConnectionTimeout),
        (elasticsearch6.ConnectionError, ESConnectionError),
        (elasticsearch6.NotFoundError, ESNotFound),
        (elasticsearch6.ConflictError, ESConflict),
        (elasticsearch6.RequestError, ESRequestError),
        (elasticsearch6.AuthorizationException, ESAuthorizationError),
    ]

    def translate_error(self, exc):
        if isinstance(exc, elasticsearch6.helpers.BulkIndexError):
            message, errors = exc.args
            return ESBulkIndexError(message, errors)
        if not isinstance(exc, elasticsearch6.TransportError):
            return ESTransportError("N/A", str(exc), exc)
        for lib_class, hq_class in self._error_classes:
            if isinstance(exc, lib_class):
                break
        else:
            hq_class = ESTransportError
        return hq_class(exc.status_code, exc.error, exc.info)

    def _make_client(self, hosts, timeout, for_export):
        from .utils import ElasticJSONSerializer
        kw = {"timeout": timeout, "serializer": ElasticJSONSerializer()}
        if for_export:
            kw.update(retry_on_timeout=True, max_retries=3, timeout=300)
        hosts = [{"host": host, "port": port} for host, port in hosts]
        return elasticsearch6.Elasticsearch(hosts, **kw)

    # documents

    def exists(self, index, type_, doc_id):
        return self.client.exists(index=index, doc_type=type_, id=doc_id)

    def get_source(self, index, type_, doc_id, source_includes=None):
        kw = {"_source_include": source_includes} if source_includes else {}
        return self.client.get_source(index=index, doc_type=type_, id=doc_id, **kw)

    def count(self, index, type_, query):
        return self.client.count(index=index, doc_type=type_, body=query)

    def mget(self, index, type_, query):
        return self.client.mget(body=query, index=index, doc_type=type_, _source=True)

    def search(self, index, type_, query, **kw):
        return self.client.search(index=index, doc_type=type_, body=query, **kw)

    def scroll(self, scroll_id, scroll):
        return self.client.scroll(scroll_id=scroll_id, scroll=scroll)

    def clear_scroll(self, scroll_id):
        self.client.clear_scroll(body={"scroll_id": [scroll_id]}, ignore=(404,))

    def index(self, index, type_, doc_id, source, refresh):
        self.client.index(index=index, doc_type=type_, body=source, id=doc_id, refresh=refresh)

    def update(self, index, type_, doc_id, payload, return_doc=False, **kw):
        if return_doc:
            kw["_source"] = "true"
        return self.client.update(index=index, doc_type=type_, id=doc_id, body=payload, **kw)

    def delete(self, index, type_, doc_id, refresh):
        self.client.delete(index=index, doc_type=type_, id=doc_id, refresh=refresh)

    def bulk_action(self, action, type_):
        """Add what this version needs to a raw bulk ``action``."""
        action["_type"] = type_
        return action

    # management

    def cluster_put_settings(self, settings, transient=True, flat_settings=True):
        set_type = "transient" if transient else "persistent"
        self.client.cluster.put_settings(body={set_type: settings}, flat_settings=flat_settings)

    def indices_put_mapping(self, index, type_, mapping):
        return self.client.indices.put_mapping(
            doc_type=type_, body=mapping, index=index, expand_wildcards="none")

    def indices_get_mapping(self, index, type_):
        response = self.client.indices.get_mapping(
            index=index, doc_type=type_, expand_wildcards="none")
        try:
            return response[index]["mappings"][type_]
        except KeyError:
            return None  # index exists but does not have a mapping

    def reindex_dest_options(self):
        return {"op_type": "create", "version_type": "external"}


class _CommCareJsonMixin:
    """Serialize what HQ's JSON encoder does (lazy strings, datetimes with
    microseconds), as ``ElasticJSONSerializer`` does for ``elasticsearch6``.
    """

    def default(self, data):
        return CommCareJSONEncoder().default(data)


class _JsonSerializer(_CommCareJsonMixin, es9_serializer.JsonSerializer):
    pass


class _CompatJsonSerializer(_CommCareJsonMixin, es9_serializer.CompatibilityModeJsonSerializer):
    pass


class _NdjsonSerializer(_CommCareJsonMixin, es9_serializer.NdjsonSerializer):
    pass


class _CompatNdjsonSerializer(_CommCareJsonMixin, es9_serializer.CompatibilityModeNdjsonSerializer):
    pass


@contextmanager
def _stable_api():
    """Silence the library's warning that an API is a technical preview.

    The tasks API has been in Elasticsearch since 2.3; the library marks it
    experimental because its response format is not specified.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", elasticsearch9.exceptions.GeneralAvailabilityWarning)
        yield


class Es9Backend(ElasticBackend):
    major_version = 9
    # ES 7+ creates system indexes (.tasks) on demand. With routing "none"
    # their shards stay unassigned, and task lookups fail with HTTP 503.
    disabled_routing = "primaries"
    lib = elasticsearch9
    lib_errors = (
        elasticsearch9.ApiError,
        elasticsearch9.TransportError,
        elasticsearch9.helpers.BulkIndexError,
    )
    _error_classes = [  # most specific first
        (elasticsearch9.ConnectionTimeout, ESConnectionTimeout),
        (elasticsearch9.ConnectionError, ESConnectionError),
        (elasticsearch9.NotFoundError, ESNotFound),
        (elasticsearch9.ConflictError, ESConflict),
        (elasticsearch9.BadRequestError, ESRequestError),
        (elasticsearch9.AuthorizationException, ESAuthorizationError),
    ]

    def _make_client(self, hosts, timeout, for_export):
        kw = {
            "request_timeout": timeout,
            "serializers": {
                serializer.mimetype: serializer() for serializer in [
                    _JsonSerializer, _CompatJsonSerializer,
                    _NdjsonSerializer, _CompatNdjsonSerializer,
                ]
            },
        }
        if for_export:
            kw.update(retry_on_timeout=True, max_retries=3, request_timeout=300)
        return elasticsearch9.Elasticsearch([f"http://{host}:{port}" for host, port in hosts], **kw)

    @staticmethod
    def _response(response):
        return getattr(response, "body", response)

    def translate_error(self, exc):
        if isinstance(exc, elasticsearch9.helpers.BulkIndexError):
            return ESBulkIndexError(str(exc.args[0]), exc.errors)
        for lib_class, hq_class in self._error_classes:
            if isinstance(exc, lib_class):
                break
        else:
            hq_class = ESTransportError
        if isinstance(exc, elasticsearch9.ApiError):
            return hq_class(exc.meta.status, exc.message, exc.body)
        return hq_class("N/A", str(exc), exc)  # no response (connection errors)

    # documents

    def exists(self, index, type_, doc_id):
        return bool(self.client.exists(index=index, id=doc_id))

    def get_source(self, index, type_, doc_id, source_includes=None):
        kw = {"source_includes": source_includes} if source_includes else {}
        return self._response(self.client.get_source(index=index, id=doc_id, **kw))

    def count(self, index, type_, query):
        query = es9_dialect.rewrite_query(query)
        return self._response(self.client.count(index=index, body=query))

    def mget(self, index, type_, query):
        return self._response(self.client.mget(index=index, body=query, source=True))

    def search(self, index, type_, query, **kw):
        query = es9_dialect.rewrite_query(query)
        query.setdefault("track_total_hits", True)
        if "size" in kw:
            # The library warns when a body field is also a parameter.
            query.setdefault("size", kw.pop("size"))
        return self._response(self.client.search(
            index=index, body=query, rest_total_hits_as_int=True, **kw))

    def scroll(self, scroll_id, scroll):
        return self._response(self.client.scroll(
            scroll_id=scroll_id, scroll=scroll, rest_total_hits_as_int=True))

    def clear_scroll(self, scroll_id):
        self.client.options(ignore_status=404).clear_scroll(scroll_id=[scroll_id])

    def index(self, index, type_, doc_id, source, refresh):
        self.client.index(index=index, id=doc_id, document=source, refresh=refresh)

    def update(self, index, type_, doc_id, payload, return_doc=False, **kw):
        if return_doc:
            payload = {**payload, "_source": True}
        return self._response(self.client.update(index=index, id=doc_id, body=payload, **kw))

    def delete(self, index, type_, doc_id, refresh):
        self.client.delete(index=index, id=doc_id, refresh=refresh)

    def bulk_action(self, action, type_):
        return action

    # management

    def indices_create(self, index, metadata):
        self.client.indices.create(index=index, body=es9_dialect.rewrite_index_metadata(metadata))

    def indices_validate_query(self, index, query, params):
        return self._response(self.client.indices.validate_query(
            index=index, body=es9_dialect.rewrite_query(query), **(params or {})))

    def cluster_put_settings(self, settings, transient=True, flat_settings=True):
        # Transient cluster settings are deprecated since 7.16.
        self.client.cluster.put_settings(persistent=settings, flat_settings=flat_settings)

    def indices_put_mapping(self, index, type_, mapping):
        mapping = es9_dialect.rewrite_mapping(mapping)
        return self._response(self.client.indices.put_mapping(
            index=index, body=mapping, expand_wildcards="none"))

    def indices_get_mapping(self, index, type_):
        response = self._response(
            self.client.indices.get_mapping(index=index, expand_wildcards="none"))
        try:
            return response[index]["mappings"] or None
        except KeyError:
            return None  # index exists but does not have a mapping

    def indices_get_alias(self):
        # Leave out hidden and system indexes (e.g. .tasks), as ES6 had none.
        return self._response(self.client.indices.get_alias(expand_wildcards="open,closed"))

    def indices_update_aliases(self, actions):
        # "_all" includes system indexes, which ES9 warns about. With "*" a
        # remove action ignores indexes that lack the alias, as with "_all".
        actions = {"actions": [
            {op: {**params, "index": "*"} if params.get("index") == "_all" else params}
            for action in actions["actions"] for op, params in action.items()
        ]}
        self.client.indices.update_aliases(body=actions)

    def tasks_get(self, task_id):
        with _stable_api():
            return self._response(self.client.tasks.get(task_id=task_id))

    def tasks_cancel(self, task_id):
        with _stable_api():
            return self._response(self.client.tasks.cancel(task_id=task_id))

    def reindex_dest_options(self):
        # ES 7+ rejects op_type=create together with version_type=external
        # (HTTP 400). External versioning alone would overwrite the tombstones
        # the multiplexer writes during a reindex, bringing deleted docs back.
        return {"op_type": "create"}
