"""Collect structured state from the running lab.

Each router is read with one `docker exec` that prints several delimited
sections, so the sections of one router come from the same moment. A section
that is missing or unparseable is stored with its error instead of data.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any

from . import parsers
from .inventory import Inventory
from .runner import Runner

PROTOCOL_DAEMONS = {"bgp": ["zebra", "mgmtd", "staticd", "bgpd"], "ospf": ["zebra", "mgmtd", "staticd", "ospfd"]}

ROUTER_SCRIPT = r"""
echo '@@ts'; echo $EPOCHREALTIME
echo '@@daemons'; for d in {daemons}; do if pidof $d >/dev/null; then echo "$d 1"; else echo "$d 0"; fi; done
{protocol_section}
echo '@@route'; vtysh -c 'show ip route json' 2>&1
echo '@@addr'; ip -j addr show 2>&1
echo '@@end'
"""
BGP_SECTION = "echo '@@bgp'; vtysh -c 'show bgp summary json' 2>&1"
OSPF_SECTION = "echo '@@ospf'; vtysh -c 'show ip ospf neighbor json' 2>&1"

HOST_SCRIPT = r"""
echo '@@ts'; echo $EPOCHREALTIME
echo '@@default'; ip -j route show default 2>&1
echo '@@addr'; ip -j addr show 2>&1
echo '@@end'
"""


@dataclass
class Section:
    ok: bool
    data: Any = None
    error: str | None = None


@dataclass
class NodeState:
    node: str
    reachable: bool
    lab_time: float | None
    sections: dict[str, Section] = field(default_factory=dict)
    error: str | None = None

    def get(self, name: str) -> Section:
        return self.sections.get(name) or Section(False, None, f"section {name} not collected")


@dataclass
class ProbeResult:
    name: str
    source: str
    target: str
    ok: bool
    summary: parsers.PingSummary | None = None
    error: str | None = None


@dataclass
class Snapshot:
    lab: str
    collected_at: float
    duration_s: float
    nodes: dict[str, NodeState]
    probes: dict[str, ProbeResult]

    def to_dict(self) -> dict:
        return asdict(self)


def split_sections(text: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current = None
    for line in (text or "").splitlines():
        if line.startswith("@@"):
            current = line[2:].strip()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {k: "\n".join(v) for k, v in sections.items()}


def _parse(name: str, raw: dict[str, str], fn) -> Section:
    if name not in raw:
        return Section(False, None, f"section '{name}' missing from output (truncated?)")
    try:
        return Section(True, fn(raw[name]))
    except parsers.ParseError as exc:
        return Section(False, None, str(exc))


def _parse_daemons(text: str) -> dict[str, bool]:
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] in ("0", "1"):
            out[parts[0]] = parts[1] == "1"
    if not out:
        raise parsers.ParseError("daemon status section is empty")
    return out


def parse_router_output(node: str, protocol: str, text: str, complete: bool = True) -> NodeState:
    raw = split_sections(text)
    ts = None
    try:
        ts = float(raw.get("ts", "").strip())
    except ValueError:
        pass
    state = NodeState(node=node, reachable=True, lab_time=ts)
    state.sections["daemons"] = _parse("daemons", raw, _parse_daemons)
    if protocol == "bgp":
        state.sections["bgp"] = _parse("bgp", raw, parsers.parse_bgp_summary)
    else:
        state.sections["ospf"] = _parse("ospf", raw, parsers.parse_ospf_neighbors)
    state.sections["routes"] = _parse("route", raw, parsers.parse_ip_route)
    state.sections["interfaces"] = _parse("addr", raw, parsers.parse_ip_addr)
    if "end" not in raw:
        state.error = "output truncated before end marker"
    return state


def parse_host_output(node: str, text: str) -> NodeState:
    raw = split_sections(text)
    try:
        ts = float(raw.get("ts", "").strip())
    except ValueError:
        ts = None
    state = NodeState(node=node, reachable=True, lab_time=ts)
    state.sections["default_route"] = _parse("default", raw, parsers.parse_default_route)
    state.sections["interfaces"] = _parse("addr", raw, parsers.parse_ip_addr)
    if "end" not in raw:
        state.error = "output truncated before end marker"
    return state


def collect_router(inv: Inventory, runner: Runner, node: str, timeout: float = 10.0) -> NodeState:
    daemons = " ".join(PROTOCOL_DAEMONS[inv.protocol])
    script = ROUTER_SCRIPT.format(daemons=daemons,
                                  protocol_section=BGP_SECTION if inv.protocol == "bgp" else OSPF_SECTION)
    res = runner.sh(inv.container(node), script, timeout=timeout)
    if res.rc in (124, 125, 126, 127) or ("@@ts" not in res.stdout):
        return NodeState(node=node, reachable=False, lab_time=None,
                         error=(res.stderr or res.stdout or f"exec rc={res.rc}").strip()[:300])
    return parse_router_output(node, inv.protocol, res.stdout)


def collect_host(inv: Inventory, runner: Runner, node: str, timeout: float = 10.0) -> NodeState:
    res = runner.sh(inv.container(node), HOST_SCRIPT, timeout=timeout)
    if "@@ts" not in res.stdout:
        return NodeState(node=node, reachable=False, lab_time=None,
                         error=(res.stderr or res.stdout or f"exec rc={res.rc}").strip()[:300])
    return parse_host_output(node, res.stdout)


def ping_command(interface: str, target: str, count: int, interval: float, timeout_s: int = 1) -> list[str]:
    # -I pins the probe to the data-plane interface so it cannot use eth0.
    return ["ping", "-n", "-q", "-c", str(count), "-i", str(interval), "-W", str(timeout_s), "-I", interface, target]


def run_probe(inv: Inventory, runner: Runner, probe, count: int = 10, interval: float = 0.2) -> ProbeResult:
    host = inv.hosts[probe.source]
    res = runner.run(inv.container(probe.source), ping_command(host.interface, str(probe.target), count, interval),
                     timeout=count * interval + 10)
    try:
        summary = parsers.parse_ping(res.stdout)
    except parsers.ParseError as exc:
        return ProbeResult(probe.name, probe.source, str(probe.target), False, None,
                           f"{exc}; rc={res.rc} {res.stderr.strip()[:200]}")
    return ProbeResult(probe.name, probe.source, str(probe.target), True, summary)


def collect(inv: Inventory, runner: Runner, probes: bool = True, probe_count: int = 10,
            probe_interval: float = 0.2) -> Snapshot:
    t0 = time.time()
    jobs: list[tuple[str, Any]] = []
    for r in inv.routers:
        jobs.append((f"node:{r}", lambda r=r: collect_router(inv, runner, r)))
    for h in inv.hosts:
        jobs.append((f"node:{h}", lambda h=h: collect_host(inv, runner, h)))
    if probes:
        for p in inv.probes:
            jobs.append((f"probe:{p.name}", lambda p=p: run_probe(inv, runner, p, probe_count, probe_interval)))
    results = runner.parallel(jobs, workers=max(4, len(jobs)))
    nodes = {k.split(":", 1)[1]: v for k, v in results.items() if k.startswith("node:")}
    probe_results = {k.split(":", 1)[1]: v for k, v in results.items() if k.startswith("probe:")}
    return Snapshot(inv.name, t0, time.time() - t0, nodes, probe_results)
