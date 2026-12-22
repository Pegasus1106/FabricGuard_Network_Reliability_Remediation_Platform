from netlab import checks as chk
from netlab.collect import NodeState
from netlab.diagnose import diagnose
from tests.conftest import addr_json, bgp_summary_json, healthy_snapshot, route_json


def failing(results):
    return {r.id for r in results if r.status == chk.FAIL}


def test_healthy_snapshot_passes(bgp_inv):
    res = chk.run_checks(bgp_inv, healthy_snapshot(bgp_inv))
    assert chk.healthy(res), [r.id for r in res if r.status != chk.PASS]
    assert sum(1 for r in res if r.category == "bgp_session") == 8


def test_session_down_detected(bgp_inv):
    snap = healthy_snapshot(bgp_inv, leaf1={"bgp": bgp_summary_json(bgp_inv, "leaf1", down_peers=("spine1",))})
    assert "bgp_session:leaf1:spine1(10.0.0.0)" in failing(chk.run_checks(bgp_inv, snap))


def test_missing_route_and_lost_ecmp(bgp_inv):
    snap = healthy_snapshot(bgp_inv, leaf1={"route": route_json(bgp_inv, "leaf1", single_path=("10.10.2.0/24",))},
                            leaf2={"route": route_json(bgp_inv, "leaf2", drop=("10.10.1.0/24",))})
    f = failing(chk.run_checks(bgp_inv, snap))
    assert "route_ecmp:leaf1:10.10.2.0/24" in f and "route:leaf1:10.10.2.0/24" not in f
    assert "route:leaf2:10.10.1.0/24" in f


def test_wrong_next_hop_detected(bgp_inv):
    # one next hop, but pointing at the wrong spine for a single-path route
    import json
    routes = json.loads(route_json(bgp_inv, "leaf1"))
    routes["10.255.0.1/32"][0]["nexthops"][0]["ip"] = "10.0.0.4"
    snap = healthy_snapshot(bgp_inv, leaf1={"route": json.dumps(routes)})
    assert "route_ecmp:leaf1:10.255.0.1/32" in failing(chk.run_checks(bgp_inv, snap))


def test_unexpected_peer_detected(bgp_inv):
    import json
    data = json.loads(bgp_summary_json(bgp_inv, "leaf1"))
    data["ipv4Unicast"]["peers"]["10.0.0.99"] = {"remoteAs": 65999, "state": "Active"}
    snap = healthy_snapshot(bgp_inv, leaf1={"bgp": json.dumps(data)})
    assert "bgp_unexpected_peer:leaf1:10.0.0.99" in failing(chk.run_checks(bgp_inv, snap))


def test_remote_asn_mismatch(bgp_inv):
    import json
    data = json.loads(bgp_summary_json(bgp_inv, "leaf1"))
    data["ipv4Unicast"]["peers"]["10.0.0.0"]["remoteAs"] = 65001
    snap = healthy_snapshot(bgp_inv, leaf1={"bgp": json.dumps(data)})
    res = {r.id: r for r in chk.run_checks(bgp_inv, snap)}
    assert res["bgp_session:leaf1:spine1(10.0.0.0)"].detail == "remote ASN mismatch"


def test_interface_admin_down(bgp_inv):
    snap = healthy_snapshot(bgp_inv, leaf1={"addr": addr_json(bgp_inv, "leaf1", admin_down=("eth1",))})
    res = {r.id: r for r in chk.run_checks(bgp_inv, snap)}
    assert res["interface:leaf1:eth1"].status == chk.FAIL
    assert "admin=down" in res["interface:leaf1:eth1"].observed


def test_host_gateway_via_management_detected(bgp_inv):
    snap = healthy_snapshot(bgp_inv, host1={"gateway": "172.30.30.1", "dev": "eth0"})
    assert "host_gateway:host1:default" in failing(chk.run_checks(bgp_inv, snap))


def test_unreachable_node_is_unknown_not_fail(bgp_inv):
    snap = healthy_snapshot(bgp_inv)
    snap.nodes["spine1"] = NodeState("spine1", reachable=False, lab_time=None, error="No such container")
    res = chk.run_checks(bgp_inv, snap)
    spine = [r for r in res if r.node == "spine1"]
    assert spine and all(r.status == chk.UNKNOWN for r in spine)
    assert not any(r.status == chk.FAIL for r in spine)


def test_unparseable_section_is_unknown(bgp_inv):
    snap = healthy_snapshot(bgp_inv, leaf1={"bgp": '{"ipv4Unicast": {"peers": {"10.0'})
    res = [r for r in chk.run_checks(bgp_inv, snap) if r.category == "bgp_session" and r.node == "leaf1"]
    assert {r.status for r in res} == {chk.UNKNOWN}


def test_probe_loss_and_latency(bgp_inv):
    lossy = "10 packets transmitted, 8 received, 20% packet loss, time 1800ms\nrtt min/avg/max/mdev = 50.1/50.4/51/0.2 ms\n"
    f = failing(chk.run_checks(bgp_inv, healthy_snapshot(bgp_inv, ping=lossy)))
    assert "probe_loss:host1:host1-to-host2" in f and "probe_latency:host1:host1-to-host2" in f


# --- diagnosis ---------------------------------------------------------------

def test_diagnose_healthy(bgp_inv):
    assert diagnose(chk.run_checks(bgp_inv, healthy_snapshot(bgp_inv))).label == "healthy"


def test_diagnose_route_policy(bgp_inv):
    snap = healthy_snapshot(bgp_inv, leaf1={"route": route_json(bgp_inv, "leaf1", drop=("10.10.2.0/24",))})
    assert diagnose(chk.run_checks(bgp_inv, snap)).label == "route_policy"


def test_diagnose_daemon_down(bgp_inv):
    snap = healthy_snapshot(bgp_inv, spine1={"daemons": {"zebra": 1, "mgmtd": 1, "staticd": 1, "bgpd": 0},
                                             "bgp": "bgpd is not running"})
    d = diagnose(chk.run_checks(bgp_inv, snap))
    assert d.label == "routing_daemon_down" and "spine1" in d.summary


def test_diagnose_link_down(bgp_inv):
    snap = healthy_snapshot(bgp_inv, leaf1={"addr": addr_json(bgp_inv, "leaf1", admin_down=("eth1",))})
    assert diagnose(chk.run_checks(bgp_inv, snap)).label == "link_down"


def test_diagnose_dataplane(bgp_inv):
    lossy = "10 packets transmitted, 8 received, 20% packet loss, time 1800ms\nrtt min/avg/max/mdev = 0.1/0.2/0.3/0.1 ms\n"
    assert diagnose(chk.run_checks(bgp_inv, healthy_snapshot(bgp_inv, ping=lossy))).label == "dataplane_degradation"


def test_diagnose_collector_down_with_healthy_network(bgp_inv):
    d = diagnose(chk.run_checks(bgp_inv, healthy_snapshot(bgp_inv)), collector_up=False)
    assert d.label == "telemetry_failure" and "network itself is healthy" in d.summary


def test_diagnose_all_unreachable_is_telemetry(bgp_inv):
    snap = healthy_snapshot(bgp_inv)
    for n in list(snap.nodes):
        snap.nodes[n] = NodeState(n, reachable=False, lab_time=None, error="Cannot connect to the Docker daemon")
    snap.probes = {}
    res = chk.run_checks(bgp_inv, snap, include_probes=False)
    assert diagnose(res).label == "telemetry_failure"
