import yaml

from netlab import intent, render
from netlab.inventory import load_inventory
from tests.conftest import ROOT


def test_render_is_deterministic(bgp_inv):
    assert render.render_all(bgp_inv) == render.render_all(bgp_inv)


def test_committed_generated_files_match_inventory():
    for f in ("inventory/bgp.yml", "inventory/ospf.yml"):
        inv = load_inventory(ROOT / f)
        assert render.file_drift(inv) == [], f"{f}: run `make generate`"


def test_write_lab_is_idempotent(bgp_inv, tmp_path):
    first = render.write_lab(bgp_inv, tmp_path)
    second = render.write_lab(bgp_inv, tmp_path)
    assert all(w.changed for w in first)
    assert not any(w.changed for w in second)


def test_file_drift_detects_hand_edit(bgp_inv, tmp_path):
    render.write_lab(bgp_inv, tmp_path)
    p = tmp_path / "configs/leaf1/frr.conf"
    p.write_text(p.read_text().replace("10.10.1.0/24", "10.10.9.0/24"))
    drift = render.file_drift(bgp_inv, tmp_path)
    assert drift == [{"file": "configs/leaf1/frr.conf", "problem": "differs from inventory render"}]


def test_leaf_config_contents(bgp_inv):
    conf = render.render_router(bgp_inv, bgp_inv.routers["leaf1"])
    assert "router bgp 65101" in conf
    assert " bgp router-id 10.255.1.1" in conf
    assert " neighbor 10.0.0.0 remote-as 65000" in conf
    assert " neighbor 10.0.0.4 remote-as 65000" in conf
    assert "  network 10.10.1.0/24" in conf
    assert "ip prefix-list PL-ORIGINATED seq 10 permit 10.10.1.0/24" in conf
    assert "ip prefix-list PL-IMPORT seq 10 permit 10.10.0.0/16 le 24" in conf
    assert "  maximum-paths 2" in conf
    assert "interface eth1\n description to spine1:eth1\n ip address 10.0.0.1/31" in conf
    # canonical form: datacenter defaults are not repeated
    assert "timers bgp 3 9" not in conf


def test_non_default_timers_are_rendered(bgp_data):
    from netlab.inventory import parse_inventory
    bgp_data["timers"]["bgp_holdtime"] = 30
    inv = parse_inventory(bgp_data)
    assert " timers bgp 3 30" in render.render_router(inv, inv.routers["leaf1"])


def test_spine_filters_per_peer(bgp_inv):
    conf = render.render_router(bgp_inv, bgp_inv.routers["spine1"])
    assert "ip prefix-list PL-FROM-LEAF1 seq 10 permit 10.10.1.0/24" in conf
    assert "ip prefix-list PL-FROM-LEAF2 seq 10 permit 10.10.2.0/24" in conf
    assert "  neighbor 10.0.0.1 route-map RM-IN-LEAF1 in" in conf
    assert "route-map RM-OUT permit 10\nexit" in conf  # export all


def test_topology_is_valid_yaml(bgp_inv):
    topo = yaml.safe_load(render.render_all(bgp_inv)["topology.clab.yml"])
    assert topo["name"] == "netlab-bgp"
    assert len(topo["topology"]["links"]) == 6
    host1 = topo["topology"]["nodes"]["host1"]
    assert "ip route replace default via 10.10.1.1 dev eth1" in host1["exec"]


def test_ospf_config_contents(ospf_inv):
    conf = render.render_router(ospf_inv, ospf_inv.routers["r1"])
    assert "interface eth1\n description to r2:eth2\n ip address 10.1.0.0/31\n ip ospf area 0.0.0.0\n ip ospf network point-to-point" in conf
    assert "interface eth3\n description to pc1:eth1\n ip address 10.20.1.1/24\n ip ospf area 0.0.0.0\n ip ospf passive" in conf


def test_expected_sessions(bgp_inv):
    sessions = intent.expected_sessions(bgp_inv)
    assert len(sessions) == 8  # 4 eBGP sessions, seen from both ends
    assert len({frozenset((s.node, s.peer)) for s in sessions}) == 4


def test_bgp_simulation_paths_and_ecmp(bgp_inv):
    routes = {(e.node, e.prefix): e for e in intent.expected_routes(bgp_inv)}
    r = routes[("leaf1", "10.10.2.0/24")]
    assert r.as_path == (65000, 65102) and r.nexthops == 2 and r.via == ("spine1", "spine2")
    assert routes[("spine1", "10.10.1.0/24")].as_path == (65101,)
    # AS-path loop prevention: spine1 never learns spine2's loopback (both AS 65000)
    assert ("spine1", "10.255.0.2/32") not in routes
    # leaves never transit: spine1 cannot learn anything via a leaf except that leaf's prefixes
    assert {p for (n, p) in routes if n == "spine1"} == {"10.10.1.0/24", "10.10.2.0/24", "10.255.1.1/32", "10.255.1.2/32"}
    # a leaf never has a BGP route for its own prefix
    assert ("leaf1", "10.10.1.0/24") not in routes


def test_simulation_honours_import_filter(bgp_data):
    from netlab.inventory import parse_inventory
    bgp_data["routers"]["leaf1"]["bgp"]["import"] = [{"prefix": "10.255.0.0/16", "le": 32}]
    inv = parse_inventory(bgp_data)
    prefixes = {e.prefix for e in intent.expected_routes(inv) if e.node == "leaf1"}
    assert "10.10.2.0/24" not in prefixes


def test_ospf_shortest_paths(ospf_inv):
    routes = {(e.node, e.prefix): e for e in intent.expected_routes(ospf_inv)}
    assert routes[("r1", "10.20.2.0/24")].via == ("r2",)
    # the opposite transit link in a 3-ring is reachable two ways at equal cost
    assert routes[("r1", "10.1.0.2/31")].nexthops == 2
