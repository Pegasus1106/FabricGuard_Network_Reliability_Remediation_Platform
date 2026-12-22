"""Derive the expected operational state from the inventory.

For BGP this runs a small path-vector simulation that applies the same
import/export policies the generated configs apply, including AS-path loop
prevention and multipath limits. The result is the list of routes each router
should install, with the expected AS path and ECMP width. Validation then
compares this intent with what FRR reports.
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass

from .inventory import Inventory, PrefixRange


@dataclass(frozen=True)
class ExpectedSession:
    node: str
    peer: str
    peer_ip: str
    local_ip: str
    local_interface: str
    remote_asn: int


@dataclass(frozen=True)
class ExpectedRoute:
    node: str
    prefix: str
    protocol: str
    nexthops: int
    as_path: tuple[int, ...] = ()
    via: tuple[str, ...] = ()  # neighbor names providing best paths


@dataclass(frozen=True)
class ExpectedAdjacency:
    node: str
    peer: str
    peer_router_id: str
    interface: str


@dataclass(frozen=True)
class ExpectedInterface:
    node: str
    interface: str
    ip: str


def expected_sessions(inv: Inventory) -> list[ExpectedSession]:
    out = []
    for r in inv.routers.values():
        if not r.bgp:
            continue
        for peer in r.bgp.neighbors:
            link = inv.link_between(r.name, peer)
            mine, theirs = link.end(r.name), link.other(r.name)
            out.append(ExpectedSession(r.name, peer, str(theirs.ip.ip), str(mine.ip.ip), mine.interface,
                                       inv.routers[peer].bgp.asn))
    return out


def expected_interfaces(inv: Inventory) -> list[ExpectedInterface]:
    out = []
    for r in inv.routers.values():
        for intf, ip in sorted(r.interfaces.items()):
            out.append(ExpectedInterface(r.name, intf, str(ip)))
    return out


def import_allows(inv: Inventory, receiver: str, sender: str, prefix: ipaddress.IPv4Network) -> bool:
    policy = inv.routers[receiver].bgp.import_policy
    if policy == "peer-originated":
        return prefix in inv.routers[sender].bgp.advertise
    return any(rng.matches(prefix) for rng in policy if isinstance(rng, PrefixRange))


def simulate_bgp(inv: Inventory) -> dict[str, dict[str, tuple[tuple[int, ...], list[str]]]]:
    """Return {router: {prefix: (best_as_path, [neighbors with equal best path])}}.

    Locally originated prefixes are stored with an empty AS path and no neighbors.
    """
    routers = {n: r for n, r in inv.routers.items() if r.bgp}
    # adj_in[receiver][sender][prefix] = as_path as received
    best: dict[str, dict[str, tuple[tuple[int, ...], list[str]]]] = {
        n: {str(p): ((), []) for p in r.bgp.advertise} for n, r in routers.items()
    }
    for _ in range(4 * len(routers) + 4):
        adj_in: dict[str, dict[str, dict[str, tuple[int, ...]]]] = {n: {} for n in routers}
        for sender, s in routers.items():
            for receiver in s.bgp.neighbors:
                rcv = routers[receiver]
                for prefix, (path, _) in best[sender].items():
                    if s.bgp.export == "originated" and path != ():
                        continue
                    out_path = (s.bgp.asn,) + path
                    if rcv.bgp.asn in out_path:  # eBGP loop prevention
                        continue
                    if not import_allows(inv, receiver, sender, ipaddress.IPv4Network(prefix)):
                        continue
                    adj_in[receiver].setdefault(sender, {})[prefix] = out_path
        new_best: dict[str, dict[str, tuple[tuple[int, ...], list[str]]]] = {}
        for n, r in routers.items():
            table = {str(p): ((), []) for p in r.bgp.advertise}
            candidates: dict[str, list[tuple[tuple[int, ...], str]]] = {}
            for sender, prefixes in adj_in[n].items():
                for prefix, path in prefixes.items():
                    if prefix in table:
                        continue  # local origination wins
                    candidates.setdefault(prefix, []).append((path, sender))
            for prefix, cands in candidates.items():
                shortest = min(len(p) for p, _ in cands)
                tied = sorted(c for c in cands if len(c[0]) == shortest)
                # FRR multipath requires identical AS paths unless multipath-relax is set.
                first_path = tied[0][0]
                same = [s for p, s in tied if p == first_path]
                table[prefix] = (first_path, same[: r.bgp.maximum_paths])
            new_best[n] = table
        if new_best == best:
            break
        best = new_best
    return best


def expected_routes(inv: Inventory) -> list[ExpectedRoute]:
    out: list[ExpectedRoute] = []
    if inv.protocol == "bgp":
        for node, table in sorted(simulate_bgp(inv).items()):
            for prefix, (path, via) in sorted(table.items()):
                if not path:
                    continue  # locally originated; appears as connected
                out.append(ExpectedRoute(node, prefix, "bgp", len(via), path, tuple(via)))
    elif inv.protocol == "ospf":
        out = _ospf_routes(inv)
    return out


def _ospf_graph(inv: Inventory) -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {n: set() for n, r in inv.routers.items() if r.ospf}
    for a in expected_adjacencies(inv):
        graph[a.node].add(a.peer)
    return graph


def _hops(graph: dict[str, set[str]], src: str) -> dict[str, int]:
    dist, frontier = {src: 0}, [src]
    while frontier:
        nxt = []
        for n in frontier:
            for m in sorted(graph[n]):
                if m not in dist:
                    dist[m] = dist[n] + 1
                    nxt.append(m)
        frontier = nxt
    return dist


def _ospf_routes(inv: Inventory) -> list[ExpectedRoute]:
    """Shortest paths with uniform interface cost (every interface in the lab
    has the same speed, so FRR assigns the same cost to each). Equal-cost
    first hops become the expected ECMP set."""
    graph = _ospf_graph(inv)
    dist = {n: _hops(graph, n) for n in graph}
    origins: dict[str, set[str]] = {}
    for name, o in inv.routers.items():
        if not o.ospf:
            continue
        for intf in o.ospf.interfaces + o.ospf.passive:
            net = str(o.loopback.network) if intf == "lo" else str(o.interfaces[intf].network)
            origins.setdefault(net, set()).add(name)
    out = []
    for node in sorted(graph):
        for prefix, srcs in sorted(origins.items()):
            if node in srcs:
                continue  # connected
            reachable = [o for o in srcs if o in dist[node]]
            if not reachable:
                continue
            best = min(dist[node][o] for o in reachable)
            via = sorted({nb for o in reachable if dist[node][o] == best
                          for nb in graph[node] if o in dist[nb] and dist[nb][o] == best - 1})
            out.append(ExpectedRoute(node, prefix, "ospf", len(via), (), tuple(via)))
    return out


def expected_adjacencies(inv: Inventory) -> list[ExpectedAdjacency]:
    out = []
    for r in inv.routers.values():
        if not r.ospf:
            continue
        for intf in r.ospf.interfaces:
            link = next(l for l in inv.links_of(r.name) if l.end(r.name).interface == intf)
            peer = link.other(r.name).node
            out.append(ExpectedAdjacency(r.name, peer, inv.routers[peer].router_id, intf))
    return out
