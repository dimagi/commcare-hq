from django.conf import settings

if settings.ELASTICSEARCH_MAJOR_VERSION == 1:
    raise RuntimeError(
        'Elasticsearch version 1 is no longer supported. Please upgrade Elasticsearch. Details: \n'
        'https://github.com/dimagi/commcare-cloud/blob/master/changelog/0032-upgrade-to-elasticsearch-2.4.6.yml'
    )
elif settings.ELASTICSEARCH_MAJOR_VERSION == 2:
    raise RuntimeError(
        'Elasticsearch version 2 is no longer supported. Please upgrade Elasticsearch. Details: \n'
        'Reindex steps - \n'
        '\t https://commcare-cloud.readthedocs.io/en/latest/changelog/0075-reindex-all-indexes-for-es-upgrade.html'
        'Upgrade steps - \n'
        '\t https://commcare-cloud.readthedocs.io/en/latest/changelog/0076-upgrade-to-es-5.html'
    )
elif settings.ELASTICSEARCH_MAJOR_VERSION == 5:
    raise RuntimeError(
        'Elasticsearch version 5 is no longer supported. Please upgrade Elasticsearch.\n'
        'Details - https://commcare-cloud.readthedocs.io/en/latest/changelog/0087-upgrade-to-es-6.html'
    )
elif settings.ELASTICSEARCH_MAJOR_VERSION not in (6, 9):
    raise ValueError("ELASTICSEARCH_MAJOR_VERSION must be 6 or 9, given {}".format(
        settings.ELASTICSEARCH_MAJOR_VERSION))

# Both client libraries are loaded: during the ES6 -> ES9 upgrade one process
# talks to an ES6 cluster and an ES9 cluster at the same time.
import elasticsearch6
import elasticsearch9
from elasticsearch6.client import IndicesClient, SnapshotClient
from elasticsearch6.helpers import BulkIndexError as _BulkIndexError6
from elasticsearch9.helpers import BulkIndexError as _BulkIndexError9

# PROTOTYPE: exception names are tuples covering both libraries, so existing
# ``except NotFoundError:`` / ``isinstance(e, TransportError)`` code keeps
# working. The plan replaces this with HQ-owned exception classes (PRs 2-3).
# In elasticsearch9, HTTP errors are ``ApiError`` subclasses and
# ``TransportError`` only covers connection-level failures, so ES6's
# ``TransportError`` (base of every HTTP error) maps to both.
AuthorizationException = (elasticsearch6.exceptions.AuthorizationException,
                          elasticsearch9.AuthorizationException)
BulkIndexError = (_BulkIndexError6, _BulkIndexError9)
ConflictError = (elasticsearch6.ConflictError, elasticsearch9.ConflictError)
ConnectionError = (elasticsearch6.ConnectionError, elasticsearch9.ConnectionError)
ConnectionTimeout = (elasticsearch6.ConnectionTimeout, elasticsearch9.ConnectionTimeout)
ElasticsearchException = (elasticsearch6.ElasticsearchException, elasticsearch9.ApiError,
                          elasticsearch9.TransportError, elasticsearch9.SerializationError)
NotFoundError = (elasticsearch6.NotFoundError, elasticsearch9.NotFoundError)
RequestError = (elasticsearch6.RequestError, elasticsearch9.BadRequestError)
SerializationError = (elasticsearch6.SerializationError, elasticsearch9.SerializationError)
TransportError = (elasticsearch6.TransportError, elasticsearch9.ApiError, elasticsearch9.TransportError)


__all__ = [
    'AuthorizationException',
    'BulkIndexError',
    'ConflictError',
    'ConnectionError',
    'ConnectionTimeout',
    'ElasticsearchException',
    'IndicesClient',
    'NotFoundError',
    'RequestError',
    'SerializationError',
    'SnapshotClient',
    'TransportError',
    'elasticsearch6',
    'elasticsearch9',
]
