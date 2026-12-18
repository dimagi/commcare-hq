"""Exceptions raised by HQ's Elasticsearch code.

Backends (``backends.py``) translate the client library's exceptions into the
``ESTransportError`` family, so no code outside the backends depends on which
client library (or Elasticsearch version) is in use.
"""


class ESError(Exception):
    pass


class ESTransportError(ESError):
    """An Elasticsearch request failed.

    :param status_code: HTTP status (``int``), or ``"N/A"`` when the request
        got no response (connection errors).
    :param error: Elasticsearch's error type, e.g. ``"index_not_found_exception"``
    :param info: the response body (``dict``) or other error details
    """

    def __init__(self, status_code, error, info=None):
        self.status_code = status_code
        self.error = error
        self.info = info
        super().__init__(status_code, error, info)

    def __str__(self):
        return f"{type(self).__name__}({self.status_code}, {self.error!r})"


class ESConnectionError(ESTransportError):
    """Elasticsearch could not be reached."""


class ESConnectionTimeout(ESConnectionError):
    pass


class ESRequestError(ESTransportError):
    """HTTP 400"""


class ESAuthorizationError(ESTransportError):
    """HTTP 403"""


class ESNotFound(ESTransportError):
    """HTTP 404"""


class ESConflict(ESTransportError):
    """HTTP 409"""


class ESBulkIndexError(ESError):
    """Some actions of a bulk request failed.

    :param errors: ``list`` of the failed bulk action results
    """

    def __init__(self, message, errors):
        self.errors = errors
        super().__init__(message, errors)


class ESShardFailure(ESError):
    pass


class ESSearchRejected(ESShardFailure):
    pass


class TaskError(ESError):

    def __init__(self, tasks_result):
        self.tasks_result = tasks_result
        super().__init__(tasks_result)


class TaskMissing(TaskError):
    pass


class IndexNotMultiplexedException(Exception):
    pass


class IndexMultiplexedException(Exception):
    pass


class IndexAlreadySwappedException(Exception):
    pass


class IndexNotSubindexException(Exception):
    pass
