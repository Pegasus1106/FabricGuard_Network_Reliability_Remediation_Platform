"""Compare observed state (a Snapshot) with intended state (the inventory).

Every check returns pass, fail, or unknown. "unknown" means the evidence could
not be collected or parsed. It is reported separately so a collection problem
is never mistaken for a routing failure, or for health.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from . import intent
from .collect import Snapshot
from .inventory import Inventory

PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"


@dataclass
class CheckResult:
    category: str
    node: str
    item: str
    status: str
    expected: Any = None
    observed: Any = None
    detail: str = ""

    @property
    def id(self) -> str:
        return f"{self.category}:{self.node}:{self.item}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["id"] = self.id
        return d


@dataclass
class Thresholds:
    max_loss_ratio: float = 0.0
    max_rtt_ms: float = 20.0


def _section(snap: Snapshot, node: str, name: str):
    st = snap.nodes.get(node)
    if st is None:
        return None, f"{node} not collected"
    if not st.reachable:
        return None, f"{node} unreachable via management: {st.error}"
    sec = st.get(name)
    if not sec.ok:
        return None, sec.error
    return sec.data, None


def run_checks(inv: Inventory, snap: Snapshot, thresholds: Thresholds | None = None,
               include_probes: bool = True) -> list[CheckResult]:
    t = thresholds or Thresholds()
    results: list[CheckResult] = []
    add = results.append

    # --- management/collection reachability -------------------------------
    for node in inv.node_names():
        st = snap.nodes.get(node)
        ok = st is not None and st.reachable
        add(CheckResult("collection", node, "exec", PASS if ok else UNKNOWN, True, ok,
                        "" if ok else (st.error if st else "not collected")))

    # --- routing daemons ---------------------------------------------------
    from .collect import PROTOCOL_DAEMONS
    for node in inv.routers:
        data, err = _section(snap, node, "daemons")
        for d in PROTOCOL_DAEMONS[inv.protocol]:
            if data is None:
                add(CheckResult("daemon", node, d, UNKNOWN, "running", None, err or ""))
            else:
                running = data.get(d)
                add(CheckResult("daemon", node, d, PASS if running else FAIL, "running",
                                "running" if running else "stopped"))

    # --- interfaces --------------------------------------------------------
    for exp in intent.expected_interfaces(inv):
        data, err = _section(snap, exp.node, "interfaces")
        if data is None:
            add(CheckResult("interface", exp.node, exp.interface, UNKNOWN, "up", None, err or ""))
            add(CheckResult("interface_address", exp.node, exp.interface, UNKNOWN, exp.ip, None, err or ""))
            continue
        intf = data.get(exp.interface)
        if intf is None:
            add(CheckResult("interface", exp.node, exp.interface, FAIL, "up", "absent"))
            add(CheckResult("interface_address", exp.node, exp.interface, FAIL, exp.ip, None, "interface absent"))
            continue
        observed = f"admin={'up' if intf.admin_up else 'down'} oper={intf.oper_state.lower()}"
        add(CheckResult("interface", exp.node, exp.interface, PASS if intf.oper_up else FAIL, "up", observed))
        has_ip = exp.ip in intf.addresses
        add(CheckResult("interface_address", exp.node, exp.interface, PASS if has_ip else FAIL, exp.ip,
                        intf.addresses))

    # --- BGP sessions ------------------------------------------------------
    if inv.protocol == "bgp":
        expected_by_node: dict[str, set[str]] = {}
        for s in intent.expected_sessions(inv):
            expected_by_node.setdefault(s.node, set()).add(s.peer_ip)
            data, err = _section(snap, s.node, "bgp")
            item = f"{s.peer}({s.peer_ip})"
            if data is None:
                add(CheckResult("bgp_session", s.node, item, UNKNOWN, "Established", None, err or ""))
                continue
            peer = data.get(s.peer_ip)
            if peer is None:
                add(CheckResult("bgp_session", s.node, item, FAIL, "Established", "not configured",
                                "expected neighbor missing from running config"))
                continue
            if peer.remote_as != s.remote_asn:
                add(CheckResult("bgp_session", s.node, item, FAIL, f"AS{s.remote_asn}", f"AS{peer.remote_as}",
                                "remote ASN mismatch"))
                continue
            add(CheckResult("bgp_session", s.node, item, PASS if peer.established else FAIL, "Established",
                            peer.state, f"pfxRcd={peer.prefixes_received} pfxSnt={peer.prefixes_sent}"))
        for node, ips in expected_by_node.items():
            data, _ = _section(snap, node, "bgp")
            for ip in sorted(set(data or {}) - ips):
                add(CheckResult("bgp_unexpected_peer", node, ip, FAIL, None, data[ip].state,
                                "neighbor configured but not in inventory"))

    # --- OSPF adjacencies --------------------------------------------------
    if inv.protocol == "ospf":
        for a in intent.expected_adjacencies(inv):
            data, err = _section(snap, a.node, "ospf")
            item = f"{a.peer}({a.peer_router_id})@{a.interface}"
            if data is None:
                add(CheckResult("ospf_adjacency", a.node, item, UNKNOWN, "Full", None, err or ""))
                continue
            match = [n for n in data if n.router_id == a.peer_router_id and n.interface == a.interface]
            if not match:
                add(CheckResult("ospf_adjacency", a.node, item, FAIL, "Full", "absent"))
            else:
                add(CheckResult("ospf_adjacency", a.node, item, PASS if match[0].full else FAIL, "Full",
                                match[0].state))

    # --- routes ------------------------------------------------------------
    for e in intent.expected_routes(inv):
        data, err = _section(snap, e.node, "routes")
        if data is None:
            add(CheckResult("route", e.node, e.prefix, UNKNOWN, e.protocol, None, err or ""))
            continue
        route = data.get(e.prefix)
        if route is None or route.protocol != e.protocol:
            add(CheckResult("route", e.node, e.prefix, FAIL, f"{e.protocol} installed",
                            "absent" if route is None else f"{route.protocol}"))
            if e.nexthops:
                add(CheckResult("route_ecmp", e.node, e.prefix, FAIL, e.nexthops, 0))
            continue
        active = route.active_nexthops
        installed = route.installed and len(active) > 0
        add(CheckResult("route", e.node, e.prefix, PASS if installed else FAIL, f"{e.protocol} installed",
                        f"{route.protocol} installed={route.installed} active_nexthops={len(active)}"))
        if e.nexthops:
            hops = sorted(f"{n.get('ip')}@{n.get('interfaceName')}" for n in active)
            want_ips = sorted(str(inv.link_between(e.node, v).other(e.node).ip.ip) for v in e.via)
            got_ips = sorted(str(n.get("ip")) for n in active)
            ok = len(active) == e.nexthops and (not want_ips or got_ips == want_ips)
            add(CheckResult("route_ecmp", e.node, e.prefix, PASS if ok else FAIL, e.nexthops, len(active),
                            f"want {' '.join(want_ips)} got {' '.join(hops)}"))

    # --- hosts: default gateway must point into the data plane -------------
    for h in inv.hosts.values():
        data, err = _section(snap, h.name, "default_route")
        if err is not None:
            add(CheckResult("host_gateway", h.name, "default", UNKNOWN, f"{h.gateway} dev {h.interface}", None, err))
            continue
        observed = f"{data.get('gateway')} dev {data.get('dev')}" if data else "none"
        ok = bool(data) and data.get("gateway") == str(h.gateway) and data.get("dev") == h.interface
        add(CheckResult("host_gateway", h.name, "default", PASS if ok else FAIL,
                        f"{h.gateway} dev {h.interface}", observed))

    # --- data-plane probes -------------------------------------------------
    if include_probes:
        for p in inv.probes:
            pr = snap.probes.get(p.name)
            if pr is None or not pr.ok:
                add(CheckResult("probe_loss", p.source, p.name, UNKNOWN, t.max_loss_ratio, None,
                                pr.error if pr else "probe not run"))
                continue
            s = pr.summary
            add(CheckResult("probe_loss", p.source, p.name, PASS if s.loss_ratio <= t.max_loss_ratio else FAIL,
                            f"<= {t.max_loss_ratio:.0%}", f"{s.loss_ratio:.0%}", f"{s.received}/{s.sent} replies"))
            if s.rtt_avg_ms is None:
                add(CheckResult("probe_latency", p.source, p.name, FAIL, f"<= {t.max_rtt_ms} ms", None,
                                "no replies"))
            else:
                add(CheckResult("probe_latency", p.source, p.name, PASS if s.rtt_avg_ms <= t.max_rtt_ms else FAIL,
                                f"<= {t.max_rtt_ms} ms", f"{s.rtt_avg_ms:.3f} ms"))
    return results


def summarize(results: list[CheckResult]) -> dict[str, int]:
    out = {PASS: 0, FAIL: 0, UNKNOWN: 0}
    for r in results:
        out[r.status] += 1
    return out


def healthy(results: list[CheckResult]) -> bool:
    return all(r.status == PASS for r in results)
