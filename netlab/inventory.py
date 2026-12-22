"""Load and validate the declarative YAML inventory.

Validation collects every problem it finds and raises a single InventoryError,
so a broken inventory reports all of its mistakes at once instead of one per run.
"""
from __future__ import annotations

import hashlib
import ipaddress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

SUPPORTED_PROTOCOLS = ("bgp", "ospf")
EXPORT_POLICIES = ("all", "originated")


class InventoryError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("invalid inventory:\n  - " + "\n  - ".join(errors))


@dataclass(frozen=True)
class Endpoint:
    node: str
    interface: str
    ip: ipaddress.IPv4Interface


@dataclass(frozen=True)
class Link:
    a: Endpoint
    b: Endpoint

    @property
    def subnet(self) -> ipaddress.IPv4Network:
        return self.a.ip.network

    def other(self, node: str) -> Endpoint:
        return self.b if self.a.node == node else self.a

    def end(self, node: str) -> Endpoint:
        return self.a if self.a.node == node else self.b

    def has(self, node: str) -> bool:
        return node in (self.a.node, self.b.node)


@dataclass(frozen=True)
class PrefixRange:
    prefix: ipaddress.IPv4Network
    ge: int | None = None
    le: int | None = None

    def matches(self, net: ipaddress.IPv4Network) -> bool:
        if not net.subnet_of(self.prefix):
            return False
        lo = self.ge if self.ge is not None else self.prefix.prefixlen
        hi = self.le if self.le is not None else (self.prefix.prefixlen if self.ge is None else 32)
        return lo <= net.prefixlen <= hi


@dataclass
class BgpConfig:
    asn: int
    export: str
    import_policy: str | list[PrefixRange]  # "peer-originated" or explicit ranges
    advertise: list[ipaddress.IPv4Network]
    neighbors: list[str]
    maximum_paths: int = 1


@dataclass
class OspfConfig:
    area: str
    interfaces: list[str]
    passive: list[str]


@dataclass
class Router:
    name: str
    loopback: ipaddress.IPv4Interface
    bgp: BgpConfig | None = None
    ospf: OspfConfig | None = None
    interfaces: dict[str, ipaddress.IPv4Interface] = field(default_factory=dict)

    @property
    def router_id(self) -> str:
        return str(self.loopback.ip)


@dataclass
class Host:
    name: str
    interface: str
    ip: ipaddress.IPv4Interface
    gateway: ipaddress.IPv4Address
    router: str = ""


@dataclass
class Probe:
    name: str
    source: str
    target: ipaddress.IPv4Address


@dataclass
class Inventory:
    path: Path
    name: str
    protocol: str
    mgmt_network: str
    mgmt_subnet: ipaddress.IPv4Network
    router_image: str
    host_image: str
    timers: dict[str, int]
    routers: dict[str, Router]
    hosts: dict[str, Host]
    links: list[Link]
    probes: list[Probe]
    digest: str

    @property
    def short_name(self) -> str:
        return self.name.removeprefix("netlab-")

    def container(self, node: str) -> str:
        """Containerlab names containers clab-<lab>-<node>."""
        return f"clab-{self.name}-{node}"

    def link_between(self, a: str, b: str) -> Link | None:
        for link in self.links:
            if link.has(a) and link.has(b) and a != b:
                return link
        return None

    def links_of(self, node: str) -> list[Link]:
        return [l for l in self.links if l.has(node)]

    def node_names(self) -> list[str]:
        return list(self.routers) + list(self.hosts)


# --------------------------------------------------------------------------- #
# parsing helpers
# --------------------------------------------------------------------------- #

def _iface(value: Any, where: str, errors: list[str]) -> ipaddress.IPv4Interface | None:
    try:
        text = str(value)
        if "/" not in text:
            raise ValueError("missing prefix length")
        return ipaddress.IPv4Interface(text)
    except (ValueError, TypeError) as exc:
        errors.append(f"{where}: invalid IPv4 interface address {value!r} ({exc})")
        return None


def _net(value: Any, where: str, errors: list[str]) -> ipaddress.IPv4Network | None:
    try:
        return ipaddress.IPv4Network(str(value), strict=True)
    except (ValueError, TypeError) as exc:
        errors.append(f"{where}: invalid IPv4 prefix {value!r} ({exc})")
        return None


def _req(mapping: Any, key: str, where: str, errors: list[str], kind: type | tuple = object) -> Any:
    if not isinstance(mapping, dict):
        errors.append(f"{where}: expected a mapping, got {type(mapping).__name__}")
        return None
    if key not in mapping or mapping[key] is None:
        errors.append(f"{where}: missing required field '{key}'")
        return None
    value = mapping[key]
    if kind is not object and not isinstance(value, kind):
        errors.append(f"{where}.{key}: expected {getattr(kind, '__name__', kind)}, got {type(value).__name__}")
        return None
    return value


# --------------------------------------------------------------------------- #
# loading
# --------------------------------------------------------------------------- #

def load_inventory(path: str | Path) -> Inventory:
    path = Path(path)
    try:
        raw_text = path.read_text()
    except OSError as exc:
        raise InventoryError([f"cannot read {path}: {exc}"]) from exc
    try:
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise InventoryError([f"{path}: YAML syntax error: {exc}"]) from exc
    return parse_inventory(data, path=path, raw_text=raw_text)


def parse_inventory(data: Any, path: Path | str = "<memory>", raw_text: str | None = None) -> Inventory:
    errors: list[str] = []
    if not isinstance(data, dict):
        raise InventoryError(["top level must be a mapping"])

    lab = _req(data, "lab", "lab", errors, dict) or {}
    name = _req(lab, "name", "lab", errors, str) or "invalid"
    protocol = _req(lab, "protocol", "lab", errors, str) or "invalid"
    if protocol not in SUPPORTED_PROTOCOLS and protocol != "invalid":
        errors.append(f"lab.protocol: must be one of {SUPPORTED_PROTOCOLS}, got {protocol!r}")
    mgmt = lab.get("mgmt") or {}
    mgmt_network = mgmt.get("network", f"{name}-mgmt")
    mgmt_subnet = _net(mgmt.get("ipv4_subnet", "172.30.30.0/24"), "lab.mgmt.ipv4_subnet", errors)
    images = lab.get("images") or {}
    router_image = images.get("router", "quay.io/frrouting/frr:10.2.1")
    host_image = images.get("host", "nicolaka/netshoot:v0.13")
    timers = {k: int(v) for k, v in (data.get("timers") or {}).items()}

    routers = _parse_routers(data.get("routers"), protocol, errors)
    hosts = _parse_hosts(data.get("hosts") or {}, errors)
    overlap = set(routers) & set(hosts)
    for n in sorted(overlap):
        errors.append(f"node name {n!r} is defined as both a router and a host")
    links = _parse_links(data.get("links"), set(routers) | set(hosts), errors)

    # attach link addresses to routers
    for link in links:
        for ep in (link.a, link.b):
            if ep.node in routers:
                if ep.interface in routers[ep.node].interfaces:
                    errors.append(f"{ep.node}:{ep.interface} is used by more than one link")
                routers[ep.node].interfaces[ep.interface] = ep.ip

    inv = Inventory(
        path=Path(path), name=name, protocol=protocol, mgmt_network=mgmt_network,
        mgmt_subnet=mgmt_subnet or ipaddress.IPv4Network("172.30.30.0/24"),
        router_image=router_image, host_image=host_image, timers=timers,
        routers=routers, hosts=hosts, links=links, probes=[],
        digest=hashlib.sha256((raw_text or yaml.safe_dump(data, sort_keys=True)).encode()).hexdigest()[:12],
    )
    inv.probes = _parse_probes(data.get("probes") or [], inv, errors)

    if not errors:  # semantic checks need a structurally valid inventory
        _check_addresses(inv, errors)
        _check_hosts(inv, errors)
        if protocol == "bgp":
            _check_bgp(inv, errors)
        elif protocol == "ospf":
            _check_ospf(inv, errors)
    if errors:
        raise InventoryError(errors)
    return inv


def _parse_routers(raw: Any, protocol: str, errors: list[str]) -> dict[str, Router]:
    routers: dict[str, Router] = {}
    if not isinstance(raw, dict) or not raw:
        errors.append("routers: at least one router must be defined")
        return routers
    for rname, rdata in raw.items():
        where = f"routers.{rname}"
        if not isinstance(rdata, dict):
            errors.append(f"{where}: expected a mapping")
            continue
        lo_raw = _req(rdata, "loopback", where, errors)
        lo = _iface(lo_raw, f"{where}.loopback", errors) if lo_raw is not None else None
        if lo is None:
            continue
        if lo.network.prefixlen != 32:
            errors.append(f"{where}.loopback: must be a /32, got {lo}")
        router = Router(name=rname, loopback=lo)
        if protocol == "bgp":
            router.bgp = _parse_bgp(rdata.get("bgp"), where, errors)
        elif protocol == "ospf":
            router.ospf = _parse_ospf(rdata.get("ospf"), where, errors)
        routers[rname] = router
    return routers


def _parse_bgp(raw: Any, where: str, errors: list[str]) -> BgpConfig | None:
    w = f"{where}.bgp"
    if not isinstance(raw, dict):
        errors.append(f"{w}: missing bgp section")
        return None
    asn = _req(raw, "asn", w, errors, int)
    if isinstance(asn, int) and not (1 <= asn <= 4294967295):
        errors.append(f"{w}.asn: {asn} is outside 1..4294967295")
    export = raw.get("export", "originated")
    if export not in EXPORT_POLICIES:
        errors.append(f"{w}.export: must be one of {EXPORT_POLICIES}, got {export!r}")
    imp_raw = raw.get("import", "peer-originated")
    import_policy: str | list[PrefixRange]
    if imp_raw == "peer-originated":
        import_policy = "peer-originated"
    elif isinstance(imp_raw, list):
        import_policy = []
        for i, item in enumerate(imp_raw):
            if not isinstance(item, dict) or "prefix" not in item:
                errors.append(f"{w}.import[{i}]: expected {{prefix: ..., ge/le: ...}}")
                continue
            net = _net(item["prefix"], f"{w}.import[{i}].prefix", errors)
            ge, le = item.get("ge"), item.get("le")
            if net is not None:
                for label, val in (("ge", ge), ("le", le)):
                    if val is not None and not (net.prefixlen <= int(val) <= 32):
                        errors.append(f"{w}.import[{i}].{label}: {val} must be between {net.prefixlen} and 32")
                import_policy.append(PrefixRange(net, ge, le))
    else:
        errors.append(f"{w}.import: must be 'peer-originated' or a list of prefix ranges")
        import_policy = "peer-originated"
    advertise = []
    for i, p in enumerate(raw.get("advertise") or []):
        net = _net(p, f"{w}.advertise[{i}]", errors)
        if net is not None:
            advertise.append(net)
    neighbors = raw.get("neighbors")
    if not isinstance(neighbors, list) or not neighbors:
        errors.append(f"{w}.neighbors: at least one neighbor must be listed")
        neighbors = []
    if len(set(neighbors)) != len(neighbors):
        errors.append(f"{w}.neighbors: duplicate neighbor entries {neighbors}")
    mp = int(raw.get("maximum_paths", 1))
    if not 1 <= mp <= 64:
        errors.append(f"{w}.maximum_paths: must be 1..64")
    if asn is None:
        return None
    return BgpConfig(asn=asn, export=export, import_policy=import_policy, advertise=advertise,
                     neighbors=[str(n) for n in neighbors], maximum_paths=mp)


def _parse_ospf(raw: Any, where: str, errors: list[str]) -> OspfConfig | None:
    w = f"{where}.ospf"
    if not isinstance(raw, dict):
        errors.append(f"{w}: missing ospf section")
        return None
    area = str(raw.get("area", "0.0.0.0"))
    try:
        ipaddress.IPv4Address(area)
    except ValueError:
        errors.append(f"{w}.area: must be dotted-quad, got {area!r}")
    ifs = raw.get("interfaces") or []
    passive = raw.get("passive") or []
    if not ifs:
        errors.append(f"{w}.interfaces: at least one OSPF interface is required")
    return OspfConfig(area=area, interfaces=list(ifs), passive=list(passive))


def _parse_hosts(raw: Any, errors: list[str]) -> dict[str, Host]:
    hosts: dict[str, Host] = {}
    if not isinstance(raw, dict):
        errors.append("hosts: expected a mapping")
        return hosts
    for hname, hdata in raw.items():
        where = f"hosts.{hname}"
        ip_raw = _req(hdata, "ip", where, errors)
        gw_raw = _req(hdata, "gateway", where, errors) if isinstance(hdata, dict) else None
        ip = _iface(ip_raw, f"{where}.ip", errors) if ip_raw is not None else None
        if ip is None or gw_raw is None:
            continue
        try:
            gw = ipaddress.IPv4Address(str(gw_raw))
        except ValueError:
            errors.append(f"{where}.gateway: invalid address {gw_raw!r}")
            continue
        hosts[hname] = Host(name=hname, interface=str(hdata.get("interface", "eth1")), ip=ip, gateway=gw)
    return hosts


def _parse_links(raw: Any, nodes: set[str], errors: list[str]) -> list[Link]:
    links: list[Link] = []
    if not isinstance(raw, list) or not raw:
        errors.append("links: at least one link must be defined")
        return links
    for i, ldata in enumerate(raw):
        where = f"links[{i}]"
        eps = []
        for side in ("a", "b"):
            ep = _req(ldata, side, where, errors, dict)
            if ep is None:
                continue
            node = _req(ep, "node", f"{where}.{side}", errors, str)
            intf = _req(ep, "interface", f"{where}.{side}", errors, str)
            ip = _iface(ep.get("ip"), f"{where}.{side}.ip", errors) if "ip" in ep else None
            if "ip" not in ep:
                errors.append(f"{where}.{side}: missing required field 'ip'")
            if node is not None and node not in nodes:
                errors.append(f"{where}.{side}.node: unknown node {node!r}")
            if node and intf and ip:
                eps.append(Endpoint(node, intf, ip))
        if len(eps) != 2:
            continue
        a, b = eps
        if a.node == b.node:
            errors.append(f"{where}: link connects {a.node} to itself")
            continue
        if a.ip.network != b.ip.network:
            errors.append(f"{where}: endpoints {a.node} {a.ip} and {b.node} {b.ip} are not in the same subnet")
            continue
        net = a.ip.network
        for ep in (a, b):
            if net.prefixlen < 31 and ep.ip.ip in (net.network_address, net.broadcast_address):
                errors.append(f"{where}: {ep.node} uses the network/broadcast address {ep.ip.ip} of {net}")
        links.append(Link(a, b))
    return links


def _parse_probes(raw: Any, inv: Inventory, errors: list[str]) -> list[Probe]:
    probes: list[Probe] = []
    host_ips = {h.ip.ip for h in inv.hosts.values()}
    for i, p in enumerate(raw):
        where = f"probes[{i}]"
        if not isinstance(p, dict):
            errors.append(f"{where}: expected a mapping")
            continue
        src = p.get("source")
        if src not in inv.hosts:
            errors.append(f"{where}.source: {src!r} is not a defined host")
            continue
        try:
            target = ipaddress.IPv4Address(str(p.get("target")))
        except ValueError:
            errors.append(f"{where}.target: invalid address {p.get('target')!r}")
            continue
        if target not in host_ips:
            errors.append(f"{where}.target: {target} is not the address of any defined host")
        probes.append(Probe(name=str(p.get("name", f"{src}-to-{target}")), source=src, target=target))
    return probes


# --------------------------------------------------------------------------- #
# semantic checks
# --------------------------------------------------------------------------- #

def _check_addresses(inv: Inventory, errors: list[str]) -> None:
    # Duplicate addresses. A host's address appears both under hosts: and on
    # its link endpoint, so key on (address) and allow the same node twice.
    owners: dict[ipaddress.IPv4Address, set[str]] = {}
    sources: list[tuple[str, ipaddress.IPv4Interface]] = []
    for r in inv.routers.values():
        sources.append((f"{r.name}:lo", r.loopback))
    for link in inv.links:
        for ep in (link.a, link.b):
            sources.append((f"{ep.node}:{ep.interface}", ep.ip))
    for owner, ip in sources:
        owners.setdefault(ip.ip, set()).add(owner)
    for ip, who in sorted(owners.items()):
        if len(who) > 1:
            errors.append(f"duplicate address {ip} assigned to {', '.join(sorted(who))}")

    # Overlapping subnets: every link and loopback must be disjoint.
    nets: list[tuple[str, ipaddress.IPv4Network]] = []
    for i, link in enumerate(inv.links):
        nets.append((f"link {link.a.node}-{link.b.node}", link.subnet))
    for r in inv.routers.values():
        nets.append((f"{r.name} loopback", r.loopback.network))
    nets.append(("management subnet", inv.mgmt_subnet))
    for i in range(len(nets)):
        for j in range(i + 1, len(nets)):
            (na, a), (nb, b) = nets[i], nets[j]
            if a.overlaps(b):
                errors.append(f"overlapping subnets: {na} {a} and {nb} {b}")


def _check_hosts(inv: Inventory, errors: list[str]) -> None:
    for h in inv.hosts.values():
        links = inv.links_of(h.name)
        if len(links) != 1:
            errors.append(f"host {h.name} must have exactly one link, found {len(links)}")
            continue
        link = links[0]
        mine, other = link.end(h.name), link.other(h.name)
        if other.node not in inv.routers:
            errors.append(f"host {h.name} must connect to a router, not {other.node}")
            continue
        if mine.ip != h.ip or mine.interface != h.interface:
            errors.append(f"host {h.name}: hosts entry {h.interface} {h.ip} does not match link endpoint {mine.interface} {mine.ip}")
        if h.gateway != other.ip.ip:
            errors.append(f"host {h.name}: gateway {h.gateway} is not the attached router address {other.ip.ip}")
        h.router = other.node


def _connected_nets(r: Router) -> set[ipaddress.IPv4Network]:
    return {r.loopback.network} | {i.network for i in r.interfaces.values()}


def _check_bgp(inv: Inventory, errors: list[str]) -> None:
    for r in inv.routers.values():
        if r.bgp is None:
            continue
        for peer in r.bgp.neighbors:
            where = f"routers.{r.name}.bgp.neighbors"
            if peer not in inv.routers:
                errors.append(f"{where}: peer {peer!r} is not a defined router")
                continue
            p = inv.routers[peer]
            if inv.link_between(r.name, peer) is None:
                errors.append(f"{where}: no direct link between {r.name} and {peer}")
            if p.bgp is None or r.name not in p.bgp.neighbors:
                errors.append(f"missing peer definition: {r.name} lists {peer} as a neighbor but {peer} does not list {r.name}")
            if p.bgp is not None and p.bgp.asn == r.bgp.asn:
                errors.append(f"{r.name} and {peer} share ASN {r.bgp.asn}; this lab models eBGP only")
        connected = _connected_nets(r)
        for net in r.bgp.advertise:
            if net not in connected:
                errors.append(f"routers.{r.name}.bgp.advertise: {net} is not a connected network on {r.name}, so it would never be originated")


def _check_ospf(inv: Inventory, errors: list[str]) -> None:
    for r in inv.routers.values():
        if r.ospf is None:
            continue
        for intf in r.ospf.interfaces + r.ospf.passive:
            if intf != "lo" and intf not in r.interfaces:
                errors.append(f"routers.{r.name}.ospf: interface {intf} has no link/address")
        for intf in r.ospf.interfaces:
            link = next((l for l in inv.links_of(r.name) if l.end(r.name).interface == intf), None)
            if link is None:
                continue
            other = link.other(r.name)
            peer = inv.routers.get(other.node)
            if peer is None or peer.ospf is None or other.interface not in peer.ospf.interfaces:
                errors.append(f"missing peer definition: {r.name}:{intf} runs OSPF but {other.node}:{other.interface} does not")
