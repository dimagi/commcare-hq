import pytest

from corehq.pillows.core import DATE_FORMATS_STRING

from .utils import TestDoc, TestDocumentAdapter, es_test, temporary_index


@es_test
@pytest.mark.parametrize("value", [
    "2024-03-05",
    "2024-03-05T14:07:09",
    "2024-03-05T14:07:09Z",
    "2024-03-05T14:07:09+0530",
    "2024-03-05T14:07:09+05:30",
    "2024-03-05T14:07:09+05:30Z",
    "2024-03-05T14:07:09.123+05:30",
    "2024-03-05T14:07:09.123456",
    "2024-03-05T14:07:09.123456Z",
    "2024-03-05 14:07:09",
    "2024-03-05 14:07:09.123456",
])
def test_hq_date_values_are_indexed(value):
    adapter = TestDocumentAdapter("date_formats", "test_doc")
    mapping = {"properties": {"value": {"type": "date", "format": DATE_FORMATS_STRING}}}
    with temporary_index(adapter.index_name, adapter.type, mapping):
        adapter.index(TestDoc("1", value), refresh=True)
        on_the_day = {"range": {"value": {"gte": "2024-03-05", "lt": "2024-03-06"}}}
        assert adapter.count({"query": on_the_day}) == 1
