import functools
from corehq.apps.es.exceptions import ESConnectionError
from requests import exceptions as requests_exceptions


def require_elasticsearch(fn):
    @functools.wraps(fn)
    def decorated(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (requests_exceptions.ConnectionError, ESConnectionError):
            pass
    return decorated
