import pytest

from corehq.apps.es import es9_dialect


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
