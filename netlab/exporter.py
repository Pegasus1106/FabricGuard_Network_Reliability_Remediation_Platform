"""Prometheus exporter for the lab.

A background loop collects lab state every --interval seconds (management path:
docker exec) and runs short data-plane probes. Scrapes return the latest
cycle. Prometheus' own `up{job="netlab"}` reports whether this exporter is
alive; `netlab_collector_*` report whether the exporter could read the lab.
Routing alerts are gated on both, so a dead collector produces a telemetry
alert rather than a false routing alert.
"""
from __future__ import annotations

import argparse
import logging
import threading
import time

from prometheus_client import start_http_server
from prometheus_client.core import REGISTRY, GaugeMetricFamily

from . import checks as chk
from . import intent
from .collect import PROTOCOL_DAEMONS, Snapshot, collect
from .inventory import Inventory, load_inventory
from .runner import DockerRunner, Runner

log = logging.getLogger("netlab.exporter")


class LabCollector:
    def __init__(self, inv: Inventory, runner: Runner, interval: float, probe_count: int, probe_interval: float):
        self.inv, self.runner = inv, runner
        self.interval, self.probe_count, self.probe_interval = interval, probe_count, probe_interval
        self.lock = threading.Lock()
        self.snap: Snapshot | None = None
        self.results: list[chk.CheckResult] = []
        self.cycles = 0
        self.failures = 0
        self.last_success = 0.0
        self.last_duration = 0.0
        self.last_ok = False
        self.probe_sent: dict[str, int] = {}
        self.probe_recv: dict[str, int] = {}

    def loop(self) -> None:
        while True:
            t0 = time.time()
            try:
                snap = collect(self.inv, self.runner, probes=True, probe_count=self.probe_count,
                               probe_interval=self.probe_interval)
                results = chk.run_checks(self.inv, snap)
                ok = any(st.reachable for st in snap.nodes.values())
                with self.lock:
                    self.snap, self.results, self.last_ok = snap, results, ok
                    self.cycles += 1
                    self.last_duration = time.time() - t0
                    if ok:
                        self.last_success = time.time()
                    else:
                        self.failures += 1
                    for name, pr in snap.probes.items():
                        if pr.ok and pr.summary:
                            self.probe_sent[name] = self.probe_sent.get(name, 0) + pr.summary.sent
                            self.probe_recv[name] = self.probe_recv.get(name, 0) + pr.summary.received
            except Exception:  # keep the exporter alive; report via metrics
                log.exception("collection cycle failed")
                with self.lock:
                    self.cycles += 1
                    self.failures += 1
                    self.last_ok = False
                    self.last_duration = time.time() - t0
            time.sleep(max(0.0, self.interval - (time.time() - t0)))

    # prometheus_client custom collector protocol
    def describe(self):
        return []

    def collect(self):
        with self.lock:
            snap, results = self.snap, list(self.results)
            meta = dict(cycles=self.cycles, failures=self.failures, last_success=self.last_success,
                        duration=self.last_duration, ok=self.last_ok)
            sent, recv = dict(self.probe_sent), dict(self.probe_recv)
        lab = self.inv.name

        g = GaugeMetricFamily("netlab_collector_cycle_ok", "1 if the last collection cycle could read the lab", labels=["lab"])
        g.add_metric([lab], 1.0 if meta["ok"] else 0.0)
        yield g
        g = GaugeMetricFamily("netlab_collector_last_success_timestamp_seconds", "Unix time of the last good cycle", labels=["lab"])
        g.add_metric([lab], meta["last_success"])
        yield g
        g = GaugeMetricFamily("netlab_collector_cycle_duration_seconds", "Duration of the last cycle", labels=["lab"])
        g.add_metric([lab], meta["duration"])
        yield g
        g = GaugeMetricFamily("netlab_collector_cycles", "Collection cycles since start", labels=["lab"])
        g.add_metric([lab], meta["cycles"])
        yield g
        g = GaugeMetricFamily("netlab_collector_cycle_failures", "Failed cycles since start", labels=["lab"])
        g.add_metric([lab], meta["failures"])
        yield g
        if snap is None:
            return

        target = GaugeMetricFamily("netlab_target_reachable", "1 if the node answered over the management path",
                                   labels=["lab", "node"])
        for node, st in snap.nodes.items():
            target.add_metric([lab, node], 1.0 if st.reachable else 0.0)
        yield target

        by_cat: dict[str, list[chk.CheckResult]] = {}
        for r in results:
            by_cat.setdefault(r.category, []).append(r)

        def status_gauge(name, help_, cat, labelnames, labelfn):
            g = GaugeMetricFamily(name, help_ + " (1 up/present, 0 down/absent; series omitted when unknown)",
                                  labels=["lab"] + labelnames)
            for r in by_cat.get(cat, []):
                if r.status == chk.UNKNOWN:
                    continue
                g.add_metric([lab] + labelfn(r), 1.0 if r.status == chk.PASS else 0.0)
            return g

        yield status_gauge("netlab_routing_daemon_up", "Routing daemon process running", "daemon",
                           ["node", "daemon"], lambda r: [r.node, r.item])
        yield status_gauge("netlab_interface_oper_up", "Intended interface operationally up", "interface",
                           ["node", "interface"], lambda r: [r.node, r.item])
        yield status_gauge("netlab_bgp_session_up", "Expected BGP session Established", "bgp_session",
                           ["node", "peer"], lambda r: [r.node, r.item])
        yield status_gauge("netlab_ospf_adjacency_full", "Expected OSPF adjacency Full", "ospf_adjacency",
                           ["node", "peer"], lambda r: [r.node, r.item])
        yield status_gauge("netlab_expected_route_present", "Expected route installed", "route",
                           ["node", "prefix"], lambda r: [r.node, r.item])
        yield status_gauge("netlab_route_ecmp_ok", "Expected route has the intended number of next hops",
                           "route_ecmp", ["node", "prefix"], lambda r: [r.node, r.item])
        yield status_gauge("netlab_host_gateway_ok", "Host default route points at its leaf", "host_gateway",
                           ["node"], lambda r: [r.node])

        g = GaugeMetricFamily("netlab_route_nexthops", "Active next hops of expected routes", labels=["lab", "node", "prefix"])
        for r in by_cat.get("route_ecmp", []):
            if r.status != chk.UNKNOWN and isinstance(r.observed, int):
                g.add_metric([lab, r.node, r.item], float(r.observed))
        yield g

        g = GaugeMetricFamily("netlab_bgp_prefixes_received", "Prefixes received per BGP session", labels=["lab", "node", "peer"])
        if self.inv.protocol == "bgp":
            for s in intent.expected_sessions(self.inv):
                st = snap.nodes.get(s.node)
                sec = st.get("bgp") if st and st.reachable else None
                if sec and sec.ok and s.peer_ip in sec.data and sec.data[s.peer_ip].prefixes_received is not None:
                    g.add_metric([lab, s.node, f"{s.peer}({s.peer_ip})"], float(sec.data[s.peer_ip].prefixes_received))
        yield g

        loss = GaugeMetricFamily("netlab_probe_loss_ratio", "Loss ratio of the last probe burst", labels=["lab", "probe"])
        rtt = GaugeMetricFamily("netlab_probe_rtt_avg_seconds", "Average RTT of the last probe burst", labels=["lab", "probe"])
        pok = GaugeMetricFamily("netlab_probe_ok", "1 if the probe ran and produced parseable output", labels=["lab", "probe"])
        for name, pr in snap.probes.items():
            pok.add_metric([lab, name], 1.0 if pr.ok else 0.0)
            if pr.ok and pr.summary:
                loss.add_metric([lab, name], pr.summary.loss_ratio)
                if pr.summary.rtt_avg_ms is not None:
                    rtt.add_metric([lab, name], pr.summary.rtt_avg_ms / 1000.0)
        yield loss
        yield rtt
        yield pok
        sent_c = GaugeMetricFamily("netlab_probe_packets_sent", "Probe packets sent since exporter start", labels=["lab", "probe"])
        recv_c = GaugeMetricFamily("netlab_probe_packets_received", "Probe replies since exporter start", labels=["lab", "probe"])
        for name in sent:
            sent_c.add_metric([lab, name], float(sent[name]))
            recv_c.add_metric([lab, name], float(recv.get(name, 0)))
        yield sent_c
        yield recv_c

        summ = GaugeMetricFamily("netlab_checks", "Check results of the last cycle by status", labels=["lab", "status"])
        counts = chk.summarize(results)
        for status, n in counts.items():
            summ.add_metric([lab, status], float(n))
        yield summ


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="netlab Prometheus exporter")
    ap.add_argument("--inventory", default="inventory/bgp.yml")
    ap.add_argument("--port", type=int, default=9108)
    ap.add_argument("--interval", type=float, default=5.0, help="seconds between collection cycles")
    ap.add_argument("--probe-count", type=int, default=10)
    ap.add_argument("--probe-interval", type=float, default=0.1)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    inv = load_inventory(args.inventory)
    lc = LabCollector(inv, DockerRunner(), args.interval, args.probe_count, args.probe_interval)
    REGISTRY.register(lc)
    threading.Thread(target=lc.loop, daemon=True).start()
    start_http_server(args.port)
    log.info("exporter for %s listening on :%d (interval %.1fs)", inv.name, args.port, args.interval)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
