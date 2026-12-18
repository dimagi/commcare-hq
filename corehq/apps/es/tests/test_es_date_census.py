import doctest

import pytest

from scripts import es_date_census as census


def test_date_fields_include_multi_field_and_nested_dates():
    properties = {
        "received_on": {"type": "date", "format": "yyyy-MM-dd"},
        "name": {"type": "keyword"},
        "value": {"type": "text", "fields": {"date": {"type": "date"}}},
        "case_properties": {"type": "nested", "properties": {"modified": {"type": "date"}}},
    }
    assert sorted(census.date_fields(properties)) == [
        ("case_properties.modified", "case_properties.modified", "<default>"),
        ("received_on", "received_on", "yyyy-MM-dd"),
        ("value.date", "value", "<default>"),
    ]


def test_values_at_flattens_lists():
    doc = {"a": [{"b": "1"}, {"b": ["2", None]}, {"c": "3"}]}
    assert census.values_at(doc, "a.b") == ["1", "2"]


@pytest.mark.parametrize("value, expected", [
    ("2024-03-05T14:07:09.123+05:30", ("9999-99-99T99:99:99.999+99:99", True)),
    ("03/05/24 14:07:09", ("99/99/99 99:99:99", True)),
    ("Jane Doe", ("<not date-like>", False)),
    ("+91 98765 43210", ("<not date-like>", False)),
    ("", ("<empty>", False)),
    (12, ("<number>", False)),
    (True, ("<bool>", False)),
])
def test_shape_of(value, expected):
    assert census.shape_of(value) == expected


def test_run_in_threads_raises_a_failed_thread_error():
    def target(i):
        if i == 1:
            raise SystemExit("scroll failed")

    with pytest.raises(SystemExit, match="scroll failed"):
        census.run_in_threads(target, 3)


def test_doctests():
    results = doctest.testmod(census)
    assert results.failed == 0
