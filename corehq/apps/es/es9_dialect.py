"""Rewrite Elasticsearch 6 request bodies into what Elasticsearch 9 accepts.

HQ builds queries in the form Elasticsearch 6 accepts. Where both versions
accept one spelling, HQ uses it at the source. This module rewrites the rest:
constructs that ES 7+ removed with no replacement that ES 6 accepts.
``Es9Backend`` passes request bodies through it just before sending them.

Queries (``rewrite_query``):

- ``date_histogram.interval`` becomes ``calendar_interval`` or
  ``fixed_interval``.
- ``geo_polygon`` queries become ``geo_shape`` polygon queries.
"""
import copy

CALENDAR_INTERVALS = {
    "minute", "1m", "hour", "1h", "day", "1d", "week", "1w",
    "month", "1M", "quarter", "1q", "year", "1y",
}


def rewrite_query(body):
    """Return a copy of a search, count or validate request body for ES9."""
    if body is None:
        return {}
    body = copy.deepcopy(body)
    _rewrite_query_node(body)
    return body


def _rewrite_query_node(node):
    if isinstance(node, dict):
        for key, value in list(node.items()):
            if key == "date_histogram" and isinstance(value, dict):
                _rewrite_date_histogram(value)
            elif key == "geo_polygon" and _is_geo_polygon_query(value):
                del node["geo_polygon"]
                value = node["geo_shape"] = _geo_polygon_to_shape(value)
            _rewrite_query_node(value)
    elif isinstance(node, (list, tuple)):  # filters.AND() and OR() build tuples
        for item in node:
            _rewrite_query_node(item)


def _rewrite_date_histogram(agg):
    interval = agg.pop("interval", None)
    if interval is None:
        return
    if interval in CALENDAR_INTERVALS:
        agg["calendar_interval"] = interval
    else:
        agg["fixed_interval"] = interval


def _is_geo_polygon_query(value):
    """Whether ``value`` is a geo_polygon query's body, and not e.g. a term
    query's field that happens to be named "geo_polygon".
    """
    if not (isinstance(value, dict) and len(value) == 1):
        return False
    spec, = value.values()
    return isinstance(spec, dict) and "points" in spec


def _geo_polygon_to_shape(value):
    (field, spec), = value.items()
    points = [list(point) for point in spec["points"]]  # [lon, lat], as GeoJSON
    if points[0] != points[-1]:
        points.append(points[0])  # GeoJSON polygons are closed rings
    return {field: {
        "shape": {"type": "polygon", "coordinates": [points]},
        "relation": "within",
    }}
