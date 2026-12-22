"""netlab command-line interface.  Run `python -m netlab --help`."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import checks as chk
from . import configsync, intent, render
from .collect import collect
from .diagnose import diagnose
from .inventory import InventoryError, load_inventory
from .results import save_run, to_json
from .runner import DockerRunner

GREEN, RED, YELLOW, RESET = ("\033[32m", "\033[31m", "\033[33m", "\033[0m") if sys.stdout.isatty() else ("",) * 4


def _color(status: str) -> str:
    return {chk.PASS: GREEN, chk.FAIL: RED, chk.UNKNOWN: YELLOW}.get(status, "") + status.upper() + RESET


def _print_checks(results: list[chk.CheckResult], only_problems: bool = False) -> None:
    for r in results:
        if only_problems and r.status == chk.PASS:
            continue
        obs = r.observed if not isinstance(r.observed, list) else ",".join(r.observed)
        print(f"  {_color(r.status):>6}  {r.category:<18} {r.node:<8} {r.item:<28} expected={r.expected} "
              f"observed={obs} {r.detail}".rstrip())


def _confirm(prompt: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        print("refusing to change the lab without approval: re-run interactively or pass --yes")
        return False
    return input(f"{prompt} [y/N] ").strip().lower() in ("y", "yes")


# --------------------------------------------------------------------------- #

def cmd_check_inventory(args) -> int:
    inv = load_inventory(args.inventory)
    print(f"{args.inventory}: OK ({len(inv.routers)} routers, {len(inv.hosts)} hosts, {len(inv.links)} links, "
          f"digest {inv.digest})")
    if inv.protocol == "bgp":
        print("expected BGP sessions:")
        for s in intent.expected_sessions(inv):
            print(f"  {s.node:<7} {s.local_interface} {s.local_ip:<9} -> {s.peer:<7} {s.peer_ip:<9} AS{s.remote_asn}")
    print("expected routes:")
    for e in intent.expected_routes(inv):
        path = " ".join(map(str, e.as_path)) if e.as_path else ""
        via = ",".join(e.via)
        print(f"  {e.node:<7} {e.prefix:<16} {e.protocol} nexthops={e.nexthops or '-'} {('as-path ' + path) if path else ''} "
              f"{('via ' + via) if via else ''}".rstrip())
    return 0


def cmd_generate(args) -> int:
    inv = load_inventory(args.inventory)
    if args.check:
        drift = render.file_drift(inv)
        for d in drift:
            print(f"  DRIFT {d['file']}: {d['problem']}")
        print("generated files match the inventory" if not drift else "generated files are out of date: run `make generate`")
        return 1 if drift else 0
    changed = [w for w in render.write_lab(inv) if w.changed]
    for w in changed:
        print(f"  wrote {w.path.relative_to(render.ROOT)}")
    print(f"{inv.name}: {len(changed)} file(s) changed")
    return 0


def cmd_collect(args) -> int:
    inv = load_inventory(args.inventory)
    snap = collect(inv, DockerRunner(), probes=not args.no_probes)
    if args.json:
        print(to_json(snap.to_dict()))
    else:
        for node, st in snap.nodes.items():
            secs = ", ".join(f"{k}={'ok' if v.ok else 'ERR'}" for k, v in st.sections.items())
            print(f"  {node:<8} reachable={st.reachable} {secs} {st.error or ''}")
        for name, p in snap.probes.items():
            s = p.summary
            print(f"  probe {name}: " + (f"{s.received}/{s.sent} rtt_avg={s.rtt_avg_ms} ms" if s else f"ERROR {p.error}"))
    path = save_run("collect", {"inventory": str(args.inventory), "snapshot": snap.to_dict()})
    print(f"saved {path.relative_to(render.ROOT)}", file=sys.stderr)
    return 0


def cmd_validate(args) -> int:
    inv = load_inventory(args.inventory)
    snap = collect(inv, DockerRunner(), probes=not args.no_probes)
    results = chk.run_checks(inv, snap, chk.Thresholds(args.max_loss, args.max_rtt_ms),
                             include_probes=not args.no_probes)
    _print_checks(results, only_problems=args.problems)
    s = chk.summarize(results)
    print(f"\n{inv.name}: {s['pass']} pass, {s['fail']} fail, {s['unknown']} unknown "
          f"(collected in {snap.duration_s:.2f}s)")
    path = save_run("validate", {"inventory": str(args.inventory), "inventory_digest": inv.digest,
                                 "summary": s, "checks": [r.to_dict() for r in results],
                                 "snapshot": snap.to_dict()})
    print(f"saved {path.relative_to(render.ROOT)}")
    return 0 if chk.healthy(results) else 1


def cmd_drift(args) -> int:
    inv = load_inventory(args.inventory)
    runner = DockerRunner()
    file_d = render.file_drift(inv)
    diffs = configsync.all_diffs(inv, runner)
    snap = collect(inv, runner, probes=False)
    state = [r for r in chk.run_checks(inv, snap, include_probes=False) if r.status != chk.PASS]
    print("generated files vs inventory:", "in sync" if not file_d else f"{len(file_d)} differ")
    for d in file_d:
        print(f"  {d['file']}: {d['problem']}")
    print("running config vs intended config:")
    for node, d in sorted(diffs.items()):
        if not d.ok:
            print(f"  {node}: {_color(chk.UNKNOWN)} {d.error}")
        elif d.in_sync:
            print(f"  {node}: in sync")
        else:
            print(f"  {node}: {_color(chk.FAIL)}\n" + "\n".join(f"      {l}" for l in d.diff.as_text().splitlines()))
    print("observed state vs intended state:", "in sync" if not state else "")
    _print_checks(state)
    drifted = bool(file_d or state or any(not d.in_sync for d in diffs.values()))
    path = save_run("drift", {"inventory": str(args.inventory), "file_drift": file_d,
                              "config_drift": {n: {"ok": d.ok, "error": d.error,
                                                   "delete": d.diff.to_delete if d.diff else None,
                                                   "add": d.diff.to_add if d.diff else None} for n, d in diffs.items()},
                              "state_drift": [r.to_dict() for r in state]})
    print(f"saved {path.relative_to(render.ROOT)}")
    return 1 if drifted else 0


def cmd_apply(args) -> int:
    inv = load_inventory(args.inventory)
    runner = DockerRunner()
    file_d = render.file_drift(inv)
    if file_d:
        print("generated files are out of date with the inventory; run `make generate` first")
        return 2
    previews = [configsync.apply_router(inv, runner, n, dry_run=True) for n in inv.routers]
    host_previews = [configsync.apply_host(inv, runner, h, dry_run=True) for h in inv.hosts]
    pending = [p for p in previews if p.diff] + [h for h in host_previews if h.commands]
    for p in previews:
        if p.error:
            print(f"  {p.node}: ERROR {p.error}")
        elif p.diff:
            print(f"  {p.node}: changes\n" + "\n".join(f"      {l}" for l in p.diff.splitlines()))
        else:
            print(f"  {p.node}: no change")
    for h in host_previews:
        print(f"  {h.node}: " + ("; ".join(h.commands) if h.commands else "no change") + (f" ERROR {h.error}" if h.error else ""))
    if not pending:
        print("nothing to apply; running state already matches intent")
        save_run("apply", {"inventory": str(args.inventory), "changed": [], "dry_run": args.dry_run})
        return 0
    if args.dry_run or not _confirm(f"apply {len(pending)} change set(s)?", args.yes):
        save_run("apply", {"inventory": str(args.inventory), "dry_run": True,
                           "pending": [p.__dict__ for p in previews] + [h.__dict__ for h in host_previews]})
        return 0
    applied = [configsync.apply_router(inv, runner, p.node, dry_run=False) for p in previews if p.diff]
    applied_hosts = [configsync.apply_host(inv, runner, h.node, dry_run=False) for h in host_previews if h.commands]
    for a in applied:
        print(f"  {a.node}: applied, backup {a.backup}, in sync afterwards: {a.verified_in_sync}"
              + (f" ERROR {a.error}" if a.error else ""))
    for h in applied_hosts:
        print(f"  {h.node}: applied {'; '.join(h.commands)}" + (f" ERROR {h.error}" if h.error else ""))
    save_run("apply", {"inventory": str(args.inventory), "dry_run": False,
                       "applied": [a.__dict__ for a in applied] + [h.__dict__ for h in applied_hosts]})
    return 0 if all(a.verified_in_sync and not a.error for a in applied) and all(not h.error for h in applied_hosts) else 1


def cmd_remediate(args) -> int:
    from .remediate import remediate
    inv = load_inventory(args.inventory)

    def approve(actions):
        return _confirm(f"execute {len(actions)} action(s) above?", args.yes)

    outcome = remediate(inv, DockerRunner(), dry_run=args.dry_run, approve=approve, max_attempts=args.max_attempts,
                        settle_timeout=args.settle_timeout)
    path = save_run("remediation", {"inventory": str(args.inventory), "outcome": outcome.to_dict()})
    print(f"outcome: {outcome.status} (saved {path.relative_to(render.ROOT)})")
    return 0 if outcome.status in ("healthy", "remediated", "dry_run") else 1


def cmd_rollback(args) -> int:
    inv = load_inventory(args.inventory)
    backup = Path(args.backup)
    if not backup.exists():
        print(f"backup {backup} not found")
        return 2
    print(f"rollback {args.node} to {backup}:")
    print(backup.read_text())
    if not _confirm("load this configuration?", args.yes):
        return 1
    ok, log = configsync.rollback(inv, DockerRunner(), args.node, backup)
    print(log[-1000:])
    save_run("rollback", {"node": args.node, "backup": str(backup), "ok": ok})
    print("rollback", "succeeded" if ok else "FAILED", "- run `netlab validate` and `netlab drift` next")
    return 0 if ok else 1


def cmd_fault(args) -> int:
    from .faults import scenarios
    inv = load_inventory(args.inventory)
    sc = scenarios(inv)
    if args.scenario not in sc:
        print(f"unknown scenario; choose from {sorted(sc)}")
        return 2
    s = sc[args.scenario]
    runner = DockerRunner()
    if args.action == "inject":
        if not _confirm(f"inject '{s.description}'?", args.yes):
            return 1
        inj = s.inject(inv, runner)
        print(f"injected {s.name} on {s.node}: {inj.detail} at lab_ts={inj.lab_ts} ok={inj.ok}")
        save_run("fault", {"action": "inject", **inj.__dict__})
    else:
        s.clear(inv, runner)
        print(f"cleared {s.name}")
        save_run("fault", {"action": "clear", "scenario": s.name})
    return 0


def cmd_diagnose(args) -> int:
    from .experiment import collector_up
    inv = load_inventory(args.inventory)
    snap = collect(inv, DockerRunner())
    results = chk.run_checks(inv, snap)
    up = collector_up(args.prometheus) if args.prometheus else None
    d = diagnose(results, collector_up=up)
    print(f"diagnosis: {d.label}\n{d.summary}\n\nevidence:")
    for e in d.evidence:
        print(f"  - {e}")
    if d.next_steps:
        print("next steps:")
        for s in d.next_steps:
            print(f"  $ {s.replace('<lab>', inv.name)}")
    save_run("diagnose", {"diagnosis": d.__dict__, "collector_up": up, "checks": [r.to_dict() for r in results]})
    return 0


def cmd_explain_route(args) -> int:
    inv = load_inventory(args.inventory)
    runner = DockerRunner()
    exp = [e for e in intent.expected_routes(inv) if e.node == args.node and e.prefix == args.prefix]
    if exp:
        e = exp[0]
        print(f"intent: {e.node} should install {e.prefix} via {e.protocol}, {e.nexthops or 'any'} next hop(s)"
              + (f", AS path {' '.join(map(str, e.as_path))} learned from {', '.join(e.via)}" if e.as_path else ""))
    else:
        print(f"intent: no expected route for {args.prefix} on {args.node}")
    if inv.protocol == "bgp":
        res = runner.vtysh(inv.container(args.node), f"show bgp ipv4 unicast {args.prefix} json")
        try:
            data = json.loads(res.stdout)
        except json.JSONDecodeError:
            print(f"observed: cannot parse BGP output: {res.stdout.strip()[:200]}")
            return 1
        paths = data.get("paths", [])
        print(f"observed: {len(paths)} BGP path(s) in the RIB")
        for p in paths:
            flags = []
            if p.get("bestpath", {}).get("overall"):
                flags.append("best")
            if p.get("multipath"):
                flags.append("multipath")
            nh = (p.get("nexthops") or [{}])[0].get("ip")
            print(f"  as-path [{p.get('aspath', {}).get('string', '')}] next-hop {nh} from {p.get('peer', {}).get('peerId')}"
                  f" {' '.join(flags)} {p.get('bestpath', {}).get('selectionReason', '')}".rstrip())
    res = runner.run(inv.container(args.node), ["ip", "route", "show", args.prefix])
    print("kernel FIB:\n  " + (res.stdout.strip().replace("\n", "\n  ") or "(no entry)"))
    return 0


def cmd_experiment(args) -> int:
    from .experiment import ExperimentConfig, run_campaign
    from .report import build_report
    inv = load_inventory(args.inventory)
    cfg = ExperimentConfig(trials=args.trials, hold_s=args.hold, prometheus_url=args.prometheus,
                           observation_window_s=args.window)
    print(f"running {args.scenarios} x {args.trials} trials on {inv.name}. This changes the lab; "
          "remediation actions inside trials are pre-approved by this command.")
    if not _confirm("continue?", args.yes):
        return 1
    out = run_campaign(inv, DockerRunner(), args.scenarios, cfg)
    md = build_report(out)
    print(md.read_text())
    print(f"raw results: {out.relative_to(render.ROOT)}")
    return 0


def cmd_report(args) -> int:
    from .report import build_report
    md = build_report(Path(args.campaign))
    print(md.read_text())
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="netlab", description="Network reliability lab tooling")
    ap.add_argument("-i", "--inventory", default=os.environ.get("NETLAB_INVENTORY", "inventory/bgp.yml"))
    sub = ap.add_subparsers(dest="command", required=True)

    sub.add_parser("check-inventory", help="validate the inventory and print derived intent").set_defaults(fn=cmd_check_inventory)
    p = sub.add_parser("generate", help="render configs and topology")
    p.add_argument("--check", action="store_true", help="only report whether generated files are current")
    p.set_defaults(fn=cmd_generate)
    p = sub.add_parser("collect", help="collect structured state")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-probes", action="store_true")
    p.set_defaults(fn=cmd_collect)
    p = sub.add_parser("validate", help="compare observed with intended state")
    p.add_argument("--no-probes", action="store_true")
    p.add_argument("--problems", action="store_true", help="only print non-passing checks")
    p.add_argument("--max-loss", type=float, default=0.0)
    p.add_argument("--max-rtt-ms", type=float, default=20.0)
    p.set_defaults(fn=cmd_validate)
    sub.add_parser("drift", help="file, config, and state drift report").set_defaults(fn=cmd_drift)
    p = sub.add_parser("apply", help="push intended config (idempotent)")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--yes", action="store_true", help="approve without prompting")
    p.set_defaults(fn=cmd_apply)
    p = sub.add_parser("remediate", help="plan and run bounded recovery actions")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--max-attempts", type=int, default=3)
    p.add_argument("--settle-timeout", type=float, default=30.0)
    p.set_defaults(fn=cmd_remediate)
    p = sub.add_parser("rollback", help="load a saved running-config backup")
    p.add_argument("--node", required=True)
    p.add_argument("--backup", required=True)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_rollback)
    p = sub.add_parser("fault", help="inject or clear one failure scenario by hand")
    p.add_argument("action", choices=["inject", "clear"])
    p.add_argument("scenario")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_fault)
    p = sub.add_parser("diagnose", help="evidence-based fault classification")
    p.add_argument("--prometheus", default="http://localhost:9090")
    p.set_defaults(fn=cmd_diagnose)
    p = sub.add_parser("explain-route", help="intent vs RIB vs FIB for one prefix")
    p.add_argument("node")
    p.add_argument("prefix")
    p.set_defaults(fn=cmd_explain_route)
    p = sub.add_parser("experiment", help="run failure-matrix trials")
    p.add_argument("--scenarios", nargs="+", default=["link_down", "link_down_remote", "daemon_stop", "prefix_filter", "netem", "collector_stop"])
    p.add_argument("--trials", type=int, default=10)
    p.add_argument("--hold", type=float, default=15.0, help="seconds the fault is held before restoring")
    p.add_argument("--window", type=float, default=5.0, help="observation window for restoration (s)")
    p.add_argument("--prometheus", default="http://localhost:9090")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_experiment)
    p = sub.add_parser("report", help="rebuild summary for an experiment directory")
    p.add_argument("campaign")
    p.set_defaults(fn=cmd_report)
    p = sub.add_parser("exporter", help="run the Prometheus exporter")
    p.add_argument("--port", type=int, default=9108)
    p.add_argument("--interval", type=float, default=5.0)
    p.set_defaults(fn=None)
    return ap


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.command == "exporter":
        from .exporter import main as exporter_main
        return exporter_main(["--inventory", args.inventory, "--port", str(args.port), "--interval", str(args.interval)]) or 0
    try:
        return args.fn(args)
    except InventoryError as exc:
        print(exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
