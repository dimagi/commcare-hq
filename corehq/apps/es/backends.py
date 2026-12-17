"""Version-specific Elasticsearch client backends.

HQ talks to Elasticsearch through adapters (``client.py``). The adapters do
not call a client library directly: they call a backend, which knows how to
speak to one Elasticsearch major version.

- ``Es6Backend``: elasticsearch6 library, typed APIs (``doc_type``).
- ``Es9Backend``: elasticsearch9 library, typeless APIs. Responses are
  normalised to what HQ code expects from ES6 (plain ``dict`` objects, integer
  ``hits.total``), and request bodies are rewritten for DSL that changed
  (see ``es9_dialect``).
"""
import json

from django.conf import settings

from corehq.util.es.elasticsearch import elasticsearch6, elasticsearch9
from corehq.util.json import CommCareJSONEncoder

from . import es9_dialect

DEFAULT_CLUSTER = "default"
SECONDARY_CLUSTER = "secondary"


class ClusterConfig:
    """Connection details for one Elasticsearch cluster."""

    def __init__(self, name, hosts, port, major_version):
        self.name = name
        self.hosts = list(hosts)
        self.port = port
        self.major_version = int(major_version)

    def host_port_pairs(self):
        pairs = []
        for hostspec in self.hosts:
            host, delim, port = hostspec.partition(":")
            pairs.append((host, int(port) if delim else self.port))
        return pairs

    def __repr__(self):
        return f"<ClusterConfig {self.name} v{self.major_version} {self.hosts}:{self.port}>"


def get_cluster_config(cluster=DEFAULT_CLUSTER):
    if cluster == DEFAULT_CLUSTER:
        hosts = list(getattr(settings, "ELASTICSEARCH_HOSTS", []) or [])
        if not hosts:
            hosts = [settings.ELASTICSEARCH_HOST]
        return ClusterConfig(
            DEFAULT_CLUSTER, hosts, settings.ELASTICSEARCH_PORT,
            settings.ELASTICSEARCH_MAJOR_VERSION,
        )
    if cluster == SECONDARY_CLUSTER:
        conf = getattr(settings, "ELASTICSEARCH_SECONDARY_CLUSTER", None)
        if not conf:
            raise ValueError("ELASTICSEARCH_SECONDARY_CLUSTER is not configured")
        return ClusterConfig(
            SECONDARY_CLUSTER, conf["HOSTS"], conf.get("PORT", 9200), conf["MAJOR_VERSION"],
        )
    raise ValueError(f"unknown cluster: {cluster!r}")


def secondary_cluster_configured():
    return bool(getattr(settings, "ELASTICSEARCH_SECONDARY_CLUSTER", None))


def make_backend(config, for_export=False):
    backend_cls = {6: Es6Backend, 9: Es9Backend}.get(config.major_version)
    if backend_cls is None:
        raise ValueError(f"unsupported Elasticsearch version: {config}")
    return backend_cls(config, for_export=for_export)


class Es6Backend:
    major_version = 6
    lib = elasticsearch6
    BulkIndexError = elasticsearch6.helpers.BulkIndexError

    def __init__(self, config, for_export=False):
        from .utils import ElasticJSONSerializer
        self.config = config
        kw = {
            "timeout": settings.ES_SEARCH_TIMEOUT,
            "serializer": ElasticJSONSerializer(),
        }
        if for_export:
            kw.update(retry_on_timeout=True, max_retries=3, timeout=300)
        hosts = [{"host": h, "port": p} for h, p in config.host_port_pairs()]
        self.client = elasticsearch6.Elasticsearch(hosts, **kw)

    # --- documents ---------------------------------------------------------
    def exists(self, index, type_, doc_id):
        return self.client.exists(index, type_, doc_id)

    def get_source(self, index, type_, doc_id, source_includes=None):
        kw = {"_source_include": source_includes} if source_includes else {}
        return self.client.get_source(index, type_, doc_id, **kw)

    def count(self, index, type_, body):
        return self.client.count(index, type_, body)

    def mget(self, index, type_, body):
        return self.client.mget(body, index, type_, _source=True)

    def search(self, index, type_, body, **kw):
        return self.client.search(index, type_, body, **kw)

    def scroll(self, scroll_id, scroll):
        return self.client.scroll(scroll_id=scroll_id, scroll=scroll)

    def clear_scroll(self, scroll_id):
        self.client.clear_scroll(body={"scroll_id": [scroll_id]}, ignore=(404,))

    def index(self, index, type_, doc_id, source, refresh):
        self.client.index(index, type_, source, doc_id, refresh=refresh)

    def update(self, index, type_, doc_id, payload, return_doc=False, **kw):
        if return_doc:
            kw["_source"] = "true"
        return self.client.update(index, type_, doc_id, payload, **kw)

    def delete(self, index, type_, doc_id, refresh):
        self.client.delete(index, type_, doc_id, refresh=refresh)

    def bulk_action(self, action, type_):
        action["_type"] = type_
        return action

    def bulk(self, payload, **kw):
        return elasticsearch6.helpers.bulk(self.client, payload, **kw)

    # --- management --------------------------------------------------------
    def info(self):
        return self.client.info()

    def ping(self):
        return self.client.ping()

    def indices_get(self, index, **kw):
        return self.client.indices.get(index, **kw)

    def indices_get_alias(self):
        return self.client.indices.get_alias()

    def cluster_health(self, index=None):
        return self.client.cluster.health(index)

    def cluster_put_settings(self, settings_, transient=True, flat_settings=True):
        set_type = "transient" if transient else "persistent"
        self.client.cluster.put_settings({set_type: settings_}, flat_settings=flat_settings)

    def nodes_info(self, node_id, metric):
        return self.client.nodes.info(node_id, metric)

    def tasks_get(self, task_id):
        return self.client.tasks.get(task_id=task_id)

    def tasks_cancel(self, task_id):
        return self.client.tasks.cancel(task_id)

    def indices_create(self, index, metadata):
        self.client.indices.create(index, metadata)

    def indices_delete(self, index):
        self.client.indices.delete(index)

    def indices_refresh(self, index_csv):
        self.client.indices.refresh(index_csv, expand_wildcards="none")

    def cat_indices(self):
        return self.client.cat.indices(format="json", bytes="b")

    def indices_flush(self, index):
        self.client.indices.flush(index, expand_wildcards="none")

    def indices_close(self, index):
        self.client.indices.close(index, expand_wildcards="none")

    def indices_update_aliases(self, body):
        self.client.indices.update_aliases(body)

    def indices_put_settings(self, index, settings_):
        return self.client.indices.put_settings(settings_, index)

    def indices_put_mapping(self, index, type_, mapping):
        return self.client.indices.put_mapping(
            doc_type=type_, body=mapping, index=index, expand_wildcards="none")

    def indices_get_mapping(self, index, type_):
        response = self.client.indices.get_mapping(index, type_, expand_wildcards="none")
        try:
            return response[index]["mappings"][type_]
        except KeyError:
            return None

    def indices_get_settings(self, index):
        return self.client.indices.get_settings(index, expand_wildcards="none")

    def indices_validate_query(self, index, body, params):
        return self.client.indices.validate_query(body=body, index=index, params=params)

    def indices_doc_stats(self):
        return self.client.indices.stats(level="shards", metric="docs")

    def reindex_dest_options(self):
        # ES6 accepts external versioning together with op_type=create
        return {"op_type": "create", "version_type": "external"}

    def reindex(self, body, **kw):
        return self.client.reindex(body, **kw)

    def wrap_mappings(self, type_, mapping):
        return {type_: mapping}


class _CommCareJsonMixin:
    def default(self, data):
        return CommCareJSONEncoder().default(data)

    def json_dumps(self, data):
        return json.dumps(
            data, cls=CommCareJSONEncoder, ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8", "surrogatepass")


class _Es9JsonSerializer(_CommCareJsonMixin, elasticsearch9.serializer.JsonSerializer):
    pass


class _Es9CompatJsonSerializer(_CommCareJsonMixin, elasticsearch9.serializer.CompatibilityModeJsonSerializer):
    pass


class _Es9NdjsonSerializer(_CommCareJsonMixin, elasticsearch9.serializer.NdjsonSerializer):
    pass


class _Es9CompatNdjsonSerializer(_CommCareJsonMixin, elasticsearch9.serializer.CompatibilityModeNdjsonSerializer):
    pass


def _body(response):
    """elasticsearch9 returns ``ObjectApiResponse``; HQ code expects ``dict``."""
    return getattr(response, "body", response)


class Es9Backend:
    major_version = 9
    lib = elasticsearch9
    BulkIndexError = elasticsearch9.helpers.BulkIndexError

    def __init__(self, config, for_export=False):
        self.config = config
        kw = {
            "request_timeout": settings.ES_SEARCH_TIMEOUT,
            "serializers": {
                "application/json": _Es9JsonSerializer(),
                "application/x-ndjson": _Es9NdjsonSerializer(),
                "application/vnd.elasticsearch+json": _Es9CompatJsonSerializer(),
                "application/vnd.elasticsearch+x-ndjson": _Es9CompatNdjsonSerializer(),
            },
        }
        if for_export:
            kw.update(retry_on_timeout=True, max_retries=3, request_timeout=300)
        hosts = [f"http://{h}:{p}" for h, p in config.host_port_pairs()]
        self.client = elasticsearch9.Elasticsearch(hosts, **kw)

    # --- documents ---------------------------------------------------------
    def exists(self, index, type_, doc_id):
        return bool(self.client.exists(index=index, id=doc_id))

    def get_source(self, index, type_, doc_id, source_includes=None):
        kw = {"source_includes": source_includes} if source_includes else {}
        return _body(self.client.get_source(index=index, id=doc_id, **kw))

    def count(self, index, type_, body):
        return _body(self.client.count(index=index, body=es9_dialect.rewrite_query(body)))

    def mget(self, index, type_, body):
        return _body(self.client.mget(index=index, body=body, source=True))

    def search(self, index, type_, body, **kw):
        body = es9_dialect.rewrite_query(body)
        body.setdefault("track_total_hits", True)
        if "_source_include" in kw:
            kw["source_includes"] = kw.pop("_source_include")
        return _body(self.client.search(
            index=index, body=body, rest_total_hits_as_int=True, **kw))

    def scroll(self, scroll_id, scroll):
        return _body(self.client.scroll(
            scroll_id=scroll_id, scroll=scroll, rest_total_hits_as_int=True))

    def clear_scroll(self, scroll_id):
        self.client.options(ignore_status=404).clear_scroll(scroll_id=[scroll_id])

    def index(self, index, type_, doc_id, source, refresh):
        self.client.index(index=index, id=doc_id, document=source, refresh=refresh)

    def update(self, index, type_, doc_id, payload, return_doc=False, **kw):
        if return_doc:
            kw["source"] = True
        return _body(self.client.update(index=index, id=doc_id, body=payload, **kw))

    def delete(self, index, type_, doc_id, refresh):
        self.client.delete(index=index, id=doc_id, refresh=refresh)

    def bulk_action(self, action, type_):
        return action

    def bulk(self, payload, **kw):
        return elasticsearch9.helpers.bulk(self.client, payload, **kw)

    # --- management --------------------------------------------------------
    def info(self):
        return _body(self.client.info())

    def ping(self):
        return self.client.ping()

    def indices_get(self, index, **kw):
        return _body(self.client.indices.get(index=index, **kw))

    def indices_get_alias(self):
        return _body(self.client.indices.get_alias())

    def cluster_health(self, index=None):
        return _body(self.client.cluster.health(index=index))

    def cluster_put_settings(self, settings_, transient=True, flat_settings=True):
        # transient cluster settings are deprecated since 7.16: always persistent
        self.client.cluster.put_settings(persistent=settings_, flat_settings=flat_settings)

    def nodes_info(self, node_id, metric):
        return _body(self.client.nodes.info(node_id=node_id, metric=metric))

    def tasks_get(self, task_id):
        return _body(self.client.tasks.get(task_id=task_id))

    def tasks_cancel(self, task_id):
        return _body(self.client.tasks.cancel(task_id=task_id))

    def indices_create(self, index, metadata):
        metadata = metadata or {}
        self.client.indices.create(index=index, body=metadata)

    def indices_delete(self, index):
        self.client.indices.delete(index=index)

    def indices_refresh(self, index_csv):
        self.client.indices.refresh(index=index_csv, expand_wildcards="none")

    def cat_indices(self):
        return _body(self.client.cat.indices(format="json", bytes="b"))

    def indices_flush(self, index):
        self.client.indices.flush(index=index, expand_wildcards="none")

    def indices_close(self, index):
        self.client.indices.close(index=index, expand_wildcards="none")

    def indices_update_aliases(self, body):
        self.client.indices.update_aliases(body=body)

    def indices_put_settings(self, index, settings_):
        return _body(self.client.indices.put_settings(index=index, settings=settings_))

    def indices_put_mapping(self, index, type_, mapping):
        return _body(self.client.indices.put_mapping(
            index=index, body=mapping, expand_wildcards="none"))

    def indices_get_mapping(self, index, type_):
        response = _body(self.client.indices.get_mapping(index=index, expand_wildcards="none"))
        try:
            return response[index]["mappings"] or None
        except KeyError:
            return None

    def indices_get_settings(self, index):
        return _body(self.client.indices.get_settings(index=index, expand_wildcards="none"))

    def indices_validate_query(self, index, body, params):
        return _body(self.client.indices.validate_query(
            index=index, body=es9_dialect.rewrite_query(body), **(params or {})))

    def indices_doc_stats(self):
        return _body(self.client.indices.stats(level="shards", metric="docs"))

    def reindex_dest_options(self):
        # ES7+ rejects op_type=create with version_type=external (HTTP 400), and
        # external versioning alone would overwrite tombstones written by the
        # multiplexer, resurrecting deleted docs.
        return {"op_type": "create"}

    def reindex(self, body, **kw):
        return _body(self.client.reindex(body=body, **kw))

    def wrap_mappings(self, type_, mapping):
        return mapping
