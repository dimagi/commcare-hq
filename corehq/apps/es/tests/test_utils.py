from datetime import date, datetime
from unittest.mock import patch

import pytest
from django.core.management.base import CommandError
from django.test.testcases import SimpleTestCase
from pytz import UTC, timezone

from .utils import es_test
from ..utils import (
    ElasticJSONSerializer,
    SerializationError,
    check_task_progress,
    es_format_datetime,
    sorted_mapping,
)

ET = timezone('US/Eastern')


@es_test
@pytest.mark.parametrize("date_or_datetime, expected", [
    ("04/28/21", "04/28/21"),
    (date(2021, 4, 28), "2021-04-28"),
    (datetime(2021, 4, 28), "2021-04-28T00:00:00"),
    (datetime(2021, 4, 28, 11, 47, 22), "2021-04-28T11:47:22"),
    (datetime(2021, 4, 28, 11, 47, 22, 3), "2021-04-28T11:47:22.000003"),
    (datetime(2021, 4, 28, 11, 47, 22, 300000), "2021-04-28T11:47:22.300000"),
    (datetime(2021, 4, 28, 11, tzinfo=UTC), "2021-04-28T11:00:00+00:00"),
    (ET.localize(datetime(2021, 4, 28, 11)), "2021-04-28T11:00:00-04:00"),
    # 2021-04-28T11:00:00.000001-04:00 isn't supported in ES, so convert to server time
    (ET.localize(datetime(2021, 4, 28, 11, microsecond=1)), "2021-04-28T15:00:00.000001"),
])
def test_es_format_datetime(date_or_datetime, expected):
    actual = es_format_datetime(date_or_datetime)
    assert actual == expected, f"Expected {expected}, got {actual}"


@es_test
class TestElasticJSONSerializer(SimpleTestCase):

    def test_raises_elastic_exception(self):
        serializer = ElasticJSONSerializer()
        with self.assertRaises(SerializationError):
            serializer.loads("object")
        with self.assertRaises(SerializationError):
            serializer.dumps({"object": object()})


@es_test
class TestMappingsUtilsNoIndex(SimpleTestCase):

    def test_sorted_mapping(self):
        expected_order = ["alpha", "items", "zulu", "properties"]
        unsorted = {key: None for key in expected_order[::-1]}
        mapping = unsorted.copy()
        mapping["items"] = [unsorted.copy()]
        mapping["properties"] = unsorted.copy()
        mapping = sorted_mapping(mapping)
        self.assertEqual(expected_order, list(mapping))
        self.assertEqual(expected_order, list(mapping["items"][0]))
        self.assertEqual(expected_order, list(mapping["properties"]))


def _reindex_task(**extra):
    status = {"total": 2, "created": 2, "updated": 0, "deleted": 0, "version_conflicts": 0}
    return {"status": status, "running_time_in_nanos": 1000, "completed": True, **extra}


@patch("corehq.apps.es.client.manager.get_node_info", lambda *a, **k: "node-1")
class TestCheckTaskProgress(SimpleTestCase):

    def test_failed_task_raises(self):
        task = _reindex_task(error={"type": "illegal_argument_exception", "reason": "not whitelisted"})
        with patch("corehq.apps.es.client.manager.get_task", return_value=task):
            with self.assertRaisesRegex(CommandError, "not whitelisted"):
                check_task_progress("node:1")

    def test_failed_task_raises_when_checked_once(self):
        task = _reindex_task(error={"reason": "boom"})
        with patch("corehq.apps.es.client.manager.get_task", return_value=task):
            with self.assertRaisesRegex(CommandError, "boom"):
                check_task_progress("node:1", just_once=True)

    def test_completed_task_prints_failures(self):
        response = {"created": 1, "updated": 0, "version_conflicts": 0,
                    "failures": [{"id": "doc1", "cause": {"type": "mapper_parsing_exception"}}]}
        task = _reindex_task(response=response)
        with (
            patch("corehq.apps.es.client.manager.get_task", return_value=task),
            patch("builtins.print") as print_,
        ):
            check_task_progress("node:1")
        output = "\n".join(str(c.args[0]) for c in print_.call_args_list)
        assert "WARNING: the task reported failures" in output
        assert "created=1" in output
        assert "mapper_parsing_exception" in output

    def test_completed_task_without_failures(self):
        response = {"created": 2, "updated": 0, "version_conflicts": 0, "failures": []}
        with (
            patch("corehq.apps.es.client.manager.get_task", return_value=_reindex_task(response=response)),
            patch("builtins.print") as print_,
        ):
            check_task_progress("node:1")
        output = "\n".join(str(c.args[0]) for c in print_.call_args_list)
        assert "WARNING" not in output
        assert "created=2" in output
