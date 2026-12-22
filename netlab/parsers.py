"""Parsers for FRR, iproute2 and ping output.

Each parser either returns structured data or raises ParseError. Callers turn
a ParseError into an "unknown" check result, never into a pass or a fail,
because missing evidence is not evidence of health or of failure.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field


class ParseError(ValueError):
    pass


def _json(text: str, what: str):
    text = (text or "").strip()
    if not text:
        raise ParseError(f"{what}: empty output")
    if "is not running" in text:
        raise ParseError(f"{what}: {text.splitlines()[0]}")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"{what}: invalid JSON ({exc.msg} at char {exc.pos})") from exc


# --------------------------------------------------------------------------- #
# FRR
# --------------------------------------------------------------------------- #

@dataclass
class BgpPeer:
    ip: str
    remote_as: int
    state: str
    prefixes_received: int | None
    prefixes_sent: int | None
    uptime_ms: int | None
    hostname: str | None

    @property
    def established(self) -> bool:
        return self.state == "Established"


def parse_bgp_summary(text: str) -> dict[str, BgpPeer]:
    data = _json(text, "show bgp summary json")
    if not isinstance(data, dict):
        raise ParseError("show bgp summary json: expected an object")
    if data == {}:
        return {}  # bgpd running with no peers configured
    af = data.get("ipv4Unicast")
    if not isinstance(af, dict) or not isinstance(af.get("peers"), dict):
        raise ParseError("show bgp summary json: missing ipv4Unicast.peers")
    peers = {}
    for ip, p in af["peers"].items():
        if not isinstance(p, dict) or "state" not in p or "remoteAs" not in p:
            raise ParseError(f"show bgp summary json: peer {ip} lacks state/remoteAs")
        peers[ip] = BgpPeer(
            ip=ip, remote_as=int(p["remoteAs"]), state=str(p["state"]),
            prefixes_received=p.get("pfxRcd"), prefixes_sent=p.get("pfxSnt"),
            uptime_ms=p.get("peerUptimeMsec"), hostname=p.get("hostname"),
        )
    return peers


@dataclass
class Route:
    prefix: str
    protocol: str
    selected: bool
    installed: bool
    nexthops: list[dict] = field(default_factory=list)

    @property
    def active_nexthops(self) -> list[dict]:
        return [n for n in self.nexthops if n.get("active") and n.get("fib", True)]


def parse_ip_route(text: str) -> dict[str, Route]:
    """Return the selected route for each prefix in `show ip route json`."""
    data = _json(text, "show ip route json")
    if not isinstance(data, dict):
        raise ParseError("show ip route json: expected an object")
    routes = {}
    for prefix, entries in data.items():
        if not isinstance(entries, list):
            raise ParseError(f"show ip route json: {prefix} is not a list")
        chosen = None
        for e in entries:
            if not isinstance(e, dict) or "protocol" not in e:
                raise ParseError(f"show ip route json: malformed entry for {prefix}")
            if e.get("selected"):
                chosen = e
                break
        if chosen is None and entries:
            chosen = entries[0]
        if chosen is None:
            continue
        nhs = [n for n in chosen.get("nexthops", []) if isinstance(n, dict)]
        routes[prefix] = Route(prefix, chosen["protocol"], bool(chosen.get("selected")),
                               bool(chosen.get("installed")), nhs)
    return routes


@dataclass
class OspfNeighbor:
    router_id: str
    state: str
    interface: str
    address: str | None

    @property
    def full(self) -> bool:
        return self.state.split("/")[0] == "Full"


def parse_ospf_neighbors(text: str) -> list[OspfNeighbor]:
    data = _json(text, "show ip ospf neighbor json")
    if not isinstance(data, dict):
        raise ParseError("show ip ospf neighbor json: expected an object")
    neighbors = data.get("neighbors", {})
    if not isinstance(neighbors, dict):
        raise ParseError("show ip ospf neighbor json: neighbors is not an object")
    out = []
    for rid, entries in neighbors.items():
        for e in entries if isinstance(entries, list) else [entries]:
            state = e.get("nbrState") or e.get("state") or ""
            iface = str(e.get("ifaceName", "")).split(":")[0]
            if not state:
                raise ParseError(f"show ip ospf neighbor json: neighbor {rid} has no state")
            out.append(OspfNeighbor(rid, state, iface, e.get("ifaceAddress") or e.get("address")))
    return out


@dataclass
class ConfigDiff:
    to_delete: list[str]
    to_add: list[str]

    @property
    def in_sync(self) -> bool:
        return not self.to_delete and not self.to_add

    def as_text(self) -> str:
        lines = [f"- {l}" for l in self.to_delete] + [f"+ {l}" for l in self.to_add]
        return "\n".join(lines)


_IGNORED_DIFF_LINES = re.compile(r"^(frr version|end$)")


def parse_frr_reload_test(text: str) -> ConfigDiff:
    """Parse `frr-reload.py --test --stdout` output into lines to delete/add."""
    text = text or ""
    has_sections = "Lines To Delete" in text or "Lines To Add" in text
    if "Traceback (most recent call last)" in text or " ERROR: " in text:
        raise ParseError("frr-reload --test failed: " + text.strip().splitlines()[-1][:200])
    if not has_sections:
        # frr-reload omits a section when it is empty. If it got as far as
        # reading the running config and printed nothing, there is no diff.
        if "Loading Config object from vtysh show running" in text:
            return ConfigDiff([], [])
        raise ParseError("frr-reload --test: output lacks the 'Lines To Delete/Add' sections")
    section = None
    delete: list[str] = []
    add: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if line == "Lines To Delete":
            section = delete
            continue
        if line == "Lines To Add":
            section = add
            continue
        if section is None or not line.strip() or set(line.strip()) == {"="}:
            continue
        if re.match(r"^\d{4}-\d\d-\d\d .*(INFO|WARNING|ERROR):", line):
            continue
        if _IGNORED_DIFF_LINES.match(line.strip()):
            continue
        section.append(line)
    # Changes inside a block are printed with their context ("router bgp X"
    # ... "exit"); that context is part of the change and is kept.
    return ConfigDiff(delete, add)


# --------------------------------------------------------------------------- #
# iproute2
# --------------------------------------------------------------------------- #

@dataclass
class Interface:
    name: str
    admin_up: bool
    oper_state: str
    carrier: bool
    addresses: list[str]

    @property
    def oper_up(self) -> bool:
        return self.oper_state == "UP" or (self.name == "lo" and self.admin_up)


def parse_ip_addr(text: str) -> dict[str, Interface]:
    data = _json(text, "ip -j addr show")
    if not isinstance(data, list):
        raise ParseError("ip -j addr show: expected a list")
    out = {}
    for e in data:
        if not isinstance(e, dict) or "ifname" not in e:
            raise ParseError("ip -j addr show: entry without ifname")
        flags = e.get("flags", [])
        addrs = [f"{a['local']}/{a['prefixlen']}" for a in e.get("addr_info", [])
                 if a.get("family") == "inet" and "local" in a]
        name = e["ifname"].split("@")[0]
        out[name] = Interface(name, "UP" in flags, str(e.get("operstate", "UNKNOWN")),
                              "NO-CARRIER" not in flags, addrs)
    return out


def parse_default_route(text: str) -> dict | None:
    data = _json(text, "ip -j route show default")
    if not isinstance(data, list):
        raise ParseError("ip -j route show default: expected a list")
    return data[0] if data else None


# --------------------------------------------------------------------------- #
# ping
# --------------------------------------------------------------------------- #

@dataclass
class PingSummary:
    sent: int
    received: int
    loss_ratio: float
    rtt_min_ms: float | None
    rtt_avg_ms: float | None
    rtt_max_ms: float | None
    errors: int = 0


_PING_STATS = re.compile(r"(\d+) packets transmitted, (\d+) (?:packets )?received(?:, \+(\d+) errors)?")
_PING_RTT = re.compile(r"(?:rtt|round-trip) min/avg/max(?:/mdev)? = ([\d.]+)/([\d.]+)/([\d.]+)")


def parse_ping(text: str) -> PingSummary:
    m = _PING_STATS.search(text or "")
    if not m:
        raise ParseError("ping: no statistics line (probe output incomplete)")
    sent, received = int(m.group(1)), int(m.group(2))
    if sent == 0:
        raise ParseError("ping: zero packets transmitted")
    errors = int(m.group(3) or 0)
    r = _PING_RTT.search(text)
    rmin, ravg, rmax = (float(r.group(i)) for i in (1, 2, 3)) if r else (None, None, None)
    return PingSummary(sent, received, (sent - received) / sent, rmin, ravg, rmax, errors)


_TS_REPLY = re.compile(r"^\[(\d+\.\d+)\] \d+ bytes from [\d.]+: icmp_seq=(\d+) ttl=(\d+) time=([\d.]+) ms")
_TS_MISS = re.compile(r"^\[(\d+\.\d+)\] no answer yet for icmp_seq=(\d+)")


@dataclass
class ProbeSample:
    seq: int
    ts: float          # lab-clock time the reply arrived, or when it was declared missing
    received: bool
    rtt_ms: float | None
    ttl: int | None = None


def parse_ping_timestamped(text: str) -> list[ProbeSample]:
    """Parse `ping -D -O` output into one sample per sequence number.

    A sequence first reported as "no answer yet" but answered later counts as
    received (late, not lost).
    """
    samples: dict[int, ProbeSample] = {}
    for line in (text or "").splitlines():
        m = _TS_REPLY.match(line)
        if m:
            seq = int(m.group(2))
            samples[seq] = ProbeSample(seq, float(m.group(1)), True, float(m.group(4)), int(m.group(3)))
            continue
        m = _TS_MISS.match(line)
        if m:
            seq = int(m.group(2))
            if seq not in samples:
                samples[seq] = ProbeSample(seq, float(m.group(1)), False, None)
    return [samples[k] for k in sorted(samples)]
