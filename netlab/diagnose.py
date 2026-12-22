"""Deterministic, evidence-grounded diagnosis.

This classifies the failing checks into one fault category and lists the
evidence lines and next diagnostic commands. Every statement it makes cites a
check result, so it can be scored against the fault that was actually injected
(see experiment.py, field `diagnosis_correct`). It never changes the lab.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import checks as chk

# scenario name -> diagnosis label that counts as correct
EXPECTED_LABEL = {
    "link_down": "link_down",
    "link_down_remote": "link_down",
    "ospf_link_down": "link_down",
    "daemon_stop": "routing_daemon_down",
    "prefix_filter": "route_policy",
    "netem": "dataplane_degradation",
    "collector_stop": "telemetry_failure",
}


@dataclass
class Diagnosis:
    label: str
    summary: str
    evidence: list[str] = field(default_factory=list)
    next_steps: list[str] = field(default_factory=list)


def diagnose(results: list[chk.CheckResult], collector_up: bool | None = None) -> Diagnosis:
    failing = [r for r in results if r.status == chk.FAIL]
    unknown = [r for r in results if r.status == chk.UNKNOWN]
    by_cat: dict[str, list[chk.CheckResult]] = {}
    for r in failing:
        by_cat.setdefault(r.category, []).append(r)

    def ev(rs):
        return [f"{r.id}: expected {r.expected}, observed {r.observed} {r.detail}".rstrip() for r in rs]

    if collector_up is False:
        healthy_net = not failing
        return Diagnosis(
            "telemetry_failure",
            "The monitoring collector is down. Direct checks of the lab "
            + ("pass, so the network itself is healthy." if healthy_net else "also show failures; investigate both."),
            ["prometheus: up{job=\"netlab\"} == 0"] + ev(failing[:5]),
            ["docker ps -a --filter name=netlab-exporter", "docker logs --tail 50 netlab-exporter"],
        )
    collection = [r for r in results if r.category == "collection"]
    if collection and all(r.status == chk.UNKNOWN for r in collection):
        return Diagnosis("telemetry_failure", "No node could be reached through management; state is unknown.",
                         ev(unknown), ["docker ps --filter label=containerlab"])

    if "daemon" in by_cat:
        d = by_cat["daemon"]
        nodes = sorted({r.node for r in d})
        affected = by_cat.get("bgp_session", []) + by_cat.get("ospf_adjacency", [])
        return Diagnosis(
            "routing_daemon_down",
            f"Routing daemon stopped on {', '.join(nodes)}; {len(affected)} session(s) down as a consequence.",
            ev(d) + ev(affected[:6]) + ev(by_cat.get("route_ecmp", [])[:4]),
            [f"docker exec clab-<lab>-{n} pidof {d[0].item}" for n in nodes]
            + ["netlab remediate --dry-run"],
        )

    admin_down = [r for r in by_cat.get("interface", []) if "admin=down" in str(r.observed)]
    if admin_down or "interface" in by_cat:
        intfs = admin_down or by_cat["interface"]
        return Diagnosis(
            "link_down",
            "Link failure: " + ", ".join(f"{r.node}:{r.item} ({r.observed})" for r in intfs)
            + ". Check whether routes still have an alternate next hop.",
            ev(intfs) + ev(by_cat.get("bgp_session", []) + by_cat.get("ospf_adjacency", []))
            + ev(by_cat.get("route_ecmp", [])[:4]) + ev(by_cat.get("route", [])[:4]),
            [f"docker exec clab-<lab>-{r.node} ip -s link show {r.item}" for r in intfs]
            + ["netlab collect --json | jq '.nodes[].sections.routes'"],
        )

    sessions_failing = by_cat.get("bgp_session", []) + by_cat.get("ospf_adjacency", [])
    routes_missing = by_cat.get("route", [])
    if routes_missing and not sessions_failing:
        return Diagnosis(
            "route_policy",
            "All routing sessions are up but expected routes are missing. This points at route policy "
            "(prefix-list/route-map) or origination, not at reachability of the peers.",
            ev(routes_missing),
            ["netlab drift", "vtysh -c 'show bgp ipv4 unicast neighbors <peer> advertised-routes'",
             "vtysh -c 'show ip prefix-list'"],
        )
    if sessions_failing:
        return Diagnosis("session_down", "Routing sessions are down without a daemon or interface fault.",
                         ev(sessions_failing), ["vtysh -c 'show bgp summary'", "check /tmp/frr.log"])

    dp = by_cat.get("probe_loss", []) + by_cat.get("probe_latency", [])
    if dp:
        return Diagnosis(
            "dataplane_degradation",
            "Forwarding is degraded (loss and/or latency) while routing sessions and routes are healthy.",
            ev(dp),
            ["tc qdisc show (on hosts and routers)", "tcpdump -ni eth1 icmp", "ip -s link"],
        )
    if failing:
        return Diagnosis("other", "Checks fail outside the known categories.", ev(failing[:10]), [])
    if unknown:
        return Diagnosis("unknown", "Some evidence could not be collected.", ev(unknown[:10]), [])
    return Diagnosis("healthy", "All checks pass.", [], [])
