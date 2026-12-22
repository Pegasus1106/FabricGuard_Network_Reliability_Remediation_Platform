"""Integration tests against the running labs (`make deploy`, `make ospf-deploy`).

Skipped automatically when the lab containers are not running. Tests that
inject faults restore the baseline in a finally block and then re-validate.
"""
import subprocess
import time

import pytest

from netlab import checks as chk
from netlab import configsync
from netlab.collect import collect, run_probe
from netlab.inventory import load_inventory
from netlab.remediate import remediate, wait_healthy
from netlab.runner import DockerRunner
from tests.conftest import ROOT

pytestmark = pytest.mark.integration


def _running(inv) -> bool:
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    names = set(out.stdout.split())
    return all(inv.container(n) in names for n in inv.node_names())


@pytest.fixture(scope="module")
def bgp():
    inv = load_inventory(ROOT / "inventory/bgp.yml")
    if not _running(inv):
        pytest.skip("BGP lab not running (make deploy)")
    return inv


@pytest.fixture(scope="module")
def ospf():
    inv = load_inventory(ROOT / "inventory/ospf.yml")
    if not _running(inv):
        pytest.skip("OSPF lab not running (make ospf-deploy)")
    return inv


@pytest.fixture(scope="module")
def runner():
    return DockerRunner()


def _quiet(_):
    pass


def failing(inv, runner):
    snap = collect(inv, runner, probe_count=5, probe_interval=0.1)
    return {r.id for r in chk.run_checks(inv, snap) if r.status != chk.PASS}


# --- BGP baseline ---------------------------------------------------------------

def test_bgp_baseline_all_checks_pass(bgp, runner):
    assert failing(bgp, runner) == set()


def test_four_ebgp_sessions_established(bgp, runner):
    snap = collect(bgp, runner, probes=False)
    sessions = set()
    for node in bgp.routers:
        for ip, peer in snap.nodes[node].get("bgp").data.items():
            assert peer.established, f"{node} -> {ip} is {peer.state}"
            sessions.add(frozenset((node, peer.hostname)))
    assert len(sessions) == 4


def test_hosts_reachable_over_data_plane_only(bgp, runner):
    for p in bgp.probes:
        res = run_probe(bgp, runner, p, count=5, interval=0.1)
        assert res.ok and res.summary.loss_ratio == 0, res
    # Host default routes point at the leaf on eth1, not at the mgmt bridge.
    for h in bgp.hosts.values():
        out = runner.run(bgp.container(h.name), ["ip", "route", "get", "10.10.0.1"]).stdout
        assert f"dev {h.interface}" in out
    # Routers have no default route, so unknown destinations cannot leak to mgmt.
    for r in bgp.routers:
        assert runner.run(bgp.container(r), ["ip", "route", "show", "default"]).stdout.strip() == ""


def test_management_down_does_not_affect_data_plane(bgp, runner):
    """Disable host1's management interface; the data-plane probe must still pass."""
    c = bgp.container("host1")
    try:
        runner.run(c, ["ip", "link", "set", "eth0", "down"])
        res = run_probe(bgp, runner, bgp.probes[0], count=5, interval=0.1)
        assert res.ok and res.summary.loss_ratio == 0
    finally:
        runner.run(c, ["ip", "link", "set", "eth0", "up"])


def test_running_config_matches_intent(bgp, runner):
    diffs = configsync.all_diffs(bgp, runner)
    assert all(d.in_sync for d in diffs.values()), {n: d.diff.as_text() if d.diff else d.error for n, d in diffs.items()}


def test_apply_twice_changes_nothing(bgp, runner):
    for _ in range(2):
        results = [configsync.apply_router(bgp, runner, n, dry_run=False) for n in bgp.routers]
        assert not any(r.changed for r in results)
        assert all(r.verified_in_sync for r in results)


# --- BGP fault cases (each restores the baseline) --------------------------------

def test_single_uplink_failure_keeps_alternate_path(bgp, runner):
    c = bgp.container("leaf1")
    try:
        runner.run(c, ["ip", "link", "set", "eth1", "down"])
        time.sleep(2)
        f = failing(bgp, runner)
        assert "interface:leaf1:eth1" in f
        assert "route_ecmp:leaf1:10.10.2.0/24" in f          # redundancy lost
        assert "route:leaf1:10.10.2.0/24" not in f           # but the route survives via spine2
        assert not any(x.startswith("probe_loss") for x in f)  # and forwarding works
    finally:
        runner.run(c, ["ip", "link", "set", "eth1", "up"])
    assert wait_healthy(bgp, runner, 30)[0]


def test_prefix_filter_fault_detected_and_remediated(bgp, runner):
    c = bgp.container("leaf2")
    try:
        runner.vtysh(c, "conf t", "no ip prefix-list PL-ORIGINATED seq 10",
                     "ip prefix-list PL-ORIGINATED seq 10 permit 10.10.20.0/24")
        assert not configsync.running_diff(bgp, runner, "leaf2").in_sync
        out = remediate(bgp, runner, approve=lambda a: True, log=_quiet, settle_timeout=30)
        assert out.status == "remediated"
        assert [a["kind"] for a in out.attempts[0].actions] == ["restore_config"]
    finally:
        configsync.reload_from(bgp, runner, "leaf2", configsync.INTENDED)
    assert remediate(bgp, runner, approve=lambda a: True, log=_quiet).status == "healthy"


def test_daemon_stop_detected_and_restarted(bgp, runner):
    c = bgp.container("spine1")
    try:
        runner.sh(c, "/usr/lib/frr/watchfrr.sh stop bgpd")
        f = failing(bgp, runner)
        assert "daemon:spine1:bgpd" in f
        assert "bgp_session:leaf1:spine1(10.0.0.0)" in f
        out = remediate(bgp, runner, approve=lambda a: True, log=_quiet, settle_timeout=30)
        assert out.status == "remediated"
    finally:
        runner.sh(c, "pidof bgpd >/dev/null || /usr/lib/frr/watchfrr.sh start bgpd")
    assert wait_healthy(bgp, runner, 30)[0]


def test_validator_flags_wrong_host_gateway(bgp, runner):
    c = bgp.container("host2")
    try:
        runner.run(c, ["ip", "route", "replace", "default", "via", "172.30.30.1", "dev", "eth0"])
        assert "host_gateway:host2:default" in failing(bgp, runner)
    finally:
        runner.run(c, ["ip", "route", "replace", "default", "via", "10.10.2.1", "dev", "eth1"])


# --- OSPF ---------------------------------------------------------------------------

def test_ospf_baseline(ospf, runner):
    assert failing(ospf, runner) == set()


def test_ospf_ring_link_failure_uses_alternate_path(ospf, runner):
    c = ospf.container("r1")
    try:
        runner.run(c, ["ip", "link", "set", "eth1", "down"])
        time.sleep(2)
        route = runner.run(c, ["ip", "route", "show", "10.20.2.0/24"]).stdout
        assert "via 10.1.0.4 dev eth2" in route  # r1 -> r3 -> r2
        res = run_probe(ospf, runner, ospf.probes[0], count=5, interval=0.1)
        assert res.ok and res.summary.loss_ratio == 0
    finally:
        runner.run(c, ["ip", "link", "set", "eth1", "up"])
    ok, _, failing_ids = wait_healthy(ospf, runner, 30)
    assert ok, failing_ids
    assert "via 10.1.0.1 dev eth1" in runner.run(c, ["ip", "route", "show", "10.20.2.0/24"]).stdout
