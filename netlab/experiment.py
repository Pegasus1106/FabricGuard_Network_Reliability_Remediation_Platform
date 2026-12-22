"""Failure-matrix experiment runner.

One trial:
  1. verify the baseline (all checks pass); restore it first if needed
  2. start 50 ms timestamped probes in both directions on the data plane
  3. inject the fault (lab-clock timestamp recorded inside the container)
  4. poll the detector until it reports the fault           -> detection time
  5. hold the fault so FRR's native failover can be observed -> convergence time
  6. restore: remediation engine, or the harness for faults with no defined
     automated action (netem, collector)
  7. wait until all checks pass for the observation window   -> restoration time
  8. stop the probes and compute packet loss over the trial window

Every trial is appended to trials.jsonl, including failed ones.
"""
from __future__ import annotations

import json
import platform
import subprocess
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from . import checks as chk
from .collect import collect
from .diagnose import EXPECTED_LABEL, diagnose
from .faults import Scenario, scenarios
from .inventory import Inventory
from .probe import BackgroundProbe, analyse
from .remediate import remediate
from .results import RESULTS, git_commit, iso, utc_stamp
from .runner import Runner


@dataclass
class ExperimentConfig:
    trials: int = 10
    pre_fault_s: float = 3.0
    hold_s: float = 15.0
    detect_timeout_s: float = 30.0
    poll_interval_s: float = 0.5
    observation_window_s: float = 5.0
    restore_timeout_s: float = 90.0
    probe_interval_s: float = 0.05
    prometheus_url: str = "http://localhost:9090"
    max_remediation_attempts: int = 3


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def clock_offset(inv: Inventory, runner: Runner, node: str, samples: int = 5) -> tuple[float, float]:
    """Estimate lab_clock - host_clock. Returns (offset_s, uncertainty_s = rtt/2)."""
    best = None
    for _ in range(samples):
        t0 = time.time()
        res = runner.sh(inv.container(node), "echo $EPOCHREALTIME")
        t1 = time.time()
        try:
            lab = float(res.stdout.strip())
        except ValueError:
            continue
        rtt = t1 - t0
        if best is None or rtt < best[1]:
            best = (lab - (t0 + t1) / 2, rtt)
    if best is None:
        raise RuntimeError("cannot read lab clock")
    return best[0], best[1] / 2


def prom_query(url: str, query: str, timeout: float = 3.0) -> list[dict] | None:
    try:
        q = urllib.parse.urlencode({"query": query})
        with urllib.request.urlopen(f"{url}/api/v1/query?{q}", timeout=timeout) as resp:
            data = json.load(resp)
        return data["data"]["result"] if data.get("status") == "success" else None
    except (OSError, ValueError, KeyError):
        return None


def collector_up(url: str) -> bool | None:
    res = prom_query(url, 'up{job="netlab"}')
    if res is None:
        return None
    return bool(res) and all(r["value"][1] == "1" for r in res)


def firing_alerts(url: str) -> list[str]:
    res = prom_query(url, 'ALERTS{alertstate="firing"}') or []
    return sorted({r["metric"].get("alertname", "?") for r in res})


def flow_paths(inv: Inventory, runner: Runner) -> dict[str, str]:
    """Record which next hop each probe flow uses at its first-hop router."""
    out = {}
    for p in inv.probes:
        h = inv.hosts[p.source]
        res = runner.run(inv.container(h.router), ["ip", "-j", "route", "get", str(p.target), "from", str(h.ip.ip),
                                                   "iif", inv.link_between(h.name, h.router).end(h.router).interface])
        try:
            r = json.loads(res.stdout)[0]
            out[p.name] = f"{h.router} -> {r.get('gateway')} dev {r.get('dev')}"
        except (ValueError, IndexError, KeyError):
            out[p.name] = f"unknown ({res.stderr.strip()[:80]})"
    return out


def quick_checks(inv: Inventory, runner: Runner) -> list[chk.CheckResult]:
    snap = collect(inv, runner, probe_count=5, probe_interval=0.05)
    return chk.run_checks(inv, snap)


def lab_metadata(inv: Inventory, cfg: ExperimentConfig) -> dict:
    def sh(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None
    images = {}
    for img in sorted({inv.router_image, inv.host_image}):
        images[img] = sh(["docker", "image", "inspect", "--format", "{{index .RepoDigests 0}}", img])
    return {
        "inventory": str(inv.path.name), "inventory_digest": inv.digest, "git_commit": git_commit(),
        "config": asdict(cfg), "timers": inv.timers, "images": images,
        "host": {"platform": platform.platform(), "python": platform.python_version(),
                 "docker_server": sh(["docker", "version", "--format", "{{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}"]),
                 "docker_cpus": sh(["docker", "info", "--format", "{{.NCPU}}"]),
                 "docker_mem_bytes": sh(["docker", "info", "--format", "{{.MemTotal}}"])},
    }


def ensure_baseline(inv: Inventory, runner: Runner, all_scenarios: dict[str, Scenario], cfg: ExperimentConfig,
                    log: Callable[[str], None], need_collector: bool) -> tuple[bool, list[str]]:
    for attempt in range(3):
        res = quick_checks(inv, runner)
        failing = [r.id for r in res if r.status != chk.PASS]
        coll_ok = True if not need_collector else collector_up(cfg.prometheus_url) is True
        if not failing and coll_ok:
            return True, []
        log(f"  baseline not healthy (attempt {attempt + 1}): {failing[:6]} collector_ok={coll_ok}; clearing faults")
        for s in all_scenarios.values():
            if s.name == "collector_stop" and not need_collector:
                continue
            s.clear(inv, runner)
        time.sleep(5)
    return False, failing


# --------------------------------------------------------------------------- #
# trial
# --------------------------------------------------------------------------- #

def run_trial(inv: Inventory, runner: Runner, scen: Scenario, all_scenarios: dict[str, Scenario], n: int,
              cfg: ExperimentConfig, log: Callable[[str], None]) -> dict:
    is_collector = scen.name == "collector_stop"
    rec: dict = {"scenario": scen.name, "trial": n, "description": scen.description, "fault_node": scen.node,
                 "fault_target": scen.target, "restored_by": scen.restored_by,
                 "native_failover_expected": scen.native_failover_expected, "status": "ok", "notes": []}
    ok, failing = ensure_baseline(inv, runner, all_scenarios, cfg, log, need_collector=is_collector)
    if not ok:
        rec.update(status="baseline_failed", baseline_failing=failing, recovery_success=False)
        return rec

    offset, unc = clock_offset(inv, runner, inv.probes[0].source)
    rec["clock_offset_s"], rec["clock_uncertainty_s"] = round(offset, 4), round(unc, 4)
    lab_now = lambda: time.time() + offset  # noqa: E731

    rec["paths_before"] = flow_paths(inv, runner)
    probes = [BackgroundProbe(inv, runner, p, cfg.probe_interval_s, tag=f"{scen.name}-{n}-{i}")
              for i, p in enumerate(inv.probes)]
    for bp in probes:
        bp.start()
    probe_start = lab_now()
    time.sleep(cfg.pre_fault_s)

    inj = scen.inject(inv, runner)
    fault_ts = inj.lab_ts if inj.lab_ts is not None else inj.host_ts + offset
    rec.update(fault_ts=fault_ts, fault_time=iso(fault_ts), fault_detail=inj.detail, inject_ok=inj.ok,
               fault_ts_source="lab_clock" if inj.lab_ts is not None else "host_clock+offset")
    if not inj.ok:
        rec["notes"].append(f"injection reported an error: {inj.output}")

    # ---- detection ------------------------------------------------------
    detect_ts, detected_by, diag = None, None, None
    deadline = time.time() + cfg.detect_timeout_s
    network_ok_during_fault = None
    while time.time() < deadline:
        if is_collector:
            up = collector_up(cfg.prometheus_url)
            if up is False:
                detect_ts, detected_by = lab_now(), ['prometheus up{job="netlab"} == 0']
                res = quick_checks(inv, runner)
                network_ok_during_fault = chk.healthy(res)
                diag = diagnose(res, collector_up=False)
                break
        else:
            res = quick_checks(inv, runner)
            failing = [r for r in res if r.status != chk.PASS]
            if failing:
                detect_ts, detected_by = lab_now(), [r.id for r in failing]
                diag = diagnose(res)
                break
        time.sleep(cfg.poll_interval_s)
    rec["detect_ts"] = detect_ts
    rec["detection_s"] = round(detect_ts - fault_ts, 3) if detect_ts else None
    rec["detected_by"] = (detected_by or [])[:12]
    if diag:
        rec["diagnosis"] = {"label": diag.label, "summary": diag.summary, "evidence": diag.evidence[:12]}
        rec["diagnosis_correct"] = diag.label == EXPECTED_LABEL.get(scen.name)
    if is_collector:
        rec["network_healthy_during_collector_outage"] = network_ok_during_fault

    # ---- hold: observe native behaviour ---------------------------------
    while lab_now() < fault_ts + cfg.hold_s:
        time.sleep(0.2)
    under_fault = quick_checks(inv, runner)
    rec["failing_checks_under_fault"] = [r.id for r in under_fault if r.status != chk.PASS]
    d2 = diagnose(under_fault, collector_up=False if is_collector else None)
    rec["diagnosis_under_fault"] = {"label": d2.label, "summary": d2.summary, "evidence": d2.evidence[:12]}
    rec["diagnosis_under_fault_correct"] = d2.label == EXPECTED_LABEL.get(scen.name)
    if is_collector:
        rec["alerts_firing_under_fault"] = firing_alerts(cfg.prometheus_url)
    fault_end = lab_now()

    # ---- restore ----------------------------------------------------------
    restore_start = lab_now()
    rec["restore_start_ts"] = restore_start
    if scen.restored_by == "remediation":
        outcome = remediate(inv, runner, approve=lambda actions: True, max_attempts=cfg.max_remediation_attempts,
                            settle_timeout=30, log=lambda m: None)
        rec["remediation"] = {"status": outcome.status, "attempts": len(outcome.attempts),
                              "actions": [a["kind"] + ":" + a["node"] + ":" + a["target"]
                                          for at in outcome.attempts for a in at.actions],
                              "backups": outcome.backups}
        rec["approval"] = "pre-approved for this lab experiment run (--yes)"
    else:
        scen.clear(inv, runner)
        rec["remediation"] = {"status": "harness_cleared", "attempts": 0, "actions": [f"clear:{scen.name}"]}

    # ---- restoration: checks must stay green for the observation window --
    streak_start, restored_ts = None, None
    deadline = time.time() + cfg.restore_timeout_s
    while time.time() < deadline:
        res = quick_checks(inv, runner)
        good = chk.healthy(res)
        if good and is_collector:
            good = collector_up(cfg.prometheus_url) is True
        now = lab_now()
        if good:
            streak_start = streak_start or now
            if now - streak_start >= cfg.observation_window_s:
                restored_ts = streak_start
                break
        else:
            streak_start = None
            rec["last_failing_during_restore"] = [r.id for r in res if r.status != chk.PASS][:10]
        time.sleep(cfg.poll_interval_s)
    rec["restored_ts"] = restored_ts
    rec["restoration_s"] = round(restored_ts - fault_ts, 3) if restored_ts else None
    rec["repair_s"] = round(restored_ts - restore_start, 3) if restored_ts else None
    rec["recovery_success"] = restored_ts is not None
    end = lab_now()

    # ---- probe analysis ---------------------------------------------------
    per_probe, total_sent, total_lost, convs = {}, 0, 0, []
    for bp in probes:
        samples = bp.stop()
        w = analyse(samples, fault_ts, end, fault_ts, fault_end, cfg.probe_interval_s)
        pre = analyse(samples, probe_start, fault_ts, None, None, cfg.probe_interval_s)
        per_probe[bp.probe.name] = {"sent": w.sent, "lost": w.lost, "loss_ratio": w.loss_ratio,
                                    "longest_gap_s": w.longest_gap_s, "convergence_s": w.convergence_s,
                                    "rtt_avg_ms": w.rtt_avg_ms, "pre_fault_sent": pre.sent,
                                    "pre_fault_lost": pre.lost}
        total_sent += w.sent
        total_lost += w.lost
        convs.append(w.convergence_s)
    rec["probe"] = {"interval_s": cfg.probe_interval_s, "window": "fault -> end of observation window",
                    "sent": total_sent, "lost": total_lost,
                    "loss_ratio": round(total_lost / total_sent, 4) if total_sent else None,
                    "longest_gap_s": max((p["longest_gap_s"] for p in per_probe.values()), default=None),
                    "per_probe": per_probe}
    if scen.native_failover_expected:
        # convergence is the slowest direction; None if any direction never recovered
        rec["convergence_s"] = None if any(c is None for c in convs) else max(convs)
        if rec["convergence_s"] is None:
            rec["notes"].append("forwarding did not recover during the fault period (no stable alternate path)")
    else:
        rec["convergence_s"] = None
    if not rec["recovery_success"]:
        rec["status"] = "recovery_failed"
    return rec


def run_campaign(inv: Inventory, runner: Runner, scenario_names: list[str], cfg: ExperimentConfig,
                 out_dir: Path | None = None, log: Callable[[str], None] = print) -> Path:
    all_s = scenarios(inv)
    unknown = [s for s in scenario_names if s not in all_s]
    if unknown:
        raise ValueError(f"unknown scenarios {unknown}; available: {sorted(all_s)}")
    out_dir = out_dir or RESULTS / "experiments" / f"{utc_stamp()}-{inv.short_name}"
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = lab_metadata(inv, cfg)
    meta["scenarios"] = {n: {"description": all_s[n].description, "restored_by": all_s[n].restored_by,
                             "native_failover_expected": all_s[n].native_failover_expected} for n in scenario_names}
    meta["started"] = utc_stamp()
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    trials_path = out_dir / "trials.jsonl"
    for name in scenario_names:
        if name == "collector_stop" and collector_up(cfg.prometheus_url) is None:
            log(f"skipping {name}: Prometheus not reachable at {cfg.prometheus_url} (run `make monitoring-up`)")
            continue
        for n in range(1, cfg.trials + 1):
            log(f"[{name}] trial {n}/{cfg.trials}")
            try:
                rec = run_trial(inv, runner, all_s[name], all_s, n, cfg, log)
            except Exception as exc:  # keep going; the failure itself is a result
                rec = {"scenario": name, "trial": n, "status": "error", "error": repr(exc), "recovery_success": False}
                all_s[name].clear(inv, runner)
            with trials_path.open("a") as fh:
                fh.write(json.dumps(rec, default=str) + "\n")
            log(f"    status={rec.get('status')} detect={rec.get('detection_s')} conv={rec.get('convergence_s')} "
                f"restore={rec.get('restoration_s')} loss={rec.get('probe', {}).get('lost')}/{rec.get('probe', {}).get('sent')}"
                f" diag={rec.get('diagnosis', {}).get('label')}")
    meta["finished"] = utc_stamp()
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    return out_dir
