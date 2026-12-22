"""Controlled remediation.

The engine supports a small set of explicit actions:

* restart_daemon     - start a stopped FRR daemon
* restore_interface  - bring an administratively disabled interface back up
* restore_config     - reload the known-good (generated) config with frr-reload
* restore_host       - restore a host's address/default route

Each attempt is: collect -> plan -> (dry-run stops here) -> approve -> back up
-> act -> validate. Attempts are bounded. If the desired state already holds,
the plan is empty and nothing is changed, so re-running is safe.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from . import checks as chk
from . import configsync
from .collect import PROTOCOL_DAEMONS, collect
from .inventory import Inventory
from .results import RESULTS, utc_stamp
from .runner import Runner

DAEMON_CTL = "/usr/lib/frr/watchfrr.sh"


@dataclass
class Action:
    kind: str
    node: str
    target: str
    reason: str
    commands: list[str] = field(default_factory=list)
    diff: str = ""

    def describe(self) -> str:
        head = f"[{self.kind}] {self.node} {self.target}".rstrip() + f" - {self.reason}"
        body = [f"    $ {c}" for c in self.commands]
        if self.diff:
            body += ["    config diff (running -> intended):"] + [f"      {l}" for l in self.diff.splitlines()]
        return "\n".join([head] + body)


@dataclass
class Attempt:
    number: int
    started_at: float
    actions: list[dict]
    action_results: list[dict]
    validation_passed: bool
    validated_at: float | None
    failing_checks: list[str]


@dataclass
class Outcome:
    status: str  # healthy | remediated | dry_run | not_approved | no_action | failed
    started_at: float
    finished_at: float
    attempts: list[Attempt]
    final_failing_checks: list[str]
    backups: list[str]
    plan_preview: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def plan(inv: Inventory, runner: Runner, results: list[chk.CheckResult]) -> tuple[list[Action], list[str]]:
    """Map failing checks to actions. Returns (actions, notes for non-actionable failures)."""
    actions: list[Action] = []
    notes: list[str] = []
    daemon_down: set[str] = set()

    order = {d: i for i, d in enumerate(PROTOCOL_DAEMONS[inv.protocol])}
    for r in sorted((r for r in results if r.category == "daemon" and r.status == chk.FAIL),
                    key=lambda r: (r.node, order.get(r.item, 99))):
        daemon_down.add(r.node)
        actions.append(Action("restart_daemon", r.node, r.item, f"{r.item} is not running",
                              [f"{DAEMON_CTL} start {r.item}"]))

    for r in results:
        if r.category != "interface" or r.status != chk.FAIL or r.node not in inv.routers:
            continue
        if isinstance(r.observed, str) and "admin=down" in r.observed:
            actions.append(Action("restore_interface", r.node, r.item, f"interface administratively down ({r.observed})",
                                  [f"ip link set {r.item} up"]))
        else:
            notes.append(f"{r.node}:{r.item} is {r.observed} but admin-up locally; the cause is on the far end or the link")

    candidates = [n for n in inv.routers if n not in daemon_down]
    for node, d in configsync.all_diffs(inv, runner, candidates).items():
        if not d.ok:
            notes.append(f"{node}: config diff unavailable ({d.error})")
        elif not d.in_sync:
            actions.append(Action("restore_config", node, "frr.conf", "running config differs from intended",
                                  [f"python3 {configsync.RELOAD} --reload {configsync.INTENDED}"], d.diff.as_text()))

    for r in results:
        if r.category == "host_gateway" and r.status == chk.FAIL:
            ha = configsync.apply_host(inv, runner, r.node, dry_run=True)
            if ha.commands:
                actions.append(Action("restore_host", r.node, "default", f"host default route is {r.observed}",
                                      ha.commands))

    for r in results:
        if r.category in ("probe_loss", "probe_latency") and r.status == chk.FAIL and not actions:
            notes.append(f"data-plane degradation on {r.item} ({r.observed}) with no matching control-plane "
                         "fault; no automated action is defined for this")
        if r.status == chk.UNKNOWN and r.category == "collection":
            notes.append(f"{r.node}: cannot collect state ({r.detail}); not acting on missing evidence")
    return actions, notes


def execute_action(inv: Inventory, runner: Runner, a: Action, backup_dir: Path) -> dict:
    t0 = time.time()
    rec = {"kind": a.kind, "node": a.node, "target": a.target, "started_at": t0}
    if a.kind == "restart_daemon":
        res = runner.sh(inv.container(a.node), f"{DAEMON_CTL} start {a.target}", timeout=30)
        rec.update(ok=res.ok, output=(res.stdout + res.stderr)[-500:])
    elif a.kind == "restore_interface":
        res = runner.run(inv.container(a.node), ["ip", "link", "set", a.target, "up"])
        rec.update(ok=res.ok, output=res.stderr[-500:])
    elif a.kind == "restore_config":
        backup = configsync.backup_running(inv, runner, a.node, backup_dir)
        ok, log = configsync.reload_from(inv, runner, a.node, configsync.INTENDED)
        rec.update(ok=ok, backup=str(backup), output=log[-500:])
    elif a.kind == "restore_host":
        ha = configsync.apply_host(inv, runner, a.node, dry_run=False)
        rec.update(ok=ha.error is None, output=ha.error or "")
    else:
        rec.update(ok=False, output=f"unknown action {a.kind}")
    rec["finished_at"] = time.time()
    return rec


def wait_healthy(inv: Inventory, runner: Runner, timeout: float, interval: float = 1.0,
                 thresholds: chk.Thresholds | None = None) -> tuple[bool, float | None, list[str]]:
    deadline = time.time() + timeout
    failing: list[str] = []
    while True:
        snap = collect(inv, runner, probe_count=5, probe_interval=0.1)
        res = chk.run_checks(inv, snap, thresholds)
        failing = [r.id for r in res if r.status != chk.PASS]
        if not failing:
            return True, time.time(), []
        if time.time() >= deadline:
            return False, None, failing
        time.sleep(interval)


def remediate(inv: Inventory, runner: Runner, *, dry_run: bool = False,
              approve: Callable[[list[Action]], bool] | None = None, max_attempts: int = 3,
              settle_timeout: float = 30.0, thresholds: chk.Thresholds | None = None,
              log: Callable[[str], None] = print) -> Outcome:
    started = time.time()
    attempts: list[Attempt] = []
    backups: list[str] = []
    backup_dir = RESULTS / "backups" / utc_stamp()
    last_failing: list[str] = []

    for n in range(1, max_attempts + 1):
        snap = collect(inv, runner)
        results = chk.run_checks(inv, snap, thresholds)
        last_failing = [r.id for r in results if r.status != chk.PASS]
        actions, notes = plan(inv, runner, results)
        for note in notes:
            log(f"note: {note}")
        if not actions:
            if not last_failing:
                status = "healthy" if n == 1 else "remediated"
                return Outcome(status, started, time.time(), attempts, [], backups)
            log("no automated action matches the failing checks:")
            for f in last_failing:
                log(f"  - {f}")
            return Outcome("no_action", started, time.time(), attempts, last_failing, backups)

        log(f"attempt {n}/{max_attempts}: planned actions")
        for a in actions:
            log(a.describe())
        if dry_run:
            return Outcome("dry_run", started, time.time(), attempts, last_failing, backups,
                           [a.describe() for a in actions])
        if approve is not None and not approve(actions):
            return Outcome("not_approved", started, time.time(), attempts, last_failing, backups,
                           [a.describe() for a in actions])

        t_attempt = time.time()
        recs = [execute_action(inv, runner, a, backup_dir) for a in actions]
        backups += [r["backup"] for r in recs if r.get("backup")]
        ok, at, failing = wait_healthy(inv, runner, settle_timeout, thresholds=thresholds)
        attempts.append(Attempt(n, t_attempt, [asdict(a) for a in actions], recs, ok, at, failing))
        last_failing = failing
        if ok:
            log(f"attempt {n}: validation passed")
            return Outcome("remediated", started, time.time(), attempts, [], backups)
        log(f"attempt {n}: validation still failing: {', '.join(failing[:8])}")

    log(f"giving up after {max_attempts} attempts; leaving the lab as-is for investigation")
    return Outcome("failed", started, time.time(), attempts, last_failing, backups)
