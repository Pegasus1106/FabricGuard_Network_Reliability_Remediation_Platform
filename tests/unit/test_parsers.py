import pytest

from netlab import parsers
from netlab.collect import parse_router_output
from tests.conftest import fixture_text, router_output


# --- real FRR 10.2.1 output captured from the lab ---------------------------

def test_bgp_summary_real_output():
    peers = parsers.parse_bgp_summary(fixture_text("leaf1_bgp_summary.json"))
    assert set(peers) == {"10.0.0.0", "10.0.0.4"}
    assert peers["10.0.0.0"].established and peers["10.0.0.0"].remote_as == 65000
    assert peers["10.0.0.0"].prefixes_received == 3


def test_bgp_summary_with_peer_down():
    peers = parsers.parse_bgp_summary(fixture_text("leaf1_bgp_summary_peer_down.json"))
    assert peers["10.0.0.0"].state == "Active"
    assert peers["10.0.0.4"].established


def test_bgpd_not_running_is_parse_error():
    with pytest.raises(parsers.ParseError, match="bgpd is not running"):
        parsers.parse_bgp_summary(fixture_text("spine1_bgp_summary_bgpd_down.txt"))


def test_ip_route_real_output_ecmp():
    routes = parsers.parse_ip_route(fixture_text("leaf1_ip_route.json"))
    r = routes["10.10.2.0/24"]
    assert r.protocol == "bgp" and r.installed
    assert [n["ip"] for n in r.active_nexthops] == ["10.0.0.0", "10.0.0.4"]


def test_ip_addr_real_output():
    intfs = parsers.parse_ip_addr(fixture_text("leaf1_ip_addr.json"))
    assert intfs["eth1"].oper_up and "10.0.0.1/31" in intfs["eth1"].addresses
    assert intfs["lo"].oper_up


def test_ospf_neighbors_real_output():
    nbrs = parsers.parse_ospf_neighbors(fixture_text("r1_ospf_neighbor.json"))
    assert {n.router_id for n in nbrs} == {"10.255.10.2", "10.255.10.3"}
    assert all(n.full for n in nbrs)
    assert {n.interface for n in nbrs} == {"eth1", "eth2"}


def test_frr_reload_in_sync_real_output():
    assert parsers.parse_frr_reload_test(fixture_text("frr_reload_test_in_sync.txt")).in_sync


def test_frr_reload_noncanonical_config_shows_diff():
    # captured with an early template that repeated FRR defaults
    diff = parsers.parse_frr_reload_test(fixture_text("frr_reload_test_noncanonical.txt"))
    assert "ipv6 forwarding" in diff.to_delete
    assert not any(l.startswith("frr version") for l in diff.to_add)


def test_frr_reload_only_add_section_with_version_line_is_in_sync():
    text = ("2026-12-22 07:18:06,411  INFO: Loading Config object from vtysh show running\n"
            "Lines To Add\n============\nfrr version 10.2.1\n")
    assert parsers.parse_frr_reload_test(text).in_sync


def test_frr_reload_no_sections_after_reading_running_is_in_sync():
    assert parsers.parse_frr_reload_test("x INFO: Loading Config object from vtysh show running\n").in_sync


def test_frr_reload_drift_detected():
    diff = parsers.parse_frr_reload_test(fixture_text("frr_reload_test_drift.txt"))
    assert "ip prefix-list PL-ORIGINATED seq 10 permit 10.10.2.0/24" in diff.to_add
    assert "no ip prefix-list PL-ORIGINATED seq 10 permit 10.10.20.0/24" in diff.to_add


@pytest.mark.parametrize("text", ["", "vtysh: error reading from bgpd: Connection refused",
                                  "Traceback (most recent call last):\n  File x\nKeyError: 'y'"])
def test_frr_reload_garbage_is_parse_error(text):
    with pytest.raises(parsers.ParseError):
        parsers.parse_frr_reload_test(text)


# --- incomplete / malformed output -------------------------------------------

@pytest.mark.parametrize("text,match", [
    ("", "empty output"),
    ("   \n", "empty output"),
    ('{"ipv4Unicast": {"peers": {"10.0.0.0": {"remoteAs": 65000, "sta', "invalid JSON"),
    ('{"ipv4Unicast": {"routerId": "1.1.1.1"}}', "missing ipv4Unicast.peers"),
    ('{"ipv4Unicast": {"peers": {"10.0.0.0": {"remoteAs": 65000}}}}', "lacks state"),
    ("[1, 2]", "expected an object"),
])
def test_bgp_summary_malformed(text, match):
    with pytest.raises(parsers.ParseError, match=match):
        parsers.parse_bgp_summary(text)


def test_bgp_summary_no_peers_is_empty():
    assert parsers.parse_bgp_summary("{}") == {}


def test_ip_route_truncated():
    text = fixture_text("leaf1_ip_route.json")
    with pytest.raises(parsers.ParseError, match="invalid JSON"):
        parsers.parse_ip_route(text[: len(text) // 2])


def test_ip_route_malformed_entry():
    with pytest.raises(parsers.ParseError, match="malformed entry"):
        parsers.parse_ip_route('{"10.0.0.0/24": [{"selected": true}]}')


def test_ip_addr_entry_without_name():
    with pytest.raises(parsers.ParseError):
        parsers.parse_ip_addr('[{"flags": []}]')


def test_ping_ok():
    s = parsers.parse_ping(fixture_text("ping_ok.txt"))
    assert s.sent == 5 and s.received == 5 and s.loss_ratio == 0 and s.rtt_avg_ms is not None


def test_ping_total_loss_has_no_rtt():
    s = parsers.parse_ping(fixture_text("ping_fail.txt"))
    assert s.loss_ratio == 1.0 and s.rtt_avg_ms is None


def test_ping_with_errors():
    s = parsers.parse_ping("2 packets transmitted, 0 received, +2 errors, 100% packet loss, time 1043ms")
    assert s.errors == 2 and s.loss_ratio == 1.0


@pytest.mark.parametrize("text", ["", "ping: connect: Network is unreachable", "PING 10.10.2.10 (10.10.2.10)\n64 bytes"])
def test_ping_incomplete(text):
    with pytest.raises(parsers.ParseError):
        parsers.parse_ping(text)


def test_ping_timestamped_real_output():
    samples = parsers.parse_ping_timestamped(fixture_text("ping_timestamped.txt"))
    assert [s.seq for s in samples] == [1, 2, 3, 4, 5]
    assert all(s.received for s in samples)
    assert samples[1].ts - samples[0].ts == pytest.approx(0.05, abs=0.01)


def test_ping_timestamped_late_reply_counts_as_received():
    text = ("[100.00] no answer yet for icmp_seq=1\n"
            "[100.05] 64 bytes from 10.10.2.10: icmp_seq=1 ttl=61 time=60.0 ms\n"
            "[100.10] no answer yet for icmp_seq=2\n")
    s = parsers.parse_ping_timestamped(text)
    assert [(x.seq, x.received) for x in s] == [(1, True), (2, False)]


# --- sectioned router output ---------------------------------------------------

def test_router_output_truncated_marks_missing_sections(bgp_inv):
    st = parse_router_output("leaf1", "bgp", router_output(bgp_inv, "leaf1", truncate_after="route"))
    assert st.get("bgp").ok
    assert not st.get("routes").ok and "missing" in st.get("routes").error
    assert st.error == "output truncated before end marker"


def test_router_output_daemon_down(bgp_inv):
    out = router_output(bgp_inv, "spine1", daemons={"zebra": 1, "mgmtd": 1, "staticd": 1, "bgpd": 0},
                        bgp="bgpd is not running")
    st = parse_router_output("spine1", "bgp", out)
    assert st.get("daemons").data["bgpd"] is False
    assert not st.get("bgp").ok and "not running" in st.get("bgp").error
