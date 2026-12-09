import uuid
from unittest.mock import patch

from dimagi.utils.couch.cache.cache_core import key_doc_id, rcache

from corehq.pillows.cacheinvalidate import CacheInvalidateProcessor

LOGGER = 'corehq.pillows.cacheinvalidate.pillow_logging'


def _process(doc_type, warn_on_invalidation=True, cached=False):
    doc = {'_id': uuid.uuid4().hex, 'doc_type': doc_type}
    if cached:
        rcache().set(key_doc_id(doc['_id']), '{}')
    processor = CacheInvalidateProcessor(warn_on_invalidation=warn_on_invalidation)
    processor.process_doc(doc, is_deleted=False)


@patch(LOGGER)
def test_generation_change_warns(logger):
    _process('ReportConfig')
    logger.warning.assert_called_once()
    assert 'Unexpected invalidation' in logger.warning.call_args.args[0]


@patch(LOGGER)
def test_cached_doc_warns(logger):
    _process('CommCareUser', cached=True)
    logger.warning.assert_called_once()
    assert 'Unexpected invalidation' in logger.warning.call_args.args[0]


@patch(LOGGER)
def test_user_doc_does_not_warn(logger):
    _process('CommCareUser')
    logger.warning.assert_not_called()


@patch(LOGGER)
def test_does_not_warn_when_disabled(logger):
    _process('ReportConfig', warn_on_invalidation=False)
    logger.warning.assert_not_called()
