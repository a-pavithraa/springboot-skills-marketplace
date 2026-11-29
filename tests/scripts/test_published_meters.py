"""Every meter a shipped dashboard panel reads must be on the allow-list in application-observability-defaults.yml.

The defaults set management.metrics.enable.all to false, so a panel that queries a meter the list leaves out shows
"no data" with no error anywhere. This test fails on the harness side instead, when the panel or the list changes.

Run from the repository root:
    python3 -m unittest discover -s tests/scripts -v
"""

import json
import re
import unittest
from pathlib import Path

ASSETS = (Path(__file__).resolve().parents[2] / "plugins/springboot-architecture/skills/spring-boot-team-harness"
          / "assets/observability")
DEFAULTS = ASSETS / "application-observability-defaults.yml"
DASHBOARDS = sorted((ASSETS / "dashboards").glob("*.json"))

# A Prometheus series name is the Micrometer name with dots as underscores, plus a unit and a statistic suffix.
SUFFIXES = ("_total", "_count", "_sum", "_bucket", "_max", "_bytes", "_milliseconds", "_seconds", "_percent")
METRIC_NAME = re.compile(r"(?<![\w.$])([a-z][a-z0-9_]*[a-z0-9])\s*(?:\{|\[|$|\))")
PROMQL_WORDS = {"sum", "rate", "increase", "by", "le", "max", "min", "avg", "count", "histogram_quantile", "on", "and",
                "or", "unless", "without", "group_left", "group_right", "offset", "bool", "irate", "label_replace",
                "clamp_min", "clamp_max", "topk", "bottomk", "abs", "ceil", "floor", "round", "time", "vector",
                "scalar", "sort", "sort_desc", "quantile", "stddev", "stdvar", "changes", "delta", "deriv",
                "predict_linear", "resets", "absent", "present_over_time", "last_over_time", "max_over_time",
                "min_over_time", "avg_over_time", "sum_over_time", "count_over_time", "increase_over_time"}


def enabled_prefixes() -> tuple[set[str], bool]:
    """(meter prefixes enabled in the defaults, whether 'all' is false)."""
    text = DEFAULTS.read_text(encoding="utf-8")
    block = re.search(r"^    enable:\n((?:      .*\n)+)", text, re.M)
    assert block, "no management.metrics.enable block in the defaults"
    entries = dict(re.findall(r"^      \"?\[?([\w.]+)]?\"?: (true|false)$", block.group(1), re.M))
    return {name for name, value in entries.items() if value == "true" and name != "all"}, entries.get("all") == "false"


def meter_name(series: str) -> str:
    name = series
    changed = True
    while changed:
        changed = False
        for suffix in SUFFIXES:
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                changed = True
    return name.replace("_", ".")


def series_in(expr: str) -> set[str]:
    """Prometheus series names in one PromQL expression. Loki queries (a stream selector first) have none, and
    names inside by (...) / without (...) are labels, not series."""
    if re.match(r"\s*\{", expr):
        return set()
    stripped = re.sub(r"\b(?:by|without|on|ignoring|group_left|group_right)\s*\([^)]*\)", "", expr)
    return {match.group(1) for match in METRIC_NAME.finditer(stripped)
            if match.group(1) not in PROMQL_WORDS and "_" in match.group(1)}


def panel_series() -> dict[str, set[str]]:
    """Prometheus series names read by each dashboard, keyed by dashboard file name."""
    return {dashboard.name: {name for expr in expressions(json.loads(dashboard.read_text(encoding="utf-8")))
                             for name in series_in(expr)}
            for dashboard in DASHBOARDS}


def expressions(node) -> list[str]:
    if isinstance(node, dict):
        own = [node["expr"]] if isinstance(node.get("expr"), str) else []
        return own + [expr for value in node.values() for expr in expressions(value)]
    if isinstance(node, list):
        return [expr for item in node for expr in expressions(item)]
    return []


def covered(meter: str, prefixes: set[str]) -> bool:
    """PropertiesMeterFilter matches the longest enabled prefix, walking the name up by dots."""
    name = meter
    while name:
        if name in prefixes:
            return True
        name = name.rpartition(".")[0]
    return False


class PublishedMetersTests(unittest.TestCase):

    def test_defaults_deny_every_meter_not_listed(self):
        _, denies_all = enabled_prefixes()
        self.assertTrue(denies_all, "management.metrics.enable.all must be false")

    def test_every_dashboard_panel_reads_an_enabled_meter(self):
        prefixes, _ = enabled_prefixes()
        series = panel_series()
        self.assertTrue(series and all(series.values()), f"no PromQL found in {DASHBOARDS}")
        missing = {dashboard: sorted(meter_name(name) for name in names if not covered(meter_name(name), prefixes))
                   for dashboard, names in series.items()}
        missing = {dashboard: meters for dashboard, meters in missing.items() if meters}
        self.assertEqual({}, missing, "panels read meters the allow-list drops; add them to "
                                       "management.metrics.enable in application-observability-defaults.yml")

    def test_meter_name_mapping_strips_units_and_statistics(self):
        for series, meter in (("http_server_requests_milliseconds_bucket", "http.server.requests"),
                              ("jvm_memory_used_bytes", "jvm.memory.used"),
                              ("logback_events_total", "logback.events"),
                              ("hikaricp_connections_pending", "hikaricp.connections.pending"),
                              ("jvm_gc_pause_milliseconds_sum", "jvm.gc.pause")):
            self.assertEqual(meter, meter_name(series), series)

    def test_an_unlisted_meter_in_a_panel_is_reported(self):
        prefixes, _ = enabled_prefixes()
        self.assertFalse(covered("http.client.requests", prefixes))
        self.assertTrue(covered("hikaricp.connections.pending", prefixes))

    def test_labels_and_loki_queries_are_not_series(self):
        self.assertEqual({"jdbc_query_milliseconds_bucket"},
                         series_in('histogram_quantile(0.95, sum by (le, jdbc_datasource_pool) '
                                   '(rate(jdbc_query_milliseconds_bucket{job="$service"}[5m])))'))
        self.assertEqual(set(), series_in('sum by (detected_level) (count_over_time({service_name="$service"}[1m]))'))
        self.assertEqual({"http_client_requests_milliseconds_count"},
                         series_in('sum(rate(http_client_requests_milliseconds_count{outcome="SERVER_ERROR"}[5m]))'))


if __name__ == "__main__":
    unittest.main()
