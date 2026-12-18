"""HQ Elasticsearch client logic (adapters)."""
import copy
import json
import logging
from enum import Enum
from functools import cached_property

from django.conf import settings

from memoized import memoized

from dimagi.utils.chunked import chunked

from corehq.apps.es import const
from corehq.apps.es.filters import term
from corehq.toggles import ES_QUERY_PREFERENCE
from corehq.util.global_request import get_request_domain
from corehq.util.metrics import (
    limit_domains,
    metrics_counter,
    metrics_histogram_timer,
)

from .const import (
    HQ_CASE_SEARCH_INDEX_CANONICAL_NAME,
    INDEX_CONF_REINDEX,
    INDEX_CONF_STANDARD,
    INDEX_SLOWLOG_CONF,
    SCROLL_KEEPALIVE,
    SCROLL_SIZE,
)
from .exceptions import (
    ESBulkIndexError,
    ESError,
    ESNotFound,
    ESSearchRejected,
    ESShardFailure,
    ESTransportError,
    TaskError,
    TaskMissing,
)
from .backends import Es6Backend, Es9Backend
from .index.analysis import DEFAULT_ANALYSIS
from .utils import index_runtime_name

log = logging.getLogger(__name__)

# The Elasticsearch clusters HQ can talk to. The default cluster is configured
# by ELASTICSEARCH_HOSTS (or _HOST), ELASTICSEARCH_PORT and
# ELASTICSEARCH_MAJOR_VERSION. The secondary cluster, configured by
# ELASTICSEARCH_SECONDARY_CLUSTER, exists while upgrading to a new major
# version.
DEFAULT_CLUSTER = "default"
SECONDARY_CLUSTER = "secondary"


class BaseAdapter:
    """Base adapter that includes methods common to all adapters."""

    def __init__(self, cluster=DEFAULT_CLUSTER):
        self.cluster = cluster
        self._backend = get_backend(cluster=cluster)

    @property
    def _es(self):
        """The client library's ``Elasticsearch`` instance.

        Prefer adapter methods: calls made with it are not version-aware.
        """
        return self._backend.client

    def info(self):
        """Return the Elasticsearch server info."""
        try:
            return self._backend.info()
        except ESTransportError as exc:
            raise ESError("Elasticsearch is unavailable") from exc

    def ping(self):
        """Ping the Elasticsearch service."""
        try:
            return self._backend.ping()
        except ESTransportError as exc:
            raise ESError("Elasticsearch is unavailable") from exc

    @property
    def elastic_major_version(self):
        return self.elastic_version[0]

    @cached_property
    def elastic_version(self):
        cluster_info = self.info()
        try:
            version = tuple(int(v) for v in cluster_info["version"]["number"].split("."))
        except (KeyError, ValueError):
            version = ()
        if version:
            return version
        raise ESError(f"invalid elasticsearch info: {cluster_info!r}")


class ElasticManageAdapter(BaseAdapter):

    def index_exists(self, index):
        """Check if ``index`` refers to a valid index identifier (index name or
        alias).

        :param index: ``str`` index name or alias
        :returns: ``bool``
        """
        self._validate_single_index(index)
        try:
            if self._backend.indices_get(index, expand_wildcards="none"):
                return True
        except ESNotFound:
            pass
        return False

    def get_indices(self):
        """Return the cluster index information of active indices.

        :returns: ``dict``
        """
        return self._backend.indices_get("_all")

    def get_aliases(self):
        """Return the cluster aliases information.

        :returns: ``dict`` with format ``{<alias>: [<index>, ...], ...}``
        """
        aliases = {}
        aliases_obj = self._backend.indices_get_alias()
        for index, alias_info in aliases_obj.items():
            for alias in alias_info.get("aliases", {}):
                aliases.setdefault(alias, []).append(index)
        return aliases

    def cluster_health(self, index=None):
        """Return the Elasticsearch cluster health."""
        if index is not None:
            self._validate_single_index(index)
        return self._backend.cluster_health(index)

    def cluster_routing(self, *, enabled):
        """Enable or disable cluster routing.

        :param enabled: ``bool`` whether to enable or disable routing
        """
        value = "all" if enabled else self._backend.disabled_routing
        self._cluster_put_settings({"cluster.routing.allocation.enable": value})

    def _cluster_put_settings(self, settings, transient=True, is_flat=True):
        self._backend.cluster_put_settings(settings, transient=transient, flat_settings=is_flat)

    def get_node_info(self, node_id, metric):
        """Return a specific metric from the node info for an Elasticsearch node.

        :param node_id: ``str`` ID of the node
        :param metric: ``str`` name of the metric to fetch
        :returns: deserialized JSON (``dict``, ``list``, ``str``, etc)
        """
        return self._backend.nodes_info(node_id, metric)["nodes"][node_id][metric]

    def get_task(self, task_id):
        """Return the details for an active task

        :param task_id: ``str`` ID of the task
        :returns: ``dict`` of task details
        :raises: ``TaskError`` or ``TaskMissing`` (subclass of ``TaskError``)
        """
        try:
            task_details = self._backend.tasks_get(task_id)
            task_info = task_details['task']
            task_info['completed'] = task_details['completed']
            # A finished task carries its outcome: "error" when it failed
            # (e.g. remote host not whitelisted), else "response".
            for key in ("error", "response"):
                if key in task_details:
                    task_info[key] = task_details[key]
        except ESNotFound as e:
            # unknown task id provided
            raise TaskMissing(e)
        return task_info

    def cancel_task(self, task_id):
        """
        Cancells a running task in ES

        :param task_id: ``str`` ID of the task
        :returns: ``dict`` of task details
        :raises: ``TaskError`` or ``TaskMissing`` (subclass of ``TaskError``)
        """
        result = self._backend.tasks_cancel(task_id)
        return self._parse_task_result(result)

    @staticmethod
    def _parse_task_result(result, *, _return_one=True):
        """Parse the ``tasks.list()`` output and return a dictionary of task
        details.

        :param result: Elasticsearch ``/_tasks`` response
        :param _return_one: ``bool`` (default ``True``) verify that there is
                            only one task result and return the details for that
                            task only.  Setting to ``False`` changes the return
                            value, returning a dictionary of one or more tasks,
                            keyed by their ``task_id`` (used for tests, but is
                            not necessarily a "for testing only" feature).
        :returns: ``dict``
        :raises: ``TaskError`` or ``TaskMissing`` (subclass of ``TaskError``)
        """
        tasks = {}
        for node_name, info in result.get("nodes", {}).items():
            for task_id, details in info.get("tasks", {}).items():
                tasks[task_id] = details
        if tasks:
            if not _return_one:
                return tasks
            if len(tasks) == 1:
                return list(tasks.values()).pop()
        try:
            failures = result["node_failures"]
            failure = failures.pop()
            if not failures and failure["type"] == "failed_node_exception":
                cause = failure["caused_by"]
                if cause["type"] == "resource_not_found_exception":
                    raise TaskMissing(cause)
        except (KeyError, IndexError):
            # task info format is not what we expected
            pass
        raise TaskError(result)

    def index_create(self, index, metadata=None):
        """Create a new index.

        :param index: ``str`` index name
        :param metadata: ``dict`` full index metadata (mappings, settings, etc)
        """
        self._validate_single_index(index)
        self._backend.indices_create(index, metadata)

    def index_delete(self, index):
        """Delete an existing index.

        :param index: ``str`` index name
        """
        self._validate_single_index(index)
        self._backend.indices_delete(index)

    def index_refresh(self, index):
        """Convenience method for refreshing a single index."""
        self.indices_refresh([index])

    def indices_refresh(self, indices):
        """Refresh a list of indices.

        :param indices: iterable of index names or aliases
        """
        if not isinstance(indices, (list, tuple, set)):
            raise ValueError(f"invalid list of indices: {indices}")
        for index in indices:
            self._validate_single_index(index)
        self._backend.indices_refresh(",".join(indices))

    def indices_doc_stats(self):
        """Return per-shard document stats for every index.

        :returns: ``dict`` (the ``_stats/docs`` response at shard level)
        """
        return self._backend.indices_doc_stats()

    def indices_info(self):
        """Retrieve meta information about all the indices in the cluster. This will also return closed indices
        :returns: ``dict`` A dict with index name in keys and index meta information.
        """
        indices_info = self._backend.cat_indices()
        filtered_indices_info = {}
        for info in indices_info:
            if info['index'].startswith('.'):
                # Elasticsearch system index, ignore
                continue
            filtered_indices_info[info['index']] = {
                'health': info['health'],
                'primary_shards': info['pri'],
                'replica_shards': info['rep'],
                'doc_count': info['docs.count'],
                'size_on_disk': info['store.size'],  # in bytes
            }
        return filtered_indices_info

    def index_flush(self, index):
        """Flush an index.

        :param index: ``str`` index name
        """
        self._validate_single_index(index)
        self._backend.indices_flush(index)

    def index_close(self, index):
        """Close an index.

        :param index: ``str`` index name
        """
        self._validate_single_index(index)
        self._backend.indices_close(index)

    def indices_close(self, indices):
        """Close indices given as a comma-separated string (``_all`` closes
        every open index). Used by snapshot restores.
        """
        self._backend.indices_close(indices, expand_wildcards="open")

    def indices_open(self, indices):
        """Open indices given as a comma-separated string."""
        self._backend.indices_open(indices)

    def snapshot_restore(self, repository, snapshot, body=None, **kw):
        """Restore a snapshot (see the Elasticsearch snapshot restore API)."""
        return self._backend.snapshot_restore(repository, snapshot, body=body, **kw)

    def index_put_alias(self, index, name):
        """Assign an alias to an existing index. This uses the
        ``Elasticsearch.update_aliases()`` method to perform both 'remove' and
        'add' actions simultaneously, which is atomic on the server-side. This
        ensures that the alias is **only** assigned to one index at a time, and
        that (if present) an existing alias does not vanish momentarily.

        See: https://www.elastic.co/guide/en/elasticsearch/reference/current/indices-aliases.html

        :param index: ``str`` name of the index to be aliased
        :param name: ``str`` name of the alias to assign to ``index``
        """
        self._validate_single_index(index)
        self._validate_single_index(name)
        # remove the alias (if assigned) and (re)assign it in a single request
        self._backend.indices_update_aliases({"actions": [
            {"remove": {"index": "_all", "alias": name}},
            {"add": {"index": index, "alias": name}},
        ]})

    def index_set_replicas(self, index, replicas):
        """Set the number of replicas for an index.

        :param index: ``str`` index for which to change the replicas
        :param replicas: ``int`` number of replicas
        """
        self._validate_single_index(index)
        settings = {"index.number_of_replicas": replicas}
        self._index_put_settings(index, settings)

    def index_configure_for_reindex(self, index):
        """Update an index with settings optimized for reindexing.

        :param index: ``str`` index for which to change the settings
        """
        self._validate_single_index(index)
        return self._index_put_settings(index, INDEX_CONF_REINDEX)

    def index_configure_for_standard_ops(self, index):
        """Update an index with settings optimized standard HQ performance.

        :param index: ``str`` index for which to change the settings
        """
        standard_settings = INDEX_CONF_STANDARD | INDEX_SLOWLOG_CONF
        return self._index_put_settings(index, standard_settings)

    def index_configure_slow_logs(self, index):
        """Update an index with settings to collect logs on slow requests

        :param index: ``str`` index for which to change the settings
        """
        return self._index_put_settings(index, INDEX_SLOWLOG_CONF)

    def _index_put_settings(self, index, settings):
        self._validate_single_index(index)
        if not (list(settings) == ["index"]
                or all(key.startswith("index.") for key in settings)):
            raise ValueError(f"Invalid index settings: {settings}")
        return self._backend.indices_put_settings(index, settings)

    def index_put_mapping(self, index, type_, mapping):
        """Update the mapping for a doc type on an index.

        :param index: ``str`` index where the mapping should be updated
        :param type_: ``str`` doc type to update on the index
        :param mapping: ``dict`` mapping for the provided doc type
        """
        self._validate_single_index(index)
        return self._backend.indices_put_mapping(index, type_, mapping)

    def index_get_mapping(self, index, type_):
        """Returns the current mapping for a doc type on an index.

        :param index: ``str`` index to fetch the mapping from
        :param type_: ``str`` doc type to fetch the mapping for
        :returns: mapping ``dict`` or ``None`` if index does not have a mapping
        """
        self._validate_single_index(index)
        return self._backend.indices_get_mapping(index, type_)

    def index_get_settings(self, index, values=None):
        """Returns the current settings for an index.

        :param index: ``str`` index to fetch settings for
        :param values: Optional collection of explicit settings to provide in
            the return value. If ``None`` (the default) all settings are
            returned.
        :returns: ``dict``
        :raises: ``KeyError`` (only if invalid ``values`` are provided)
        """
        self._validate_single_index(index)
        settings = self._backend.indices_get_settings(index)[index]["settings"]["index"]
        if values is None:
            return settings
        return {k: settings[k] for k in values}

    def index_validate_query(self, index, query, params={}):
        """Returns True if passed `query` is valid else will return false"""
        validation = self._backend.indices_validate_query(index, query, params)
        return validation['valid']

    @staticmethod
    def _validate_single_index(index):
        """Verify that the provided index is a valid, single index

        - is non-zero
        - is not ``_all``
        - does not contain commas (``,``)
        - does not contain wildcards (i.e. asterisks, ``*``).

        See: https://www.elastic.co/guide/en/elasticsearch/reference/current/indices-get-index.html#get-index-api-path-params

        :param index: index name or alias
        """  # noqa: E501
        if not index:
            raise ValueError(f"invalid index: {index}")
        elif index == "_all":
            raise ValueError("refusing to operate on all indices")
        elif "," in index:
            raise ValueError(f"refusing to operate on multiple indices: {index}")
        elif "*" in index:
            raise ValueError(f"refusing to operate with index wildcards: {index}")

    def reindex(
            self, source, dest, wait_for_completion=False,
            refresh=False, batch_size=1000, requests_per_second=None,
            copy_doc_ids=True, query=None, purge_ids=False, remote=None
    ):
        """
        Starts the reindex process in elastic search cluster

        :param source: ``str`` name of the source index
        :param dest: ``str`` name of the destination index
        :param wait_for_completion: ``bool`` would block the request until reindex is complete
        :param refresh: ``bool`` refreshes index
        :param requests_per_second: ``int`` throttles rate at which reindex issues batches of
                            index operations by padding each batch with a wait time.
        :param batch_size: ``int`` The size of the scroll batch used by the reindex process. larger
                           batches may process more quickly but risk errors if the documents are too
                           large. 1000 is the recommended maximum and elasticsearch default,
                           and can be reduced if you encounter scroll timeouts.
        :param query: ``dict`` optional parameter to include a term query to filter which documents are included in
                      the reindex
        :param purge_ids: ``bool`` if True, will remove the _id field from the documents
        :param remote: ``dict`` optional ``source.remote`` of a reindex from
                       another cluster (``{"host": "http://es6-host:9200"}``).
                       The reindex then runs on this manager's cluster and
                       pulls ``source`` from the remote one, which must be
                       listed in this cluster's ``reindex.remote.whitelist``.
        :returns: None if wait_for_completion is True else would return task_id of reindex task
        """

        # More info on "op_type" and "version_type"
        # https://www.elastic.co/guide/en/elasticsearch/reference/5.6/docs-reindex.html

        reindex_body = {
            "source": {
                "index": source,
                "size": batch_size,
            },
            "dest": {
                "index": dest,
                **self._backend.reindex_dest_options(),
            },
            "conflicts": "proceed"
        }

        if copy_doc_ids or purge_ids:
            reindex_body["script"] = {
                "lang": "painless",
                "source": ""
            }
            script_parts = []

            if purge_ids:
                script_parts.append("""
                    if (ctx._source.containsKey('_id')) {
                        ctx._source.remove('_id');
                    }
                """)

            if source == const.HQ_USERS_INDEX_NAME:
                # Remove password field from users index
                script_parts.append("""
                    ctx._source.remove('password');
                """)

            if copy_doc_ids:
                # Add doc_id field to the documents
                script_parts.append("""
                    if (!ctx._source.containsKey('doc_id')) {
                        ctx._source['doc_id'] = ctx._id;
                    }
                """)

            reindex_body["script"]["source"] = " ".join(script_parts)

        reindex_kwargs = {
            "wait_for_completion": wait_for_completion,
            "refresh": refresh,
        }

        if requests_per_second:
            reindex_kwargs["requests_per_second"] = requests_per_second

        if query:
            reindex_body["source"]["query"] = {"term": query}

        if remote:
            reindex_body["source"]["remote"] = remote

        reindex_info = self._backend.reindex(reindex_body, **reindex_kwargs)
        if not wait_for_completion:
            return reindex_info['task']


class ElasticDocumentAdapter(BaseAdapter):
    """Base for subclassing document-specific adapters.

    Subclasses must define the following:

    - ``mapping``: attribute (``dict``)
    - ``from_python(...)``: classmethod for converting models into Elastic format
    """

    analysis = DEFAULT_ANALYSIS
    settings_key = None

    # Model class whose objects are to be saved in ES.
    # This variable be used in data transformation logic
    model_cls = None

    # Name of the index as referred in HQ world
    canonical_name = None

    # For adapter of sub indices,
    # this property is the cname of the parent index
    parent_index_cname = None

    def __init__(self, index_name, type_, cluster=DEFAULT_CLUSTER):
        """A document adapter for a single index.

        :param index_name: the name of the index that this adapter interacts with
        :param type_: the index ``_type`` for the mapping
        :param cluster: the name of the cluster the index lives on
        """
        super().__init__(cluster)
        self.index_name = index_name
        self.type = type_

    @property
    def manager(self):
        """The management adapter for the cluster this index lives on."""
        return get_manager(self.cluster)

    def export_adapter(self):
        """Get an instance of this document adapter configured for "export"
        queries (i.e. the low-level Elasticsearch client object is configured
        with longer request timeouts, etc).
        """
        adapter = copy.copy(self)
        adapter._backend = get_backend(for_export=True, cluster=self.cluster)
        return adapter

    def from_python(self, doc):
        """Transform a Python model object or model dict into the json-serializable (``dict``)
        format suitable for indexing in Elasticsearch.

        :param doc: document (instance of a Python model) or a dict representation of that model
        :returns: ``tuple`` of ``(doc_id, source_dict)`` suitable for being
                  indexed/updated/deleted in Elasticsearch
        """
        if isinstance(doc, self.model_cls):
            doc_dict = doc.to_json()
        elif isinstance(doc, dict):
            doc_dict = copy.copy(doc)
        else:
            raise TypeError(f"Unkown type {type(doc)}")
        return self._from_dict(doc_dict)

    def _from_dict(self, model_dict):
        """
        Transforms a model dict to a JSON serializable dict suitable for indexing in elasticsearch.
        """
        model_dict['doc_id'] = model_dict['_id']
        return model_dict.pop('_id'), model_dict

    def to_json(self, doc):
        """Convenience method that returns the full "from python" document
        (including the ``_id`` key, if present) as it would be returned by an
        adapter ``search`` result.

        This method is not used by the adapter itself, and is only present for
        other code which wishes to work with documents in a couch-like format.

        :param doc: document (instance of a Python model)
        """
        _id, source = self.from_python(doc)
        if _id is not None:
            source["_id"] = _id
        return source

    def exists(self, doc_id):
        """Check if a document exists for the provided ``doc_id``

        Equivalent to the legacy ``ElasticsearchInterface.doc_exists(...)``
        method.

        :param doc_id: ``str`` ID of the document to be checked
        :returns: ``bool``
        """
        return self._backend.exists(self.index_name, self.type, doc_id)

    def get(self, doc_id, source_includes=None):
        """Return the document for the provided ``doc_id``

        Equivalent to the legacy ``ElasticsearchInterface.get_doc(...)`` method.

        :param doc_id: ``str`` ID of the document to be fetched
        :param source_includes: a list of fields to extract and return. If
                                ``None`` (the default), the entire document is
                                returned.
        :returns: ``dict``
        """
        doc = self._backend.get_source(self.index_name, self.type, doc_id, source_includes)
        # TODO: standardize all result collections returned by this class.
        doc["_id"] = doc_id
        return doc

    def count(self, query):
        """Return the number of documents matched by the ``query``

        :param query: ``dict`` query body
        :returns: ``int``
        """
        query = self._prepare_count_query(query)
        try:
            return self._backend.count(self.index_name, self.type, query).get("count")
        except ESTransportError as exc:
            if self._is_search_rejection(exc):
                raise ESSearchRejected(exc)
            raise

    def _prepare_count_query(self, query):
        """TODO: move this logic to the calling class (the low-level adapter
        should not be performing this type of manipulation).
        """
        # pagination params are not required and not supported in ES count API
        query = query.copy()
        for extra in ["size", "sort", "from", "to", "_source"]:
            query.pop(extra, None)
        return query

    def get_docs(self, doc_ids):
        """Return multiple docs for the provided ``doc_ids``

        Equivalent to the legacy ``ElasticsearchInterface.get_bulk_docs(...)``
        method.

        :param doc_ids: iterable of document IDs (``str``'s)
        :returns: ``dict``
        """
        docs = []
        result = self._mget({"ids": doc_ids})
        # TODO: check for shard failures
        for doc_result in result["docs"]:
            if "error" in doc_result:
                raise ESError(doc_result["error"].get("reason", "multi-get error"))
            if doc_result["found"]:
                # TODO: standardize all result collections returned by this class.
                self._fix_hit(doc_result)
                docs.append(doc_result["_source"])
        return docs

    def iter_docs(self, doc_ids, chunk_size=100):
        """Return a generator which fetches documents in chunks.

        :param doc_ids: iterable of document IDs (``str`` s)
        :param chunk_size: ``int`` number of documents to fetch per query
        :yields: ``dict`` documents
        """
        # TODO: standardize all result collections returned by this class.
        for ids_chunk in chunked(doc_ids, chunk_size):
            yield from self.get_docs(ids_chunk)

    def _mget(self, query):
        """Perform an ``mget`` request and return the result.

        :param query: ``dict`` mget query
        """
        return self._backend.mget(self.index_name, self.type, query)

    def search(self, query, **kw):
        """Perform a query (search) and return the result.

        :param query: ``dict`` search query to execute
        :param kw: extra parameters passed directly to the
                     underlying ``elasticsearch.Elasticsearch.search()`` method.
        :returns: ``dict``
        """
        # TODO:
        # - standardize all result collections returned by this class.
        # - remove **kw and standardize which arguments HQ uses
        try:
            result = self._search(query, **kw)
            self._fix_hits_in_result(result)
            self._report_and_fail_on_shard_failures(result, {"index": self.canonical_name})
        except ESTransportError as exc:
            if self._is_search_rejection(exc):
                raise ESSearchRejected(exc)
            raise ESError(exc)
        return result

    def _search(self, query, **kw):
        """Perform a "low-level" search and return the raw result. This is
        split into a separate method for ease of testing the result format.
        """
        domain = get_request_domain()
        if ES_QUERY_PREFERENCE.enabled(domain):
            # Use domain as key to route to a consistent set of shards.kwargs
            # See https://www.elastic.co/guide/en/elasticsearch/reference/5.6/search-request-preference.html
            if 'preference' not in kw:
                kw['preference'] = domain

        with metrics_histogram_timer(
                'commcare.elasticsearch.search.timing',
                timing_buckets=(1, 10),
                tags={
                    'index': self.canonical_name,
                    'domain': limit_domains(domain),
                },
        ):
            return self._backend.search(self.index_name, self.type, query, **kw)

    def scroll(self, query, scroll=SCROLL_KEEPALIVE, size=None):
        """Perfrom a scrolling search, yielding each doc until the entire context
        is exhausted.

        :param query: ``dict`` raw search query.
        :param scroll: ``str`` time value specifying how long the Elastic
                       cluster should keep the search context alive.
        :param size: ``int`` scroll size (number of documents per "scroll" page)
                     When set to ``None`` (the default), the default scroll size
                     is used.
        :yields: ``dict`` documents
        """
        # TODO: standardize all result collections returned by this class.
        try:
            for result in self._scroll(query, scroll, size):
                self._report_and_fail_on_shard_failures(result, {"index": self.canonical_name})
                self._fix_hits_in_result(result)
                for hit in result["hits"]["hits"]:
                    yield hit
        except ESTransportError as e:
            if self._is_search_rejection(e):
                raise ESSearchRejected(e)
            raise ESError(e)

    def _scroll(self, query, scroll, size):
        """Perform one or more scroll requests to completely exhaust a scrolling
        search context.

        :param query: ``dict`` search query to execute
        :param scroll: ``str`` duration to keep scroll context alive
        :param size: ``int`` scroll size (number of documents per "scroll" page)
        :yields: ``dict``s of Elasticsearch result objects

        Providing a query with ``size`` specified as well as the ``size``
        keyword argument is ambiguous, and Elastic docs do not say what happens
        when ``size`` is provided both as a GET parameter _as well as_ part of
        the query body. Real-world observations show that the GET parameter
        wins, but to avoid ambiguity, specifying both in this function will
        raise a ``ValueError``.

        Read before using:
        - Scroll queries are not designed for real-time user requests.
        - Using aggregations with scroll queries may yield non-aggregated
          results.
        - The most efficient way to perform a scroll request is to sort by
          ``_doc``.
        - Scroll request results reflect the state of the index at the time the
          initial ``search`` is requested. Changes to the index after that time
          will not be reflected for the duration of the search context.
        - Open scroll search contexts can keep old index segments alive longer,
          which may require more disk space and file descriptor limits.
        - An Elasticsearch cluster has a limited number of allowed concurrent
          search contexts. Versions 2.4 and 5.6 do not specify what the default
          maximum limit is, or how to configure it. Version 7.14 specifies the
          default is 500 concurrent search contexts.
        - See: https://www.elastic.co/guide/en/elasticsearch/reference/5.6/search-request-scroll.html
        """
        query = query.copy()
        query.setdefault("sort", "_doc")  # configure for efficiency if able
        kwargs = {"scroll": scroll}
        # validate/set default size
        size_qy = query.get("size")
        if size_qy is None:
            # Set a large scroll size if one is not already configured.
            # Observations on Elastic v2.4 show default (when not specified)
            # scroll size of 10.
            kwargs["size"] = SCROLL_SIZE if size is None else size
        elif size is not None:
            raise ValueError(f"ambiguous scroll size (specified in both query "
                             f"and arguments): query={size_qy}, arg={size}")
        result = self._search(query, **kwargs)
        scroll_id = result.get("_scroll_id")
        if scroll_id is None:
            return
        try:
            yield result
            while True:
                # Failure to add the `scroll` parameter here will cause the
                # scroll context to terminate immediately after this request,
                # resulting in this method fetching a maximum `size * 2`
                # documents.
                # see: https://stackoverflow.com/a/63911571
                result = self._backend.scroll(scroll_id, scroll)
                scroll_id = result.get("_scroll_id")
                yield result
                if scroll_id is None or not result["hits"]["hits"]:
                    break
        finally:
            if scroll_id:
                self._backend.clear_scroll(scroll_id)

    def index(self, doc, refresh=False):
        """Index (send) a new document in (to) Elasticsearch

        Equivalent to the legacy
        ``ElasticsearchInterface.index_doc(...)`` method.

        :param doc: the (Python model) document to index
        :param refresh: ``bool`` refresh the effected shards to make this
                        operation visible to search
        """
        doc_id, source = self.from_python(doc)
        self._verify_doc_id(doc_id)
        self._verify_doc_source(source)
        self._index(doc_id, source, refresh)

    def _index(self, doc_id, source, refresh):
        """Perform the low-level (3rd party library) index operation."""
        self._backend.index(self.index_name, self.type, doc_id, source,
                            refresh=self._refresh_value(refresh))

    def update(self, doc_id, fields, return_doc=False, refresh=False,
               _upsert=False, retry_on_conflict=None):
        """Update an existing document in Elasticsearch

        Equivalent to the legacy
        ``ElasticsearchInterface.update_doc_fields(...)`` method.

        :param doc_id: ``str`` ID of the document to update
        :param fields: ``dict`` of name/values to update on the existing Elastic
                       doc
        :param return_doc: ``bool`` return the full updated doc. When ``False``
                           (the default), ``None`` is returned.
        :param refresh: ``bool`` refresh the effected shards to make this
                        operation visible to search
        :param _upsert: ``bool``. Only needed for multiplexing, use the
                        `index()` method instead. Create a new document if one
                        doesn't already exist. When ``False`` (the default),
                        performing an update request for a missing document will
                        raise an exception.
        :param retry_on_conflict: ``int`` number of times to retry the update if
                                  there is a conflict. Ignored if ``None`` (the
                                  default). Otherwise, the value it is passed
                                  directly to the low-level `update()` method.
        :returns: ``dict`` or ``None``
        """
        if "_id" in fields:
            if doc_id != fields["_id"]:
                raise ValueError(f"ambiguous doc_id: ({doc_id!r} != {fields['_id']!r})")
            fields = {key: fields[key] for key in fields if key != "_id"}
        self._verify_doc_source(fields)
        kw = {"refresh": self._refresh_value(refresh)}
        if retry_on_conflict is not None:
            kw["retry_on_conflict"] = retry_on_conflict
        return self._update(doc_id, fields, return_doc, _upsert, **kw)

    def _update(self, doc_id, fields, return_doc, _upsert, **kw):
        """Perform the low-level (3rd party library) update operation."""
        payload = {"doc": fields}
        if _upsert:
            payload["doc_as_upsert"] = True
        response = self._backend.update(
            self.index_name, self.type, doc_id, payload, return_doc=return_doc, **kw)
        return response.get("get", {}).get("_source")

    def delete(self, doc_id, refresh=False):
        """Delete an existing document from Elasticsearch

        Equivalent to the legacy ``ElasticsearchInterface.delete_doc(...)``
        method.

        :param doc_id: ``str`` ID of the document to delete
        :param refresh: ``bool`` refresh the effected shards to make this
                        operation visible to search
        """
        self._backend.delete(self.index_name, self.type, doc_id,
                             refresh=self._refresh_value(refresh))

    @staticmethod
    def _refresh_value(refresh):
        """Translate a boolean ``refresh`` argument value into a string value
        expected by Elasticsearch.

        :param refresh: ``bool``
        :returns: ``str`` (one of ``'true'`` or ``'false'``)
        """
        # valid Elasticsearch values are ["true", "false", "wait_for"]
        if refresh not in {True, False}:
            raise ValueError(f"Invalid 'refresh' value, expected bool, got {refresh!r}")
        return "true" if refresh else "false"

    def bulk(self, actions, refresh=False, raise_errors=True):
        """Use the Elasticsearch library's ``bulk()`` helper function to process
        documents en masse.

        Equivalent to the legacy ``ElasticsearchInterface.bulk_ops(...)``
        method.

        :param actions: iterable of ``BulkActionItem`` instances
        :param refresh: ``bool`` refresh the effected shards to make this
                        operation visible to search
        :param raise_errors: whether or not exceptions should be raised if bulk
            actions fail. The default (``True``) matches that of the
            elasticsearch-py library's ``bulk()`` helper function (i.e. raise).
        """
        payload = [self._render_bulk_action(action) for action in actions]
        return self._bulk(payload, refresh, raise_errors)

    def _bulk(self, payload, refresh, raise_errors):
        """Perform the bulk operation with the low-level payload object."""
        return self._backend.bulk(
            payload,
            refresh=self._refresh_value(refresh),
            raise_on_exception=raise_errors,
            raise_on_error=raise_errors,
        )

    def bulk_index(self, docs, **bulk_kw):
        """Convenience method for bulk indexing many documents without the
        BulkActionItem boilerplate.

        :param docs: iterable of (Python model) documents to be indexed
        :param bulk_kw: extra parameters passed verbatim to the
            ``ElasticDocumentAdapter.bulk()`` method.
        """
        action_gen = (BulkActionItem.index(doc) for doc in docs)
        return self.bulk(action_gen, **bulk_kw)

    def bulk_delete(self, doc_ids, **bulk_kw):
        """Convenience method for bulk deleting many documents by ID without the
        BulkActionItem boilerplate.

        :param doc_ids: iterable of document IDs to be deleted
        :param bulk_kw: extra parameters passed verbatim to the
            ``ElasticDocumentAdapter.bulk()`` method.
        """
        action_gen = (BulkActionItem.delete_id(doc_id) for doc_id in doc_ids)
        return self.bulk(action_gen, **bulk_kw)

    def _render_bulk_action(self, action, *, forbid_tombstones=True):
        """Return a "raw" action object in the format required by the
        Elasticsearch ``bulk()`` helper function.

        :param action: a ``BulkActionItem`` instance
        :param forbid_tombstones: Optional (default ``True``) passed verbatim to
            the ``_verify_doc_source()`` method.
        :returns: ``dict``
        """
        for_elastic = self._backend.bulk_action({"_index": self.index_name}, self.type)
        if action.is_delete:
            for_elastic["_op_type"] = "delete"
            if action.doc is None:
                doc_id = action.doc_id
            else:
                doc_id = self.from_python(action.doc)[0]
        elif action.is_index:
            for_elastic["_op_type"] = "index"
            doc_id, source = self.from_python(action.doc)
            self._verify_doc_source(source, forbid_tombstones=forbid_tombstones)
            for_elastic["_source"] = source
        else:
            raise ValueError(f"unsupported action type: {action!r}")
        self._verify_doc_id(doc_id)
        for_elastic["_id"] = doc_id
        return for_elastic

    @staticmethod
    def _verify_doc_id(doc_id):
        """Check whether or not the provided ``doc_id`` is a valid value to
        use as the ``_id`` for an Elasticsearch document.

        :param doc_id: value to check
        :raises: ``ValueError``
        """
        if not (isinstance(doc_id, str) and doc_id):
            raise ValueError(f"invalid Elastic _id value: {doc_id!r}")

    @staticmethod
    def _verify_doc_source(source, *, forbid_tombstones=True):
        """Check whether or the not the provided ``source`` is valid for
        passing to Elasticseach (does not contain any illegal meta properties).

        :param source: ``dict`` of document properties to check
        :param forbid_tombstones: Optional. If ``True`` (the default), raise if
            ``source`` contains any properties reserved for tombstones.
        :raises: ``ValueError``
        """
        if not isinstance(source, dict) or "_id" in source:
            raise ValueError(f"invalid Elastic _source value: {source}")
        if forbid_tombstones and source.get(Tombstone.PROPERTY_NAME, False):
            raise ValueError(f"property {Tombstone.PROPERTY_NAME} is reserved")

    @staticmethod
    def _fix_hit(hit):
        """Modify the ``hit`` dict that is passed to this method.

        :param hit: ``dict`` Elasticsearch result
        :returns: ``None``
        """
        # TODO: standardize all result collections returned by this class.
        if "_source" in hit:
            hit["_source"]["_id"] = hit["_id"]

    def _fix_hits_in_result(self, result):
        """Munge the ``result`` dict, conditionally modifying it.

        :param result: ``dict`` of Elasticsearch result hits (or possibly
                        something else)
        :returns: ``None``
        """
        # TODO: standardize all result collections returned by this class.
        try:
            hits = result["hits"]["hits"]
        except KeyError:
            return
        for hit in hits:
            self._fix_hit(hit)

    def _report_and_fail_on_shard_failures(self, result, tags):
        """
        Raise an ESShardFailure if there are shard failures in a search result
        (JSON) and report to datadog. Raise ESSearchRejected if every shard
        failure is a search-queue rejection.
        The ``commcare.es.partial_results`` metric counts 1 per Elastic request
        with any shard failure.

        :param result: Elasticsearch ``search`` or ``scroll`` result object
        :raises: ``ESShardFailure``, ``ESSearchRejected``, ``ValueError``
        """
        if not isinstance(result, dict):
            raise ValueError(f"invalid Elastic result object: {result}")
        if result.get("_shards", {}).get("failed"):
            metrics_counter("commcare.es.partial_results", tags=tags)
            # Example message:
            #   "_shards: {"successful": 4, "failed": 1, "total": 5}"
            shard_info = json.dumps(result["_shards"])
            failures = result["_shards"]["failures"]
            exception_class = ESSearchRejected if self._all_rejected(failures) else ESShardFailure
            raise exception_class(f"_shards: {shard_info}")

    def _is_search_rejection(self, exc):
        return (
            isinstance(exc, ESTransportError)
            and exc.status_code == 429
            and self._all_rejected(exc.info["error"].get("failed_shards", []))
        )

    @staticmethod
    def _all_rejected(shard_failures):
        return bool(shard_failures) and all(
            failure["reason"]["type"] == "es_rejected_execution_exception"
            for failure in shard_failures
        )

    def delete_tombstones(self):
        """
        Deletes all tombstones documents present in the index

        TODO:  This should be replaced by delete_by_query
        https://www.elastic.co/guide/en/elasticsearch/reference/5.1/docs-delete-by-query.html
        when on ES version >= 5
        """
        tombstone_ids = self._get_tombstone_ids()
        self.bulk_delete(tombstone_ids, refresh=True)

    def _get_tombstone_ids(self):
        query = {
            "query": term(Tombstone.PROPERTY_NAME, True),
            "_source": False
        }
        scroll_iter = self.scroll(query, size=1000)
        return [doc['_id'] for doc in scroll_iter]

    def __repr__(self):
        return f"<{self.__class__.__name__} index={self.index_name!r}, type={self.type!r}>"


class BulkActionItem:
    """A wrapper for documents to be processed via Elasticsearch's Bulk API.
    Collections of these objects can be passed to an ElasticDocumentAdapter's
    ``.bulk()`` method for processing.

    Instances of this class are meant to be acquired via one of the factory
    methods rather than instantiating directly (via ``__init__()``).
    """

    OpType = Enum("OpType", "index delete")

    def __init__(self, op_type, doc=None, doc_id=None):
        if not (isinstance(op_type, self.OpType) and op_type in self.OpType):
            raise ValueError(f"invalid operations type: {op_type!r}")
        if doc is None and doc_id is None:
            raise ValueError("at least one of 'doc' or 'doc_id' are required")
        elif not (doc is None or doc_id is None):
            raise ValueError("'doc' and 'doc_id' are mutually exclusive")
        elif doc is None and op_type is not self.OpType.delete:
            raise ValueError("'doc_id' can only be used for delete operations")
        self.doc = doc
        self.doc_id = doc_id
        self.op_type = op_type

    @classmethod
    def delete(cls, doc):
        """Factory method for a document delete action"""
        return cls(cls.OpType.delete, doc=doc)

    @classmethod
    def delete_id(cls, doc_id):
        """Factory method for a document delete action providing only the ID"""
        return cls(cls.OpType.delete, doc_id=doc_id)

    @classmethod
    def index(cls, doc):
        """Factory method for a document index action"""
        return cls(cls.OpType.index, doc=doc)

    @property
    def is_delete(self):
        """``True`` if this is a delete action, otherwise ``False``."""
        return self.op_type is self.OpType.delete

    @property
    def is_index(self):
        """``True`` if this is an index action, otherwise ``False``."""
        return self.op_type is self.OpType.index

    def __eq__(self, other):
        if not isinstance(other, BulkActionItem):
            return NotImplemented
        return (self.op_type, self.doc, self.doc_id) == (other.op_type, other.doc, other.doc_id)

    def __repr__(self):
        if self.doc_id is not None:
            doc_info = f"_id={self.doc_id!r}"
        else:
            doc_info = f"doc={self.doc!r}"
        return f"<{self.__class__.__name__} op_type={self.op_type.name}, {doc_info}>"


class ElasticMultiplexAdapter(BaseAdapter):

    def __init__(self, primary_adapter, secondary_adapter):
        # No backend of its own: the primary and secondary may live on
        # different clusters, and writes go to each index's cluster.
        self.cluster = primary_adapter.cluster
        self.index_name = primary_adapter.index_name
        self.type = primary_adapter.type

        self.primary = primary_adapter
        self.secondary = secondary_adapter
        # TODO document this better
        self.secondary.from_python = self.from_python

    @property
    def _backend(self):
        return self.primary._backend

    @property
    def manager(self):
        return self.primary.manager

    @property
    def mapping(self):
        return self.primary.mapping

    @property
    def parent_index_cname(self):
        return self.primary.parent_index_cname

    def export_adapter(self):
        adapter = copy.copy(self)
        adapter.primary = adapter.primary.export_adapter()
        return adapter

    def from_python(self, doc):
        if isinstance(doc, Tombstone):
            return doc.id, Tombstone.create_document()
        return self.primary.from_python(doc)

    # meta methods and Elastic index read methods (pass-through on the primary
    # adapter)
    @property
    def analysis(self):
        return self.primary.analysis

    @property
    def settings_key(self):
        return self.primary.settings_key

    @property
    def canonical_name(self):
        return self.primary.canonical_name

    def to_json(self, doc):
        # TODO: this is a classmethod on the the document adapter, but should
        # be converted to an instance method
        return self.primary.to_json(doc)

    def count(self, *args, **kw):
        return self.primary.count(*args, **kw)

    def exists(self, *args, **kw):
        return self.primary.exists(*args, **kw)

    def get(self, *args, **kw):
        return self.primary.get(*args, **kw)

    def get_docs(self, *args, **kw):
        return self.primary.get_docs(*args, **kw)

    def iter_docs(self, *args, **kw):
        return self.primary.iter_docs(*args, **kw)

    def scroll(self, *args, **kw):
        return self.primary.scroll(*args, **kw)

    def search(self, *args, **kw):
        return self.primary.search(*args, **kw)

    def _get_case_search_sub_index_adapter(self, action):
        from corehq.apps.es.case_search import multiplex_to_adapter
        if self.canonical_name == HQ_CASE_SEARCH_INDEX_CANONICAL_NAME:
            return multiplex_to_adapter(self.primary._get_domain_from_doc(action.doc))

    # Elastic index write methods (multiplexed between both adapters)
    def bulk(self, actions, refresh=False, raise_errors=True):
        """Apply bulk actions on the primary and secondary.

        Bulk actions are applied against the primary and secondary in chunks of
        500 actions at a time (replicates the behavior of the the ``bulk()``
        helper function). Chunks are applied against the primary and secondary
        simultaneously by chunking the original ``actions`` in blocks of (up to)
        250 and performing a single block of (up to) 500 actions against both
        indexes in parallel. Tombstone documents are indexed on the secondary
        for any ``delete`` actions which succeed on the primary but fail on the
        secondary.

        When the indexes live on different clusters, each chunk is sent as one
        bulk request per cluster, and the errors of both are merged.
        """
        success_count = 0
        errors = []
        for chunk in chunked(self._iter_pruned_actions(actions), 250):
            payloads = {}  # {cluster: (backend, [action, ...])}

            def add(adapter, bulk_action):
                backend, payload = payloads.setdefault(adapter.cluster, (adapter._backend, []))
                payload.append(bulk_action)

            for action in chunk:
                add(self.primary, self.primary._render_bulk_action(action))
                if action.is_delete:
                    # Always create a tombstone on secondary index when delete is issued on primary
                    if action.doc is None:
                        doc_id = action.doc_id
                    else:
                        doc_id = self.from_python(action.doc)[0]
                    add(self.secondary, self.secondary._render_bulk_action(
                        BulkActionItem.index(Tombstone(doc_id)),
                        forbid_tombstones=False
                    ))
                else:
                    add(self.secondary, self.secondary._render_bulk_action(action))
                    sub_index_adapter = self._get_case_search_sub_index_adapter(action)
                    if sub_index_adapter:
                        add(sub_index_adapter, sub_index_adapter._render_bulk_action(action))

            chunk_errs = []
            for backend, payload in payloads.values():
                _, errs = backend.bulk(payload, chunk_size=len(payload),
                                       refresh=refresh, raise_on_error=False,
                                       raise_on_exception=raise_errors)
                chunk_errs.extend(errs)
            deduped_errs = {}
            for error in chunk_errs:
                doc_id, index_name = self._parse_bulk_error(error)
                if index_name == self.primary.index_name and self._is_delete_not_found(error):
                    # Ignore error raised while deleting an non-existent doc on primary
                    pass
                else:
                    deduped_errs.setdefault(doc_id, error)

            errors.extend(deduped_errs.values())
            if raise_errors and errors:
                # raise the same as elasticsearch-py does
                raise ESBulkIndexError(f"{len(errors)} document(s) failed to index.", errors)
            success_count += (len(chunk) - len(deduped_errs))
        return success_count, errors

    @staticmethod
    def _parse_bulk_error(error):
        """Returns tuple ``(doc_id, index_name)`` for the provided bulk action
        error.
        """
        op_type, = error.keys()
        return error[op_type]["_id"], error[op_type]["_index"]

    @staticmethod
    def _is_delete_not_found(error):
        return error.get("delete", {}).get("status") == 404

    def _iter_pruned_actions(self, actions):
        """Iterates over ``actions``, yielding a subset of actions in the
        same order. Actions are pruned (not yielded) if they are superseded by a
        later action. Pruning logic uses the following algorithm:

        - Any ``index`` action supersedes all prior actions for the same
          document ``_id``.
        - Any ``delete`` action supersedes previous ``delete`` actions for the
          same document ``_id``, but does not supersede ``index`` actions.

        For any unique document ``_id`` present in the original actions, there
        are only three possible action permutations yielded by this method:

        1. ``delete_action`` only: This is the last of one or more
           delete actions for this document. There were no index actions.
        2. ``index_action`` only: This is the last of one or more actions of any
           type for this document, and this action came after all others.
        3. ``index_action`` *and* ``delete_action`` (index action will always be
           yielded first): These are the last of each index and delete actions
           (respectively), and the delete action came *after* the index action.

        :param actions: an iterable of ``BulkActionItem`` instances.
        """
        by_id = {}
        for seq, action in enumerate(actions):
            # Render the action to get the document id and bulk action 'op_type'
            # value. The adpater used to acquire this info is not important
            # (either the primary or secondary will suffice).
            serializable_action = self.primary._render_bulk_action(action)
            doc_id = serializable_action["_id"]
            op_type = serializable_action["_op_type"]
            if action.is_delete:
                by_id.setdefault(doc_id, {})[op_type] = (seq, action)
            else:
                assert action.is_index, action
                by_id[doc_id] = {op_type: (seq, action)}

        def flatten(by_id):
            """Iterate pruned actions, yielding ``(seq, action)`` tuples to
            support sorting the actions in their original order.
            This could also be converted into a nested generator expression
            (instead of a this inline function definition), but the function
            implementation is easier to read.
            """
            for doc_id, actions in by_id.items():
                for op_type, (seq, action) in actions.items():
                    yield seq, action

        for seq, action in sorted(flatten(by_id)):
            yield action

    def bulk_index(self, docs, **bulk_kw):
        return ElasticDocumentAdapter.bulk_index(self, docs, **bulk_kw)

    def bulk_delete(self, doc_ids, **bulk_kw):
        return ElasticDocumentAdapter.bulk_delete(self, doc_ids, **bulk_kw)

    def delete(self, doc_id, refresh=False):
        """Delete from both primary and secondary via the ``bulk()`` method in
        order to perform both actions in a single HTTP request (two, if a
        tombstone is required).
        """
        try:
            self.bulk_delete([doc_id], refresh=refresh)
        except ESBulkIndexError as exc:
            resp = list(exc.errors[0].values())[0]
            raise ESNotFound(resp.pop("status"), str(resp), resp) from exc

    def index(self, doc, refresh=False):
        """Index into both primary and secondary via the ``bulk()`` method in
        order to perform both actions in a single HTTP request.
        """
        try:
            self.bulk_index([doc], refresh=refresh)
        except ESBulkIndexError as exc:
            resp = list(exc.errors[0].values())[0]
            raise ESTransportError(resp.pop("status"), str(resp), resp) from exc

    def update(self, doc_id, fields, return_doc=False, refresh=False,
               _upsert=False, **kw):
        """Update on the primary adapter, fetching the full doc; then upsert the
        secondary adapter.
        """
        full_doc = self.primary.update(doc_id, fields, return_doc=True,
                                       refresh=refresh, _upsert=_upsert, **kw)
        # don't refresh the secondary because we never read from it
        self.secondary.update(doc_id, full_doc, _upsert=True, **kw)
        if return_doc:
            return full_doc
        return None


class Tombstone:
    """
    Used to create Tombstone documents in the secondary index when the document from primary index is deleted.

    This is required to avoid a potential race condition
    that might ocuur when we run reindex process along with the multiplexer
    """
    PROPERTY_NAME = "__is_tombstone__"

    def __init__(self, doc_id):
        self.id = doc_id

    @classmethod
    def create_document(cls):
        return {cls.PROPERTY_NAME: True}


def secondary_cluster_configured():
    return bool(settings.ELASTICSEARCH_SECONDARY_CLUSTER)


def configured_clusters():
    """Return the names of the configured clusters, default first."""
    if secondary_cluster_configured():
        return [DEFAULT_CLUSTER, SECONDARY_CLUSTER]
    return [DEFAULT_CLUSTER]


def secondary_index_cluster():
    """Return the cluster that secondary indexes (``HQ_*_SECONDARY_INDEX_NAME``)
    live on: the secondary cluster when one is configured (an upgrade to a new
    Elasticsearch major version), else the default cluster (a reindex within
    one cluster).
    """
    return SECONDARY_CLUSTER if secondary_cluster_configured() else DEFAULT_CLUSTER


def get_backend(for_export=False, cluster=DEFAULT_CLUSTER):
    """Return the backend for an Elasticsearch cluster.

    :param for_export: (optional ``bool``) specifies whether the returned
                       backend should be optimized for slow export queries.
    :param cluster: (optional) ``DEFAULT_CLUSTER`` or ``SECONDARY_CLUSTER``
    :returns: an ``ElasticBackend`` instance
    """
    return _get_backend(cluster, for_export)


@memoized
def _get_backend(cluster, for_export):
    return _make_backend(cluster, for_export)


def _make_backend(cluster=DEFAULT_CLUSTER, for_export=False):
    version = _cluster_settings(cluster)["MAJOR_VERSION"]
    if version < 6:
        raise RuntimeError(
            f"Elasticsearch {version} is no longer supported. Please upgrade Elasticsearch. Details: "
            "https://commcare-cloud.readthedocs.io/en/latest/changelog/0087-upgrade-to-es-6.html"
        )
    backend_class = {6: Es6Backend, 9: Es9Backend}.get(version)
    if backend_class is None:
        raise ValueError(f"Elasticsearch major version must be 6 or 9, given {version} ({cluster} cluster)")
    return backend_class(_elastic_hosts(cluster), timeout=settings.ES_SEARCH_TIMEOUT, for_export=for_export)


def _cluster_settings(cluster):
    """Return a cluster's settings in the form of
    ``ELASTICSEARCH_SECONDARY_CLUSTER``.
    """
    if cluster == DEFAULT_CLUSTER:
        return {
            "HOSTS": list(getattr(settings, 'ELASTICSEARCH_HOSTS', [])) or [settings.ELASTICSEARCH_HOST],
            "PORT": settings.ELASTICSEARCH_PORT,
            "MAJOR_VERSION": settings.ELASTICSEARCH_MAJOR_VERSION,
        }
    if cluster == SECONDARY_CLUSTER:
        if not secondary_cluster_configured():
            raise ValueError("ELASTICSEARCH_SECONDARY_CLUSTER is not configured")
        return settings.ELASTICSEARCH_SECONDARY_CLUSTER
    raise ValueError(f"unknown Elasticsearch cluster: {cluster!r}")


def _elastic_hosts(cluster=DEFAULT_CLUSTER):
    """Render the host list for passing to an elasticsearch-py client."""
    conf = _cluster_settings(cluster)
    hosts = []
    for hostspec in conf["HOSTS"]:
        host, delim, port = hostspec.partition(":")
        if delim:
            port = int(port)
        else:
            port = conf.get("PORT", 9200)
        hosts.append((host, port))
    return hosts


def remote_reindex_source(cluster):
    """Return the ``source.remote`` of a reindex that pulls from ``cluster``.

    ``ES_REINDEX_REMOTE_HOST`` overrides the address, for when the
    destination cluster reaches the source cluster at another address than
    HQ does.
    """
    host = settings.ES_REINDEX_REMOTE_HOST
    if not host:
        source_host, source_port = _elastic_hosts(cluster)[0]
        host = f"http://{source_host}:{source_port}"
    return {"host": host, "socket_timeout": "5m", "connect_timeout": "60s"}


def get_manager(cluster=DEFAULT_CLUSTER):
    """Return the management adapter for an Elasticsearch cluster."""
    if cluster == DEFAULT_CLUSTER:
        return manager
    return _secondary_manager()


@memoized
def _secondary_manager():
    return ElasticManageAdapter(SECONDARY_CLUSTER)


def create_document_adapter(cls, index_name, type_, *, secondary=None):
    """Creates and returns a document adapter instance for the parameters
    provided.

    One thing to note here is that the behaviour of the function can be altered with django settings.

    The function would return multiplexed adapter only if
    - ES_<app name>_INDEX_MULTIPLEXED is True
    - Secondary index is provided.

    The indexes would be swapped only if
    - ES_<app_name>_INDEX_SWAPPED is set to True
    - secondary index is provided

    If both ES_<app name>_INDEX_MULTIPLEXED and ES_<app_name>_INDEX_SWAPPED are set to True
    then primary index will act as secondary index and vice versa.

    :param cls: an ``ElasticDocumentAdapter`` subclass
    :param index_name: the name of the index that the adapter interacts with
    :param type_: the index ``_type`` for the adapter's mapping.
    :param secondary: the name of the secondary index in a multiplexing
        configuration.
        If an index name is provided and ES_<app name>_INDEX_MULTIPLEXED is set to True,
        then returned adapter will be an instance of ``ElasticMultiplexAdapter``.
        If ``None`` (the default), the returned adapter will be an instance of ``cls``.
        ES_<app name>_INDEX_MULTIPLEXED will be ignored if secondary is None.
    :returns: a document adapter instance.
    """

    def index_multiplexed(cls):
        key = f"ES_{cls.canonical_name.upper()}_INDEX_MULTIPLEXED"
        return getattr(const, key)

    def index_swapped(cls):
        key = f"ES_{cls.canonical_name.upper()}_INDEX_SWAPPED"
        return getattr(const, key)

    doc_adapter = cls(index_runtime_name(index_name), type_)

    if secondary is None:
        return doc_adapter

    secondary_adapter = cls(index_runtime_name(secondary), type_, cluster=secondary_index_cluster())

    if index_multiplexed(cls) and index_swapped(cls):
        doc_adapter = ElasticMultiplexAdapter(secondary_adapter, doc_adapter)
    elif index_multiplexed(cls):
        doc_adapter = ElasticMultiplexAdapter(doc_adapter, secondary_adapter)
    elif index_swapped(cls):
        doc_adapter = secondary_adapter

    return doc_adapter


manager = ElasticManageAdapter()
