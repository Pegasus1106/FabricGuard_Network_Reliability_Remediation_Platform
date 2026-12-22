"""Intended-vs-running configuration: diff, backup, apply, rollback.

The intended config for each router is the generated file bind-mounted at
/etc/frr/frr.conf. FRR's own frr-reload.py computes the diff against the
running config and applies only the difference, so applying the same intent
twice makes no change the second time.
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from pathlib import Path

from . import parsers
from .inventory import Inventory
from .results import RESULTS, utc_stamp
from .runner import Runner

RELOAD = "/usr/lib/frr/frr-reload.py"
INTENDED = "/etc/frr/frr.conf"


@dataclass
class NodeDiff:
    node: str
    ok: bool
    diff: parsers.ConfigDiff | None = None
    error: str | None = None

    @property
    def in_sync(self) -> bool:
        return self.ok and self.diff is not None and self.diff.in_sync


def running_diff(inv: Inventory, runner: Runner, node: str, intended: str = INTENDED) -> NodeDiff:
    res = runner.run(inv.container(node), ["python3", RELOAD, "--test", "--stdout", intended], timeout=30)
    try:
        return NodeDiff(node, True, parsers.parse_frr_reload_test(res.stdout + "\n" + res.stderr))
    except parsers.ParseError as exc:
        return NodeDiff(node, False, None, f"{exc}; rc={res.rc}: {(res.stderr or res.stdout).strip()[-300:]}")


def all_diffs(inv: Inventory, runner: Runner, nodes: list[str] | None = None) -> dict[str, NodeDiff]:
    nodes = nodes or list(inv.routers)
    return runner.parallel([(n, lambda n=n: running_diff(inv, runner, n)) for n in nodes])  # type: ignore[return-value]


def backup_running(inv: Inventory, runner: Runner, node: str, directory: Path | None = None) -> Path:
    res = runner.vtysh(inv.container(node), "show running-config")
    if res.rc != 0 or "Current configuration" not in res.stdout:
        raise RuntimeError(f"cannot back up {node}: {(res.stderr or res.stdout).strip()[:200]}")
    directory = directory or RESULTS / "backups" / utc_stamp()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{node}.conf"
    lines = [l for l in res.stdout.splitlines() if l not in ("Building configuration...", "Current configuration:")]
    path.write_text("\n".join(lines) + "\n")
    return path


def reload_from(inv: Inventory, runner: Runner, node: str, path_in_container: str) -> tuple[bool, str]:
    res = runner.run(inv.container(node), ["python3", RELOAD, "--reload", path_in_container], timeout=60)
    return res.rc == 0, (res.stdout + res.stderr)[-2000:]


@dataclass
class ApplyResult:
    node: str
    changed: bool
    dry_run: bool
    diff: str = ""
    backup: str | None = None
    verified_in_sync: bool | None = None
    error: str | None = None
    log: str = ""


def apply_router(inv: Inventory, runner: Runner, node: str, dry_run: bool, backup_dir: Path | None = None) -> ApplyResult:
    before = running_diff(inv, runner, node)
    if not before.ok:
        return ApplyResult(node, False, dry_run, error=before.error)
    if before.in_sync:
        return ApplyResult(node, False, dry_run, verified_in_sync=True)
    text = before.diff.as_text()
    if dry_run:
        return ApplyResult(node, False, True, diff=text)
    backup = backup_running(inv, runner, node, backup_dir)
    ok, log = reload_from(inv, runner, node, INTENDED)
    after = running_diff(inv, runner, node)
    return ApplyResult(node, True, False, diff=text, backup=str(backup), verified_in_sync=after.in_sync,
                       error=None if ok else "frr-reload returned non-zero", log=log)


@dataclass
class HostApply:
    node: str
    changed: bool
    dry_run: bool
    commands: list[str] = field(default_factory=list)
    error: str | None = None


def apply_host(inv: Inventory, runner: Runner, node: str, dry_run: bool) -> HostApply:
    from .collect import collect_host
    h = inv.hosts[node]
    st = collect_host(inv, runner, node)
    if not st.reachable:
        return HostApply(node, False, dry_run, error=st.error)
    cmds: list[str] = []
    intfs = st.get("interfaces").data or {}
    intf = intfs.get(h.interface)
    if intf is None:
        return HostApply(node, False, dry_run, error=f"{h.interface} missing")
    if not intf.admin_up:
        cmds.append(f"ip link set {h.interface} up")
    if str(h.ip) not in intf.addresses:
        cmds.append(f"ip addr replace {h.ip} dev {h.interface}")
    default = st.get("default_route").data
    if not default or default.get("gateway") != str(h.gateway) or default.get("dev") != h.interface:
        cmds.append(f"ip route replace default via {h.gateway} dev {h.interface}")
    if dry_run or not cmds:
        return HostApply(node, False, dry_run, cmds)
    res = runner.sh(inv.container(node), " && ".join(cmds))
    return HostApply(node, True, False, cmds, None if res.ok else res.stderr.strip())


def rollback(inv: Inventory, runner: Runner, node: str, backup: Path) -> tuple[bool, str]:
    """Load a saved running-config backup into a router (documented rollback)."""
    content = backup.read_text()
    target = "/tmp/netlab-rollback.conf"
    res = runner.run(inv.container(node), ["sh", "-c", f"cat > {shlex.quote(target)}"], input=content)
    if not res.ok:
        return False, res.stderr
    return reload_from(inv, runner, node, target)
