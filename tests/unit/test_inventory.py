import copy

import pytest

from netlab.inventory import InventoryError, load_inventory, parse_inventory
from tests.conftest import ROOT


def errors_of(data) -> list[str]:
    with pytest.raises(InventoryError) as exc:
        parse_inventory(data)
    return exc.value.errors


def test_shipped_inventories_are_valid():
    bgp = load_inventory(ROOT / "inventory/bgp.yml")
    ospf = load_inventory(ROOT / "inventory/ospf.yml")
    assert set(bgp.routers) == {"spine1", "spine2", "leaf1", "leaf2"}
    assert bgp.hosts["host1"].router == "leaf1"
    assert len(ospf.routers) == 3


def test_duplicate_address_rejected(bgp_data):
    bgp_data["links"][1]["a"]["ip"] = "10.0.0.0/31"  # same as spine1-leaf1 a-side
    errs = errors_of(bgp_data)
    assert any("duplicate address 10.0.0.0" in e for e in errs) or any("not in the same subnet" in e for e in errs)


def test_duplicate_loopback_rejected(bgp_data):
    bgp_data["routers"]["spine2"]["loopback"] = "10.255.0.1/32"
    bgp_data["routers"]["spine2"]["bgp"]["advertise"] = ["10.255.0.1/32"]
    errs = errors_of(bgp_data)
    assert any("duplicate address 10.255.0.1" in e for e in errs)


def test_overlapping_subnets_rejected(bgp_data):
    # make spine1-leaf2 a /30 that contains the spine1-leaf1 /31
    bgp_data["links"][1]["a"]["ip"] = "10.0.0.1/30"
    bgp_data["links"][1]["b"]["ip"] = "10.0.0.2/30"
    errs = errors_of(bgp_data)
    assert any("overlapping subnets" in e for e in errs)


def test_management_overlap_rejected(bgp_data):
    bgp_data["lab"]["mgmt"]["ipv4_subnet"] = "10.10.0.0/16"
    errs = errors_of(bgp_data)
    assert any("management subnet" in e for e in errs)


def test_missing_peer_definition_rejected(bgp_data):
    bgp_data["routers"]["spine2"]["bgp"]["neighbors"] = ["leaf1"]  # leaf2 still lists spine2
    errs = errors_of(bgp_data)
    assert any("missing peer definition: leaf2 lists spine2" in e for e in errs)


def test_unknown_peer_rejected(bgp_data):
    bgp_data["routers"]["leaf1"]["bgp"]["neighbors"].append("spine9")
    errs = errors_of(bgp_data)
    assert any("'spine9' is not a defined router" in e for e in errs)


def test_peer_without_link_rejected(bgp_data):
    bgp_data["routers"]["leaf1"]["bgp"]["neighbors"].append("leaf2")
    bgp_data["routers"]["leaf2"]["bgp"]["neighbors"].append("leaf1")
    errs = errors_of(bgp_data)
    assert any("no direct link between leaf1 and leaf2" in e for e in errs)


def test_ibgp_rejected(bgp_data):
    bgp_data["routers"]["leaf1"]["bgp"]["asn"] = 65000
    errs = errors_of(bgp_data)
    assert any("eBGP only" in e for e in errs)


def test_unoriginatable_advertisement_rejected(bgp_data):
    bgp_data["routers"]["leaf1"]["bgp"]["advertise"].append("192.0.2.0/24")
    errs = errors_of(bgp_data)
    assert any("192.0.2.0/24 is not a connected network" in e for e in errs)


def test_wrong_gateway_rejected(bgp_data):
    bgp_data["hosts"]["host1"]["gateway"] = "10.10.1.254"
    errs = errors_of(bgp_data)
    assert any("gateway 10.10.1.254 is not the attached router address" in e for e in errs)


def test_link_endpoints_in_different_subnets(bgp_data):
    bgp_data["links"][0]["b"]["ip"] = "10.0.9.1/31"
    errs = errors_of(bgp_data)
    assert any("not in the same subnet" in e for e in errs)


def test_interface_reused(bgp_data):
    bgp_data["links"][2]["b"]["interface"] = "eth1"  # leaf1 eth1 already used
    errs = errors_of(bgp_data)
    assert any("leaf1:eth1 is used by more than one link" in e for e in errs)


@pytest.mark.parametrize("mutate,needle", [
    (lambda d: d.pop("lab"), "missing required field 'lab'"),
    (lambda d: d["lab"].update(protocol="rip"), "lab.protocol"),
    (lambda d: d["routers"]["leaf1"].pop("loopback"), "routers.leaf1: missing required field 'loopback'"),
    (lambda d: d["routers"]["leaf1"].update(loopback="10.255.1.1"), "invalid IPv4 interface address"),
    (lambda d: d["routers"]["leaf1"].update(loopback="10.255.1.0/24"), "must be a /32"),
    (lambda d: d["routers"]["leaf1"]["bgp"].update(asn="sixty-five"), "asn: expected int"),
    (lambda d: d["routers"]["leaf1"]["bgp"].update(asn=0), "outside 1..4294967295"),
    (lambda d: d["routers"]["leaf1"]["bgp"].update(export="some"), "export: must be one of"),
    (lambda d: d["routers"]["leaf1"]["bgp"].update(neighbors=[]), "at least one neighbor"),
    (lambda d: d["links"][0].pop("b"), "missing required field 'b'"),
    (lambda d: d["links"][0]["a"].update(node="ghost"), "unknown node 'ghost'"),
    (lambda d: d["links"][0]["a"].update(ip="999.0.0.1/31"), "invalid IPv4 interface address"),
    (lambda d: d["hosts"]["host1"].pop("gateway"), "missing required field 'gateway'"),
    (lambda d: d["probes"].append({"source": "nobody", "target": "10.10.2.10"}), "is not a defined host"),
    (lambda d: d["probes"].append({"source": "host1", "target": "10.99.0.1"}), "not the address of any defined host"),
])
def test_malformed_inventory(bgp_data, mutate, needle):
    data = copy.deepcopy(bgp_data)
    mutate(data)
    errs = errors_of(data)
    assert any(needle in e for e in errs), errs


def test_all_errors_reported_together(bgp_data):
    bgp_data["routers"]["spine2"]["loopback"] = "10.255.0.1/32"
    bgp_data["hosts"]["host1"]["gateway"] = "10.10.1.254"
    errs = errors_of(bgp_data)
    assert len(errs) >= 2


def test_yaml_syntax_error(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text("lab: {name: x\nrouters: [")
    with pytest.raises(InventoryError) as exc:
        load_inventory(p)
    assert "YAML syntax error" in exc.value.errors[0]


def test_non_mapping_top_level():
    with pytest.raises(InventoryError):
        parse_inventory(["not", "a", "mapping"])


def test_ospf_missing_peer_interface(ospf_data):
    ospf_data["routers"]["r2"]["ospf"]["interfaces"] = ["eth1"]  # r1:eth1 -> r2:eth2 now one-sided
    errs = errors_of(ospf_data)
    assert any("missing peer definition: r1:eth1 runs OSPF but r2:eth2 does not" in e for e in errs)
