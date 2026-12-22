import copy
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


@pytest.fixture
def bgp_data() -> dict:
    return yaml.safe_load((ROOT / "inventory/bgp.yml").read_text())


@pytest.fixture
def ospf_data() -> dict:
    return yaml.safe_load((ROOT / "inventory/ospf.yml").read_text())


@pytest.fixture
def bgp_inv(bgp_data):
    from netlab.inventory import parse_inventory
    return parse_inventory(copy.deepcopy(bgp_data), path=ROOT / "inventory/bgp.yml")


@pytest.fixture
def ospf_inv(ospf_data):
    from netlab.inventory import parse_inventory
    return parse_inventory(copy.deepcopy(ospf_data), path=ROOT / "inventory/ospf.yml")


# --------------------------------------------------------------------------- #
# Synthetic but FRR-shaped router output for a healthy BGP lab, derived from
# the inventory, so check/remediation tests do not need a running lab.
# --------------------------------------------------------------------------- #

def bgp_summary_json(inv, node, down_peers=()):
    from netlab import intent
    peers = {}
    for s in intent.expected_sessions(inv):
        if s.node != node:
            continue
        state = "Active" if s.peer in down_peers else "Established"
        peers[s.peer_ip] = {"remoteAs": s.remote_asn, "state": state, "pfxRcd": 3, "pfxSnt": 2,
                            "peerUptimeMsec": 1000, "hostname": s.peer}
    return json.dumps({"ipv4Unicast": {"routerId": inv.routers[node].router_id, "peers": peers}})


def route_json(inv, node, drop=(), single_path=()):
    from netlab import intent
    out = {}
    for e in intent.expected_routes(inv):
        if e.node != node or e.prefix in drop:
            continue
        via = e.via[:1] if e.prefix in single_path else e.via
        hops = []
        for v in via:
            link = inv.link_between(node, v)
            hops.append({"ip": str(link.other(node).ip.ip), "interfaceName": link.end(node).interface,
                         "active": True, "fib": True})
        out[e.prefix] = [{"prefix": e.prefix, "protocol": e.protocol, "selected": True, "installed": True,
                          "nexthops": hops}]
    return json.dumps(out)


def addr_json(inv, node, admin_down=()):
    entries = [{"ifname": "lo", "flags": ["LOOPBACK", "UP", "LOWER_UP"], "operstate": "UNKNOWN",
                "addr_info": [{"family": "inet", "local": "127.0.0.1", "prefixlen": 8}]}]
    ifaces = inv.routers[node].interfaces if node in inv.routers else {inv.hosts[node].interface: inv.hosts[node].ip}
    for name, ip in sorted(ifaces.items()):
        down = name in admin_down
        entries.append({"ifname": name, "flags": ["BROADCAST", "MULTICAST"] if down else ["BROADCAST", "UP", "LOWER_UP"],
                        "operstate": "DOWN" if down else "UP",
                        "addr_info": [{"family": "inet", "local": str(ip.ip), "prefixlen": ip.network.prefixlen}]})
    return json.dumps(entries)


def router_output(inv, node, daemons=None, bgp=None, route=None, addr=None, truncate_after=None):
    daemons = daemons or {"zebra": 1, "mgmtd": 1, "staticd": 1, "bgpd": 1}
    parts = [("ts", "1797923000.000000"),
             ("daemons", "\n".join(f"{d} {v}" for d, v in daemons.items())),
             ("bgp", bgp if bgp is not None else bgp_summary_json(inv, node)),
             ("route", route if route is not None else route_json(inv, node)),
             ("addr", addr if addr is not None else addr_json(inv, node)),
             ("end", "")]
    text = ""
    for name, body in parts:
        if truncate_after is not None and name == truncate_after:
            break
        text += f"@@{name}\n{body}\n"
    return text


def host_output(inv, node, gateway=None, dev=None):
    h = inv.hosts[node]
    default = [{"dst": "default", "gateway": gateway or str(h.gateway), "dev": dev or h.interface}]
    return f"@@ts\n1797923000.0\n@@default\n{json.dumps(default)}\n@@addr\n{addr_json(inv, node)}\n@@end\n"


PING_OK = "10 packets transmitted, 10 received, 0% packet loss, time 1800ms\nrtt min/avg/max/mdev = 0.1/0.15/0.2/0.02 ms\n"


def healthy_snapshot(inv, **overrides):
    """Build a Snapshot by parsing synthetic output; overrides map node -> router_output kwargs."""
    from netlab.collect import ProbeResult, Snapshot, parse_host_output, parse_router_output
    from netlab.parsers import parse_ping
    nodes = {}
    for r in inv.routers:
        nodes[r] = parse_router_output(r, inv.protocol, router_output(inv, r, **overrides.get(r, {})))
    for h in inv.hosts:
        nodes[h] = parse_host_output(h, host_output(inv, h, **overrides.get(h, {})))
    probes = {p.name: ProbeResult(p.name, p.source, str(p.target), True, parse_ping(overrides.get("ping", PING_OK)))
              for p in inv.probes}
    return Snapshot(inv.name, 0.0, 0.0, nodes, probes)
