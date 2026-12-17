"""Rewrite ES6-era query DSL into a form Elasticsearch 9 accepts.

HQ's query builders produce ES6 DSL. Some constructs were removed between 6
and 9 and have no spelling that both versions accept; the ES9 backend passes
every request body through ``rewrite_query()`` before sending it.

PROTOTYPE: this module also rewrites constructs that *do* have a form both
versions accept (``_term`` order, ``_source.include``, ``nested_path`` sort).
The plan fixes those at the source (PR 5) so this module only keeps the
version-specific rewrites.
"""
import copy

CALENDAR_INTERVALS = {
    "minute", "1m", "hour", "1h", "day", "1d", "week", "1w",
    "month", "1M", "quarter", "1q", "year", "1y",
}


def rewrite_query(body):
    if not body:
        return body if body is not None else {}
    body = copy.deepcopy(body)
    _walk(body)
    _rewrite_source(body)
    _rewrite_sort(body.get("sort"))
    return body


def _walk(node):
    if isinstance(node, dict):
        for key, value in list(node.items()):
            if key == "date_histogram" and isinstance(value, dict):
                _rewrite_date_histogram(value)
            elif key == "terms" and isinstance(value, dict) and "order" in value:
                value["order"] = _rewrite_terms_order(value["order"])
            elif key == "geo_polygon" and isinstance(value, dict):
                node.pop("geo_polygon")
                node["geo_shape"] = _geo_polygon_to_shape(value)
                value = node["geo_shape"]
            elif key == "top_hits" and isinstance(value, dict):
                _rewrite_source(value)
            elif key == "script" and isinstance(value, (dict, str)):
                node[key] = _rewrite_script(value)
            _walk(value)
    elif isinstance(node, list):
        for item in node:
            _walk(item)


def _rewrite_date_histogram(agg):
    interval = agg.pop("interval", None)
    if interval is None:
        return
    if interval in CALENDAR_INTERVALS:
        agg["calendar_interval"] = interval
    else:
        agg["fixed_interval"] = interval


def _rewrite_terms_order(order):
    def fix(item):
        if isinstance(item, dict) and "_term" in item:
            return {"_key": item["_term"]}
        return item
    if isinstance(order, list):
        return [fix(item) for item in order]
    return fix(order)


def _geo_polygon_to_shape(value):
    params = {k: value[k] for k in ("ignore_unmapped",) if k in value}
    (field, spec), = ((k, v) for k, v in value.items() if k not in ("ignore_unmapped", "validation_method"))
    points = [_point_as_lon_lat(p) for p in spec["points"]]
    if points and points[0] != points[-1]:
        points.append(points[0])
    params[field] = {"shape": {"type": "polygon", "coordinates": [points]}, "relation": "within"}
    return params


def _point_as_lon_lat(point):
    if isinstance(point, dict):
        return [point["lon"], point["lat"]]
    if isinstance(point, str):
        lat, lon = (float(x) for x in point.split(","))
        return [lon, lat]
    return list(point)  # geojson order is already [lon, lat]


def _rewrite_script(script):
    def fix(src):
        return src.replace(".value.getMillis()", ".value.toInstant().toEpochMilli()")
    if isinstance(script, str):
        return fix(script)
    for key in ("source", "inline"):
        if key in script:
            script["source"] = fix(script.pop(key))
    return script


def _rewrite_source(body):
    source = body.get("_source")
    if isinstance(source, dict):
        for old, new in (("include", "includes"), ("exclude", "excludes")):
            if old in source:
                source[new] = source.pop(old)


def _rewrite_sort(sort):
    if not isinstance(sort, list):
        return
    for item in sort:
        if not isinstance(item, dict):
            continue
        for spec in item.values():
            if isinstance(spec, dict) and "nested_path" in spec:
                nested = {"path": spec.pop("nested_path")}
                if "nested_filter" in spec:
                    nested["filter"] = spec.pop("nested_filter")
                spec["nested"] = nested
