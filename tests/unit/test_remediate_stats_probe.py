import shlex

import pytest

from netlab import checks as chk
from netlab import remediate as rem
from netlab.parsers import ProbeSample
from netlab.probe import analyse
from netlab.runner import FakeRunner
from netlab.stats import describe, nearest_rank
from tests.conftest import PING_OK, addr_json, host_output, router_output

IN_SYNC = "x INFO: Loading Config object from vtysh show running\n"
DRIFT = ("x INFO: Loading Config object from vtysh show running\nLines To Delete\n===============\n"
         "Lines To Add\n============\nip prefix-list PL-ORIGINATED seq 10 permit 10.10.2.0/24\n")


class LabFake(FakeRunner):
    """A tiny stateful fake: actions change what later collections return."""

    def __init__(self, inv, *, bgpd_down=(), admin_down=None, drift=(), fix_works=True):
        super().__init__()
        self.inv = inv
        self.bgpd_down = set(bgpd_down)
        self.admin_down = dict(admin_down or {})
        self.drift = set(drift)
        self.fix_works = fix_works

    def run(self, container, cmd, timeout=15.0, input=None):
        self.calls.append((container, shlex.join(cmd)))
        node = container.removeprefix(f"clab-{self.inv.name}-")
        text = " ".join(cmd)
        from netlab.runner import ExecResult
        out, rc = "", 0
        if "@@daemons" in text:
            d = {"zebra": 1, "mgmtd": 1, "staticd": 1, "bgpd": 0 if node in self.bgpd_down else 1}
            out = router_output(self.inv, node, daemons=d,
                                bgp="bgpd is not running" if node in self.bgpd_down else None,
                                addr=addr_json(self.inv, node, admin_down=self.admin_down.get(node, ())))
        elif "@@default" in text:
            out = host_output(self.inv, node)
        elif cmd[0] == "ping":
            out = PING_OK
        elif "--test" in cmd:
            out = DRIFT if node in self.drift else IN_SYNC
        elif "--reload" in cmd:
            if self.fix_works:
                self.drift.discard(node)
        elif cmd[:2] == ["vtysh", "-c"] and "show running-config" in cmd:
            out = "Building configuration...\nCurrent configuration:\n!\nhostname x\nend\n"
        elif "watchfrr.sh start bgpd" in text:
            if self.fix_works:
                self.bgpd_down.discard(node)
        elif cmd[:3] == ["ip", "link", "set"]:
            if self.fix_works:
                self.admin_down.pop(node, None)
        return ExecResult(container, cmd, rc, out, "", 0.0, 0.0)


@pytest.fixture(autouse=True)
def _results_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(rem, "RESULTS", tmp_path)


def quiet(_):
    pass


def changes(fake):
    return [c for c in fake.calls if any(k in c[1] for k in ("--reload", "watchfrr.sh start", "ip link set"))]


def test_healthy_lab_makes_no_changes(bgp_inv):
    fake = LabFake(bgp_inv)
    out = rem.remediate(bgp_inv, fake, log=quiet, settle_timeout=0)
    assert out.status == "healthy" and changes(fake) == []


def test_dry_run_makes_no_changes(bgp_inv):
    fake = LabFake(bgp_inv, bgpd_down={"spine1"}, drift={"leaf2"})
    out = rem.remediate(bgp_inv, fake, dry_run=True, log=quiet)
    assert out.status == "dry_run" and changes(fake) == []
    kinds = {p.splitlines()[0].split("]")[0] for p in out.plan_preview}
    assert kinds == {"[restart_daemon", "[restore_config"}


def test_not_approved_makes_no_changes(bgp_inv):
    fake = LabFake(bgp_inv, drift={"leaf2"})
    out = rem.remediate(bgp_inv, fake, approve=lambda a: False, log=quiet)
    assert out.status == "not_approved" and changes(fake) == []


@pytest.mark.parametrize("kwargs,expected_kind", [
    ({"bgpd_down": {"spine1"}}, "restart_daemon"),
    ({"admin_down": {"leaf1": ("eth1",)}}, "restore_interface"),
    ({"drift": {"leaf2"}}, "restore_config"),
])
def test_each_action_restores_then_is_idempotent(bgp_inv, kwargs, expected_kind):
    fake = LabFake(bgp_inv, **kwargs)
    out = rem.remediate(bgp_inv, fake, approve=lambda a: True, log=quiet, settle_timeout=0)
    assert out.status == "remediated"
    assert [a["kind"] for a in out.attempts[0].actions] == [expected_kind]
    n_changes = len(changes(fake))
    again = rem.remediate(bgp_inv, fake, approve=lambda a: True, log=quiet, settle_timeout=0)
    assert again.status == "healthy" and len(changes(fake)) == n_changes


def test_restore_config_takes_backup(bgp_inv, tmp_path):
    fake = LabFake(bgp_inv, drift={"leaf2"})
    out = rem.remediate(bgp_inv, fake, approve=lambda a: True, log=quiet, settle_timeout=0)
    assert len(out.backups) == 1 and out.backups[0].endswith("leaf2.conf")


def test_bounded_retries_when_fix_fails(bgp_inv):
    fake = LabFake(bgp_inv, bgpd_down={"spine1"}, fix_works=False)
    out = rem.remediate(bgp_inv, fake, approve=lambda a: True, max_attempts=2, log=quiet, settle_timeout=0)
    assert out.status == "failed" and len(out.attempts) == 2
    assert sum(1 for c in fake.calls if "watchfrr.sh start bgpd" in c[1]) == 2
    assert "daemon:spine1:bgpd" in out.final_failing_checks


def test_peer_side_of_down_link_is_not_acted_on(bgp_inv):
    results = [chk.CheckResult("interface", "spine1", "eth1", chk.FAIL, "up", "admin=up oper=lowerlayerdown")]
    actions, notes = rem.plan(bgp_inv, LabFake(bgp_inv), results)
    assert actions == [] and any("far end" in n for n in notes)


def test_dataplane_only_failure_has_no_action(bgp_inv):
    lossy = "10 packets transmitted, 8 received, 20% packet loss, time 1800ms\nrtt min/avg/max/mdev = 0.1/0.2/0.3/0.1 ms\n"

    class Lossy(LabFake):
        def run(self, container, cmd, timeout=15.0, input=None):
            r = super().run(container, cmd, timeout, input)
            if cmd[0] == "ping":
                r.stdout = lossy
            return r
    out = rem.remediate(bgp_inv, Lossy(bgp_inv), approve=lambda a: True, log=quiet, settle_timeout=0)
    assert out.status == "no_action"


# --- statistics ----------------------------------------------------------------

def test_nearest_rank():
    vals = list(range(1, 11))
    assert nearest_rank(vals, 50) == 5
    assert nearest_rank(vals, 95) == 10  # n=10: p95 is the maximum
    assert nearest_rank([3.0], 95) == 3.0
    assert nearest_rank([], 50) is None


def test_describe_counts_missing():
    d = describe([1.0, None, 3.0, 2.0])
    assert d == {"n": 3, "n_missing": 1, "min": 1.0, "median": 2.0, "p95": 3.0, "max": 3.0}


# --- probe analysis --------------------------------------------------------------

def samples(pattern, start=100.0, step=0.05):
    return [ProbeSample(i + 1, start + i * step, c == "o", 0.1 if c == "o" else None) for i, c in enumerate(pattern)]


def test_convergence_after_short_outage():
    s = samples("oooooxxxxooooooooooo")  # fault at seq 6 (t=100.25)
    w = analyse(s, 100.0, 101.0, fault_ts=100.24, fault_end=100.9, interval=0.05)
    assert w.lost == 4
    assert w.convergence_s == pytest.approx(100.45 - 100.24, abs=1e-6)


def test_no_loss_means_zero_convergence():
    w = analyse(samples("o" * 20), 100.0, 101.0, fault_ts=100.2, fault_end=100.9, interval=0.05)
    assert w.convergence_s == 0.0 and w.loss_ratio == 0


def test_never_recovered_is_none():
    w = analyse(samples("ooooxxxxxxxxxxxxxxxx"), 100.0, 101.0, fault_ts=100.19, fault_end=100.99, interval=0.05)
    assert w.convergence_s is None and w.lost == 16
