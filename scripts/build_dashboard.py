#!/usr/bin/env python3
"""Generate monitoring/grafana/dashboards/netlab.json.

The dashboard is generated so panels stay consistent; edit this file, not the JSON.
"""
import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "netlab-prom"}
OUT = Path(__file__).resolve().parent.parent / "monitoring/grafana/dashboards/netlab.json"
_id = 0


def pid():
    global _id
    _id += 1
    return _id


def target(expr, legend="", instant=False, fmt=None):
    t = {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": chr(64 + pid() % 26 or 1)}
    if instant:
        t["instant"] = True
        t["range"] = False
    if fmt:
        t["format"] = fmt
    return t


def updown_mappings(up="UP", down="DOWN"):
    return [{"type": "value", "options": {"0": {"text": down, "color": "red"}, "1": {"text": up, "color": "green"}}}]


def stat(title, expr, x, y, w=4, h=4, mappings=None, thresholds=None, unit=None, desc=""):
    return {
        "id": pid(), "type": "stat", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [target(expr, instant=True)],
        "options": {"colorMode": "background", "graphMode": "none", "reduceOptions": {"calcs": ["lastNotNull"]},
                    "textMode": "value"},
        "fieldConfig": {"defaults": {"mappings": mappings or [], "unit": unit or "none", "noValue": "NO DATA",
                                     "thresholds": thresholds or {"mode": "absolute", "steps": [
                                         {"color": "red", "value": None}, {"color": "green", "value": 1}]}},
                        "overrides": []},
    }


def timeline(title, expr, legend, x, y, w=12, h=8, desc=""):
    return {
        "id": pid(), "type": "state-timeline", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [target(expr, legend)],
        "options": {"showValue": "never", "mergeValues": True, "rowHeight": 0.8, "legend": {"showLegend": False}},
        "fieldConfig": {"defaults": {"mappings": updown_mappings(), "color": {"mode": "thresholds"},
                                     "thresholds": {"mode": "absolute", "steps": [
                                         {"color": "red", "value": None}, {"color": "green", "value": 1}]}},
                        "overrides": []},
    }


def series(title, targets, x, y, w=12, h=8, unit="none", desc="", max_=None):
    defaults = {"unit": unit, "custom": {"drawStyle": "line", "lineWidth": 1, "fillOpacity": 10,
                                         "showPoints": "never", "spanNulls": False}}
    if max_ is not None:
        defaults["max"] = max_
    return {
        "id": pid(), "type": "timeseries", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": targets,
        "options": {"legend": {"displayMode": "table", "placement": "right", "calcs": ["lastNotNull", "max"]},
                    "tooltip": {"mode": "multi"}},
        "fieldConfig": {"defaults": defaults, "overrides": []},
    }


def table(title, expr, x, y, w=24, h=6, desc=""):
    return {
        "id": pid(), "type": "table", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [target(expr, instant=True, fmt="table")],
        "transformations": [{"id": "organize", "options": {"excludeByName": {"Time": True, "Value": True, "__name__": True,
                                                                             "alertstate": True, "instance": True, "job": True}}}],
        "options": {"showHeader": True},
        "fieldConfig": {"defaults": {}, "overrides": []},
    }


def row(title, y):
    return {"id": pid(), "type": "row", "title": title, "collapsed": False, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1},
            "panels": []}


panels = [
    row("Telemetry health (is the collector itself working?)", 0),
    stat("Exporter scraped", 'max(up{job="netlab"})', 0, 1, mappings=updown_mappings("UP", "DOWN"),
         desc="Prometheus up{job=netlab}. DOWN means telemetry is missing; the network state is unknown, not failed."),
    stat("Exporter reads lab", "max(netlab_collector_cycle_ok)", 4, 1, mappings=updown_mappings("OK", "FAIL")),
    stat("Seconds since good cycle", "time() - max(netlab_collector_last_success_timestamp_seconds)", 8, 1, unit="s",
         thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 15},
                                                    {"color": "red", "value": 30}]}),
    stat("Collection cycle", "max(netlab_collector_cycle_duration_seconds)", 12, 1, unit="s",
         thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 4}]}),
    stat("Failing checks", 'sum(netlab_checks{status="fail"})', 16, 1,
         thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "red", "value": 1}]}),
    stat("Unknown checks", 'sum(netlab_checks{status="unknown"})', 20, 1,
         thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 1}]}),

    row("Control plane", 5),
    stat("BGP sessions Established", "sum(netlab_bgp_session_up)", 0, 6, w=6,
         thresholds={"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "orange", "value": 1},
                                                    {"color": "green", "value": 8}]},
         desc="8 = 4 eBGP sessions seen from both ends"),
    stat("Expected routes present", "sum(netlab_expected_route_present) / count(netlab_expected_route_present)", 6, 6,
         w=6, unit="percentunit",
         thresholds={"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "green", "value": 1}]}),
    stat("Routes with full ECMP", "sum(netlab_route_ecmp_ok) / count(netlab_route_ecmp_ok)", 12, 6, w=6,
         unit="percentunit",
         thresholds={"mode": "absolute", "steps": [{"color": "orange", "value": None}, {"color": "green", "value": 1}]}),
    stat("Routing daemons running", "sum(netlab_routing_daemon_up) / count(netlab_routing_daemon_up)", 18, 6, w=6,
         unit="percentunit",
         thresholds={"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "green", "value": 1}]}),
    timeline("BGP session state", "netlab_bgp_session_up", "{{node}} -> {{peer}}", 0, 10),
    timeline("Interface state", "netlab_interface_oper_up", "{{node}}:{{interface}}", 12, 10),
    timeline("Expected route present", "netlab_expected_route_present", "{{node}} {{prefix}}", 0, 18, h=10),
    series("Active next hops per expected route", [target("netlab_route_nexthops", "{{node}} {{prefix}}")], 12, 18, h=10),
    timeline("Routing daemon state", "netlab_routing_daemon_up", "{{node}} {{daemon}}", 0, 28, w=24, h=7),

    row("Data plane (host-to-host probes over eth1)", 35),
    series("Probe packet loss", [target("netlab_probe_loss_ratio", "{{probe}}")], 0, 36, unit="percentunit", max_=1),
    series("Probe RTT (avg of burst)", [target("netlab_probe_rtt_avg_seconds", "{{probe}}")], 12, 36, unit="s"),

    row("Alerts", 44),
    table("Firing alerts", 'ALERTS{alertstate="firing"}', 0, 45,
          desc="kind=telemetry means the collector is the problem; kind=network/dataplane are gated on a healthy collector."),
]

dashboard = {
    "uid": "netlab-overview", "title": "netlab - network reliability lab", "tags": ["netlab"], "timezone": "utc",
    "schemaVersion": 39, "version": 1, "editable": False, "refresh": "5s",
    "time": {"from": "now-30m", "to": "now"}, "panels": panels, "templating": {"list": []}, "annotations": {"list": []},
}

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(dashboard, indent=2) + "\n")
print(f"wrote {OUT}")
