"""Fault injection for the failure matrix.

Every fault records the lab-clock timestamp (bash $EPOCHREALTIME inside the
affected container) immediately before the change, so convergence can be
measured against probe timestamps from the same kernel clock.

`clear()` is the experiment harness restoring the baseline. It is kept apart
from remediation so results can say who restored what.
"""
from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass

from .inventory import Inventory
from .runner import Runner

EXPORTER_CONTAINER = "netlab-exporter"


@dataclass
class Injection:
    scenario: str
    node: str
    detail: str
    lab_ts: float | None
    host_ts: float
    ok: bool
    output: str = ""


def _timed(runner: Runner, container: str, cmd: str) -> tuple[float | None, bool, str]:
    res = runner.sh(container, f"echo $EPOCHREALTIME; {cmd}", timeout=30)
    first = (res.stdout.splitlines() or [""])[0].strip()
    try:
        ts = float(first)
    except ValueError:
        ts = None
    return ts, res.ok, (res.stdout + res.stderr)[-500:]


@dataclass
class Scenario:
    name: str
    description: str
    node: str
    target: str
    # Which component is expected to restore service. "remediation" means the
    # netlab remediation engine; "harness" means the experiment clears it.
    restored_by: str
    native_failover_expected: bool

    def inject(self, inv: Inventory, runner: Runner) -> Injection:  # pragma: no cover - overridden
        raise NotImplementedError

    def clear(self, inv: Inventory, runner: Runner) -> None:  # pragma: no cover - overridden
        raise NotImplementedError


class LinkDown(Scenario):
    def inject(self, inv, runner):
        host_ts = time.time()
        ts, ok, out = _timed(runner, inv.container(self.node), f"ip link set {self.target} down")
        return Injection(self.name, self.node, f"ip link set {self.target} down", ts, host_ts, ok, out)

    def clear(self, inv, runner):
        runner.run(inv.container(self.node), ["ip", "link", "set", self.target, "up"])


class DaemonStop(Scenario):
    def inject(self, inv, runner):
        host_ts = time.time()
        ts, ok, out = _timed(runner, inv.container(self.node), f"/usr/lib/frr/watchfrr.sh stop {self.target}")
        return Injection(self.name, self.node, f"stop {self.target}", ts, host_ts, ok, out)

    def clear(self, inv, runner):
        res = runner.sh(inv.container(self.node), f"pidof {self.target} >/dev/null || /usr/lib/frr/watchfrr.sh start {self.target}")
        _ = res


class BadPrefixFilter(Scenario):
    """Replace the leaf's own host prefix in its export list with a typo."""

    def _commands(self, inv: Inventory) -> tuple[str, str]:
        r = inv.routers[self.node]
        good = next(str(p) for p in r.bgp.advertise if p.prefixlen == 24)
        octets = good.split("/")[0].split(".")
        typo = f"{octets[0]}.{octets[1]}.{int(octets[2]) * 10}.0/24"
        return good, typo

    def inject(self, inv, runner):
        good, typo = self._commands(inv)
        cmd = (f"vtysh -c 'conf t' -c 'no ip prefix-list PL-ORIGINATED seq 10' "
               f"-c 'ip prefix-list PL-ORIGINATED seq 10 permit {typo}'")
        host_ts = time.time()
        ts, ok, out = _timed(runner, inv.container(self.node), cmd)
        return Injection(self.name, self.node, f"PL-ORIGINATED seq 10 {good} -> {typo}", ts, host_ts, ok, out)

    def clear(self, inv, runner):
        from .configsync import INTENDED, reload_from
        reload_from(inv, runner, self.node, INTENDED)


class Netem(Scenario):
    delay_ms: int = 50
    loss_pct: int = 20

    def inject(self, inv, runner):
        cmd = f"tc qdisc replace dev {self.target} root netem delay {self.delay_ms}ms loss {self.loss_pct}%"
        host_ts = time.time()
        ts, ok, out = _timed(runner, inv.container(self.node), cmd)
        return Injection(self.name, self.node, cmd, ts, host_ts, ok, out)

    def clear(self, inv, runner):
        runner.sh(inv.container(self.node), f"tc qdisc del dev {self.target} root 2>/dev/null || true")


class CollectorStop(Scenario):
    def inject(self, inv, runner):
        host_ts = time.time()
        p = subprocess.run(["docker", "stop", "-t", "2", self.node], capture_output=True, text=True, timeout=30)
        return Injection(self.name, self.node, "docker stop", None, host_ts, p.returncode == 0,
                         (p.stdout + p.stderr)[-300:])

    def clear(self, inv, runner):
        subprocess.run(["docker", "start", self.node], capture_output=True, text=True, timeout=30)


def scenarios(inv: Inventory) -> dict[str, Scenario]:
    if inv.protocol != "bgp":
        return {
            "ospf_link_down": LinkDown("ospf_link_down", "disable r1-r2 ring link on r1", "r1", "eth1",
                                       "remediation", True),
        }
    return {
        "link_down": LinkDown("link_down", "leaf1-spine1 uplink disabled on leaf1", "leaf1", "eth1",
                              "remediation", True),
        # Same kind of fault one hop away from the probe source: host1->host2
        # hashed via spine1 has to wait for spine1's withdraw to reach leaf1.
        "link_down_remote": LinkDown("link_down_remote", "spine1-leaf2 link disabled on spine1", "spine1", "eth2",
                                     "remediation", True),
        "daemon_stop": DaemonStop("daemon_stop", "bgpd stopped on spine1", "spine1", "bgpd",
                                  "remediation", True),
        "prefix_filter": BadPrefixFilter("prefix_filter", "leaf2 export prefix-list typo drops 10.10.2.0/24",
                                         "leaf2", "PL-ORIGINATED", "remediation", False),
        "netem": Netem("netem", "50 ms delay + 20% loss on host1 data interface", "host1", "eth1",
                       "harness", False),
        "collector_stop": CollectorStop("collector_stop", "monitoring exporter container stopped",
                                        EXPORTER_CONTAINER, "", "harness", False),
    }
