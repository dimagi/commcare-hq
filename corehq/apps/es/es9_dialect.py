"""Rewrite Elasticsearch 6 request bodies into what Elasticsearch 9 accepts.

HQ builds queries and mappings in the form Elasticsearch 6 accepts. Where
both versions accept one spelling, HQ uses it at the source. This module
rewrites the rest: constructs that ES 7+ removed with no replacement that ES 6
accepts. ``Es9Backend`` passes request bodies through it just before sending
them.

Queries (``rewrite_query``):

- ``date_histogram.interval`` becomes ``calendar_interval`` or
  ``fixed_interval``.
- ``geo_polygon`` queries become ``geo_shape`` polygon queries.

Index metadata (``rewrite_index_metadata``): the mapping type is removed
(``{type: mapping}`` becomes ``mapping``), ``_all`` is dropped,
``date_formats`` becomes ``dynamic_date_formats``, and HQ's Joda date formats
become java.time formats (``rewrite_mapping``).
"""
import copy

from corehq.pillows.core import DATE_FORMATS_STRING, ES9_DATE_FORMATS_STRING

# Keys that may appear at the top level of a typeless mapping. A ``mappings``
# dict whose single key is none of these is an ES6 ``{type: mapping}`` dict.
MAPPING_KEYS = {
    "_all", "_meta", "_source", "date_detection", "date_formats", "dynamic",
    "dynamic_date_formats", "properties",
}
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


def rewrite_index_metadata(metadata):
    """Return a copy of ``indices.create`` metadata that ES9 accepts."""
    metadata = dict(metadata or {})
    if "mappings" in metadata:
        metadata["mappings"] = rewrite_mapping(unwrap_mapping_type(metadata["mappings"]))
    return metadata


def unwrap_mapping_type(mappings):
    """Return the mapping inside an ES6 ``{type: mapping}`` dict, or
    ``mappings`` unchanged if it is already typeless.
    """
    if len(mappings) == 1:
        (key, value), = mappings.items()
        if key not in MAPPING_KEYS and isinstance(value, dict):
            return value
    return mappings


def rewrite_mapping(mapping):
    """Return a copy of a typeless ES6 mapping that ES9 accepts."""
    mapping = _rewrite_date_formats(mapping)
    mapping.pop("_all", None)
    if "date_formats" in mapping:
        mapping["dynamic_date_formats"] = mapping.pop("date_formats")
    return mapping


def _rewrite_date_formats(node):
    if isinstance(node, dict):
        fixed = {}
        for key, value in node.items():
            if key == "format" and DATE_FORMATS_STRING in value:
                value = value.replace(DATE_FORMATS_STRING, _es9_date_formats(node))
            fixed[key] = _rewrite_date_formats(value)
        return fixed
    if isinstance(node, list):
        return [_rewrite_date_formats(item) for item in node]
    return node


def _es9_date_formats(field):
    """Return the ES9 replacement for HQ's ES6 date formats on ``field``.

    ES6 reads a number as epoch milliseconds whatever a date field's format,
    and ES returns date sort values that way, so ``search_after`` sends them
    back as numbers. ES9 only accepts them with ``epoch_millis`` in the format.
    Fields that ignore malformed values (case property values) leave it out:
    there an all-digit text value (e.g. a phone number) is not a date.
    """
    if field.get("ignore_malformed") or "epoch_millis" in field["format"]:
        return ES9_DATE_FORMATS_STRING
    return ES9_DATE_FORMATS_STRING + "||epoch_millis"
