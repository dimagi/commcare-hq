#!/usr/bin/env python3
"""Count the shapes of every date value stored in an Elasticsearch cluster.

Reads the live mapping of each index, finds every ``date`` field (including
date sub-fields of multi-fields, e.g. case search ``value.date``, and fields
inside nested objects), scrolls the documents fetching only those fields from
``_source``, and counts each value by its *shape*: digits replaced by ``9``.

    2024-03-05T14:07:09.123+05:30  ->  9999-99-99T99:99:99.999+99:99

Only shapes made of digits and date punctuation are reported, so free text
(e.g. other case property values sharing a multi-field) is counted as
``<not date-like>`` and never printed. Raw example values are kept only for
date-like values, up to ``--examples`` per shape, and can be disabled with
``--examples 0``.

Read-only: it uses ``GET _mapping`` and scroll searches only.

Scan::

    python3 es_date_census.py scan --es http://es-host:9200 --out census.json \\
        [--index xforms_2023-01-27 ...] [--query '<json>'] [--max-docs 1000000] \\
        [--slices 4] [--sleep 0.1]

Check every observed shape against a newer cluster (e.g. a local ES 7.17)
with the current formats and a candidate replacement::

    python3 es_date_census.py verify --census census.json --es http://localhost:9207 \\
        --old-format "<current format string>" --new-format "<candidate>"
"""
import argparse
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter, defaultdict

# Starts like one of HQ's date patterns (yyyy-M-d or mm/dd/yy) and holds only
# digits and date punctuation, so names, phone numbers etc. are never kept.
DATE_LIKE = re.compile(r"^(9999-99?-99?|99/99/99)[9\-/:.+ TZ]*$")


# ---------------------------------------------------------------- HTTP

def es(base, method, path, body=None, timeout=300):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def ok(result, what):
    status, body = result
    if status >= 300:
        sys.exit(f"{what} failed ({status}): {json.dumps(body)[:500]}")
    return body


# ---------------------------------------------------------------- mapping

def date_fields(properties, prefix=""):
    """Yield ``(field_name, source_path, format)`` for every date field.

    ``source_path`` is where the value lives in ``_source``: for a date
    sub-field of a multi-field (``value.date``) that is the parent (``value``).
    """
    for name, spec in properties.items():
        path = f"{prefix}{name}"
        if spec.get("type") == "date":
            yield path, path, spec.get("format", "<default>")
        for sub_name, sub_spec in spec.get("fields", {}).items():
            if sub_spec.get("type") == "date":
                yield f"{path}.{sub_name}", path, sub_spec.get("format", "<default>")
        if "properties" in spec:
            yield from date_fields(spec["properties"], prefix=f"{path}.")


def index_date_fields(base, index):
    body = ok(es(base, "GET", f"/{index}/_mapping"), f"mapping of {index}")
    fields = {}
    for mappings in (m["mappings"] for m in body.values()):
        # ES 6: {"<type>": {"properties": ...}}; ES 7+: {"properties": ...}
        typed = [m for m in mappings.values() if isinstance(m, dict) and "properties" in m]
        for props in ([mappings["properties"]] if "properties" in mappings else
                      [m["properties"] for m in typed]):
            for name, source_path, fmt in date_fields(props):
                fields[name] = (source_path, fmt)
    return fields


# ---------------------------------------------------------------- values

def values_at(doc, path):
    """All values at a dotted path, flattening lists (nested docs, arrays)."""
    current = [doc]
    for key in path.split("."):
        nxt = []
        for item in current:
            if isinstance(item, list):
                item_list = item
            else:
                item_list = [item]
            for obj in item_list:
                if isinstance(obj, dict) and key in obj:
                    nxt.append(obj[key])
        current = nxt
    out = []
    for value in current:
        out.extend(value if isinstance(value, list) else [value])
    return [v for v in out if v is not None]


def shape_of(value):
    if isinstance(value, bool):
        return "<bool>", False
    if isinstance(value, (int, float)):
        return "<number>", False
    if not isinstance(value, str):
        return f"<{type(value).__name__}>", False
    if value == "":
        return "<empty>", False
    shape = re.sub(r"\d", "9", value)
    if len(shape) > 40 or not DATE_LIKE.match(shape):
        return "<not date-like>", False
    return shape, True


# ---------------------------------------------------------------- scan

def scan_index(args, index, fields, stats, examples, lock):
    source_paths = sorted({path for path, _ in fields.values()})
    by_path = defaultdict(list)
    for name, (path, _) in fields.items():
        by_path[path].append(name)
    budget = slice_budget(args.max_docs, args.slices)
    progress = {"docs": 0}
    started = time.time()

    def worker(slice_id):
        body = {"size": args.batch, "_source": source_paths, "sort": ["_doc"]}
        if args.query:
            body["query"] = json.loads(args.query)
        if args.slices > 1:
            body["slice"] = {"id": slice_id, "max": args.slices}
        resp = ok(es(args.es, "POST", f"/{index}/_search?scroll={args.scroll}", body),
                  f"scroll {index}")
        seen = 0
        local = Counter()
        local_examples = defaultdict(list)
        while True:
            hits = resp["hits"]["hits"]
            if not hits:
                break
            for hit in hits:
                src = hit.get("_source", {})
                for path, names in by_path.items():
                    for value in values_at(src, path):
                        shape, keep = shape_of(value)
                        for name in names:
                            local[(name, shape)] += 1
                            ex = local_examples[(name, shape)]
                            if keep and len(ex) < args.examples and value not in ex:
                                ex.append(value)
            seen += len(hits)
            with lock:
                progress["docs"] += len(hits)
                done = progress["docs"]
            if done % (args.batch * 20) < len(hits):
                rate = done / max(time.time() - started, 1e-6)
                print(f"  {index}: {done:,} docs ({rate:,.0f}/s)", file=sys.stderr, flush=True)
            if budget and seen >= budget:
                break
            if args.sleep:
                time.sleep(args.sleep)
            resp = ok(es(args.es, "POST", "/_search/scroll",
                         {"scroll": args.scroll, "scroll_id": resp["_scroll_id"]}), "scroll")
        es(args.es, "DELETE", "/_search/scroll", {"scroll_id": [resp["_scroll_id"]]})
        with lock:
            stats.update(local)
            for key, vals in local_examples.items():
                merged = examples[key]
                merged.extend(v for v in vals if v not in merged)
                del merged[args.examples:]

    run_in_threads(worker, args.slices)
    return progress["docs"], time.time() - started


def slice_budget(max_docs, slices):
    """Documents each sliced scroll reads, or None for all of them.

    >>> slice_budget(0, 4), slice_budget(10, 4), slice_budget(2, 4)
    (None, 2, 1)
    """
    return max(1, max_docs // slices) if max_docs else None


def run_in_threads(target, count):
    """Call ``target(i)`` for each ``i`` in ``range(count)`` in parallel, and
    raise the first error any call raised, so a failed slice cannot pass for a
    complete census.
    """
    errors = []

    def run(i):
        try:
            target(i)
        except BaseException as exc:  # ok() raises SystemExit
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0]


def cmd_scan(args):
    if args.index:
        indices = args.index
    else:
        cat = ok(es(args.es, "GET", "/_cat/indices?format=json&h=index,docs.count"), "list indices")
        indices = sorted(i["index"] for i in cat if not i["index"].startswith("."))
    report = {"cluster": ok(es(args.es, "GET", "/"), "info")["version"]["number"], "indices": {}}
    for index in indices:
        fields = index_date_fields(args.es, index)
        if not fields:
            print(f"{index}: no date fields, skipped", file=sys.stderr)
            continue
        print(f"{index}: {len(fields)} date fields", file=sys.stderr)
        stats, examples, lock = Counter(), defaultdict(list), threading.Lock()
        docs, secs = scan_index(args, index, fields, stats, examples, lock)
        report["indices"][index] = {
            "docs_scanned": docs,
            "seconds": round(secs, 1),
            "fields": {
                name: {"format": fmt, "source_path": path, "shapes": {
                    shape: {"count": count, "examples": examples.get((name, shape), [])}
                    for (n, shape), count in stats.most_common() if n == name
                }}
                for name, (path, fmt) in sorted(fields.items())
            },
        }
        with open(args.out, "w") as fh:  # write after every index, so partial runs are kept
            json.dump(report, fh, indent=1, sort_keys=True)
        print(f"{index}: {docs:,} docs in {secs:,.0f}s", file=sys.stderr)
    print(f"wrote {args.out}", file=sys.stderr)


# ---------------------------------------------------------------- verify

# A scratch index of this run's own, so verify never deletes an existing index
VERIFY_INDEX = f"date_census_verify_{uuid.uuid4().hex[:12]}"


def try_parse(base, typed, fmt, value):
    path = f"/{VERIFY_INDEX}/doc/1" if typed else f"/{VERIFY_INDEX}/_doc/1"
    es(base, "DELETE", f"/{VERIFY_INDEX}")
    mapping = {"dynamic": False, "properties": {"d": {"type": "date", "format": fmt}}}
    ok(es(base, "PUT", f"/{VERIFY_INDEX}",
          {"mappings": {"doc": mapping} if typed else mapping}), "create verify index")
    status, body = es(base, "PUT", path + "?refresh=true", {"d": value})
    if status >= 300:
        return None
    _, res = es(base, "POST", f"/{VERIFY_INDEX}/_search", {
        "docvalue_fields": [{"field": "d", "format": "epoch_millis"}]})
    return res["hits"]["hits"][0]["fields"]["d"][0]


def broken_by_new_format(rows):
    """Rows the old format parses and the new one rejects or reads differently.

    >>> rows = [("i", "f", "a", 1, "5", "5"), ("i", "f", "b", 2, "5", None),
    ...         ("i", "f", "c", 3, "5", "6"), ("i", "f", "d", 4, None, "5")]
    >>> [row[2] for row in broken_by_new_format(rows)]
    ['b', 'c']
    """
    return [row for row in rows if row[4] is not None and row[5] != row[4]]


def cmd_verify(args):
    report = json.load(open(args.census))
    version = ok(es(args.es, "GET", "/"), "info")["version"]["number"]
    typed = version.startswith("6.")
    print(f"verifying against ES {version}; census from ES {report['cluster']}\n")
    rows = []
    for index, info in report["indices"].items():
        for field, finfo in info["fields"].items():
            for shape, sinfo in finfo["shapes"].items():
                if not sinfo["examples"]:
                    continue
                for value in sinfo["examples"][:1]:
                    if args.baseline_es and try_parse(args.baseline_es, True, args.old_format, value) is None:
                        continue
                    old = try_parse(args.es, typed, args.old_format, value)
                    new = try_parse(args.es, typed, args.new_format, value) if args.new_format else None
                    rows.append((index, field, shape, sinfo["count"], old, new))
    es(args.es, "DELETE", f"/{VERIFY_INDEX}")
    if args.baseline_es:
        es(args.baseline_es, "DELETE", f"/{VERIFY_INDEX}")
    bad = [r for r in rows if r[4] is None]
    print(f"{len(rows)} (field, shape) pairs checked; {len(bad)} rejected with the old format\n")
    for index, field, shape, count, old, new in sorted(bad, key=lambda r: -r[3]):
        fix = "" if not args.new_format else ("  -> OK with new format" if new else "  -> STILL REJECTED")
        print(f"{count:>14,}  {index}  {field}  {shape}{fix}")
    if args.new_format:
        broken = broken_by_new_format(rows)
        print(f"\n{len(broken)} accepted by the old format and rejected or read differently by the new one\n")
        for index, field, shape, count, old, new in sorted(broken, key=lambda r: -r[3]):
            result = "rejected" if new is None else f"{old} -> {new} (epoch ms)"
            print(f"{count:>14,}  {index}  {field}  {shape}  {result}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    scan = sub.add_parser("scan")
    scan.add_argument("--es", required=True)
    scan.add_argument("--out", required=True)
    scan.add_argument("--index", action="append", help="index or alias; repeatable (default: all non-dot indices)")
    scan.add_argument(
        "--query",
        help='JSON query to scan a subset, e.g. \'{"range": {"received_on": {"gte": "2026-11-01"}}}\'',
    )
    scan.add_argument("--max-docs", type=int, default=0, help="per index; 0 = all")
    scan.add_argument("--batch", type=int, default=2000)
    scan.add_argument("--slices", type=int, default=1, help="parallel sliced scrolls per index")
    scan.add_argument("--scroll", default="5m")
    scan.add_argument("--sleep", type=float, default=0, help="seconds to pause between batches (throttle)")
    scan.add_argument("--examples", type=int, default=3, help="raw example values kept per date-like shape")
    verify = sub.add_parser("verify")
    verify.add_argument("--census", required=True)
    verify.add_argument("--es", required=True)
    verify.add_argument("--old-format", required=True)
    verify.add_argument("--new-format")
    verify.add_argument("--baseline-es", help="an ES 6 cluster: skip shapes it also rejects with --old-format "
                        "(they never got indexed, e.g. ignore_malformed fields)")
    args = parser.parse_args()
    {"scan": cmd_scan, "verify": cmd_verify}[args.cmd](args)


if __name__ == "__main__":
    main()
