import pytest

from corehq.apps.es import es9_dialect
from corehq.pillows.core import DATE_FORMATS_STRING, ES9_DATE_FORMATS_STRING


@pytest.mark.parametrize("interval, key", [
    ("month", "calendar_interval"),
    ("1d", "calendar_interval"),
    ("7d", "fixed_interval"),
    ("90m", "fixed_interval"),
])
def test_date_histogram_interval(interval, key):
    query = {"aggs": {"by_date": {"date_histogram": {"field": "date", "interval": interval}}}}
    rewritten = es9_dialect.rewrite_query(query)
    assert rewritten["aggs"]["by_date"]["date_histogram"] == {"field": "date", key: interval}
    assert query["aggs"]["by_date"]["date_histogram"] == {"field": "date", "interval": interval}


@pytest.mark.parametrize("points, ring", [
    ([[2, 1], [4, 3], [6, 5]], [[2, 1], [4, 3], [6, 5], [2, 1]]),
    ([[2, 1], [4, 3], [6, 5], [2, 1]], [[2, 1], [4, 3], [6, 5], [2, 1]]),
], ids=["open", "closed"])
def test_geo_polygon_becomes_geo_shape(points, ring):
    query = {"query": {"bool": {"filter": [{"geo_polygon": {"location": {"points": points}}}]}}}
    rewritten = es9_dialect.rewrite_query(query)
    assert rewritten["query"]["bool"]["filter"] == [{"geo_shape": {"location": {
        "shape": {"type": "polygon", "coordinates": [ring]},
        "relation": "within",
    }}}]


@pytest.mark.parametrize("query", [
    {"term": {"geo_polygon": "x"}},
    {"bool": {"filter": [{"term": {"form.geo_polygon": "x"}}]}},
    {"terms": {"geo_polygon": ["x", "y"]}},
])
def test_fields_named_geo_polygon_are_left_alone(query):
    assert es9_dialect.rewrite_query({"query": query}) == {"query": query}


def test_geo_polygons_inside_tuples_are_rewritten():
    polygon = {"geo_polygon": {"location": {"points": [[2, 1], [4, 3], [6, 5]]}}}
    shape = {"geo_shape": {"location": {
        "shape": {"type": "polygon", "coordinates": [[[2, 1], [4, 3], [6, 5], [2, 1]]]},
        "relation": "within",
    }}}
    query = {"query": {"bool": {"filter": (polygon, {"bool": {"must_not": polygon}})}}}
    rewritten = es9_dialect.rewrite_query(query)
    assert rewritten["query"]["bool"]["filter"] == (shape, {"bool": {"must_not": shape}})


@pytest.mark.parametrize("body", [None, {}])
def test_empty_query_is_a_new_dict(body):
    rewritten = es9_dialect.rewrite_query(body)
    assert rewritten == {}
    assert rewritten is not body


def test_index_metadata_is_typeless():
    metadata = {
        "mappings": {"xform": {
            "_all": {"enabled": False},
            "date_formats": ["yyyy-MM-dd"],
            "properties": {"xmlns": {"type": "keyword"}},
        }},
        "settings": {"number_of_shards": 5},
    }
    assert es9_dialect.rewrite_index_metadata(metadata) == {
        "mappings": {
            "dynamic_date_formats": ["yyyy-MM-dd"],
            "properties": {"xmlns": {"type": "keyword"}},
        },
        "settings": {"number_of_shards": 5},
    }



def test_index_metadata_may_be_none():
    assert es9_dialect.rewrite_index_metadata(None) == {}


@pytest.mark.parametrize("mappings", [
    {"properties": {"a": {"type": "keyword"}}},
    {"_meta": {"created": "x"}},
    {"dynamic": False},
])
def test_typeless_mappings_are_not_unwrapped(mappings):
    assert es9_dialect.unwrap_mapping_type(mappings) is mappings


@pytest.mark.parametrize("field, expected", [
    pytest.param(
        {"type": "date", "format": DATE_FORMATS_STRING},
        ES9_DATE_FORMATS_STRING + "||epoch_millis",
        id="numbers-are-epoch-millis",
    ),
    pytest.param(
        {"type": "date", "format": "epoch_millis||" + DATE_FORMATS_STRING},
        "epoch_millis||" + ES9_DATE_FORMATS_STRING,
        id="epoch-millis-kept-first",
    ),
    pytest.param(
        {"type": "date", "format": DATE_FORMATS_STRING, "ignore_malformed": True},
        ES9_DATE_FORMATS_STRING,
        id="ignore-malformed-numbers-are-not-dates",
    ),
])
def test_date_formats(field, expected):
    mapping = {"properties": {"date": field}}
    assert es9_dialect.rewrite_mapping(mapping)["properties"]["date"]["format"] == expected
