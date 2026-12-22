"""Summarize an experiment campaign from its raw trials.jsonl."""
from __future__ import annotations

import csv
import json
from pathlib import Path

from .stats import describe

METRICS = [
    ("detection_s", "Detection (s)"),
    ("convergence_s", "Native convergence (s)"),
    ("restoration_s", "Restoration (s)"),
    ("repair_s", "Repair after restore start (s)"),
]


def load_trials(path: Path) -> list[dict]:
    path = path / "trials.jsonl" if path.is_dir() else path
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def summarize(trials: list[dict]) -> dict:
    out: dict = {}
    for name in dict.fromkeys(t["scenario"] for t in trials):
        ts = [t for t in trials if t["scenario"] == name]
        s = {"trials": len(ts), "recovered": sum(1 for t in ts if t.get("recovery_success")),
             "diagnosis_correct": sum(1 for t in ts if t.get("diagnosis_correct")),
             "diagnosis_under_fault_correct": sum(1 for t in ts if t.get("diagnosis_under_fault_correct")),
             "detected": sum(1 for t in ts if t.get("detection_s") is not None)}
        for key, _ in METRICS:
            s[key] = describe(t.get(key) for t in ts)
        s["loss_ratio"] = describe((t.get("probe") or {}).get("loss_ratio") for t in ts)
        s["lost_probes"] = describe((t.get("probe") or {}).get("lost") for t in ts)
        s["restored_by"] = sorted({t.get("restored_by", "?") for t in ts})
        out[name] = s
    return out


def _fmt(d: dict) -> str:
    if not d or d.get("n", 0) == 0:
        return "n/a"
    return f"{d['median']} / {d['p95']} / {d['max']} (n={d['n']})"


def to_markdown(summary: dict, meta: dict | None = None) -> str:
    lines = ["# Experiment summary", ""]
    if meta:
        lines += [f"- Inventory: `{meta.get('inventory')}` digest `{meta.get('inventory_digest')}`, "
                  f"git `{meta.get('git_commit')}`",
                  f"- Started {meta.get('started')}, finished {meta.get('finished')}",
                  f"- Host: {meta.get('host', {}).get('platform')}, Docker {meta.get('host', {}).get('docker_server')}, "
                  f"{meta.get('host', {}).get('docker_cpus')} CPUs, "
                  f"{int(meta.get('host', {}).get('docker_mem_bytes') or 0) / 2**30:.1f} GiB visible to Docker",
                  f"- Config: `{json.dumps(meta.get('config'))}`",
                  f"- Timers: `{json.dumps(meta.get('timers'))}`", ""]
    lines += ["Values are median / p95 / worst case. Percentiles use the nearest-rank method; with 10 trials, "
              "p95 equals the worst case. Raw observations are in `trials.jsonl` and `trials.csv`.", "",
              "Diagnosis columns count correct classifications at first detection / under the sustained fault.", "",
              "| Scenario | Trials | Recovered | Detected | Diagnosis correct | Restored by | "
              + " | ".join(label for _, label in METRICS) + " | Probe loss ratio | Lost probes |",
              "|---|---|---|---|---|---|" + "---|" * (len(METRICS) + 2)]
    for name, s in summary.items():
        lines.append(f"| {name} | {s['trials']} | {s['recovered']} | {s['detected']} | {s['diagnosis_correct']} / {s['diagnosis_under_fault_correct']} | "
                     f"{', '.join(s['restored_by'])} | " + " | ".join(_fmt(s[k]) for k, _ in METRICS)
                     + f" | {_fmt(s['loss_ratio'])} | {_fmt(s['lost_probes'])} |")
    return "\n".join(lines) + "\n"


CSV_FIELDS = ["scenario", "trial", "status", "fault_time", "detection_s", "convergence_s", "restoration_s",
              "repair_s", "recovery_success", "probe_sent", "probe_lost", "probe_loss_ratio", "longest_gap_s",
              "diagnosis", "diagnosis_correct", "diagnosis_under_fault", "diagnosis_under_fault_correct",
              "paths_before", "restored_by", "remediation_status", "remediation_actions", "notes"]


def write_csv(trials: list[dict], path: Path) -> None:
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, CSV_FIELDS)
        w.writeheader()
        for t in trials:
            p = t.get("probe") or {}
            r = t.get("remediation") or {}
            w.writerow({
                "scenario": t.get("scenario"), "trial": t.get("trial"), "status": t.get("status"),
                "fault_time": t.get("fault_time"), "detection_s": t.get("detection_s"),
                "convergence_s": t.get("convergence_s"), "restoration_s": t.get("restoration_s"),
                "repair_s": t.get("repair_s"), "recovery_success": t.get("recovery_success"),
                "probe_sent": p.get("sent"), "probe_lost": p.get("lost"), "probe_loss_ratio": p.get("loss_ratio"),
                "longest_gap_s": p.get("longest_gap_s"), "diagnosis": (t.get("diagnosis") or {}).get("label"),
                "diagnosis_correct": t.get("diagnosis_correct"),
                "diagnosis_under_fault": (t.get("diagnosis_under_fault") or {}).get("label"),
                "diagnosis_under_fault_correct": t.get("diagnosis_under_fault_correct"),
                "paths_before": "; ".join(f"{k}: {v}" for k, v in (t.get("paths_before") or {}).items()),
                "restored_by": t.get("restored_by"),
                "remediation_status": r.get("status"), "remediation_actions": ";".join(r.get("actions", [])),
                "notes": "; ".join(t.get("notes", [])) or t.get("error", ""),
            })


def build_report(campaign_dir: Path) -> Path:
    trials = load_trials(campaign_dir)
    meta_path = campaign_dir / "meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else None
    summary = summarize(trials)
    (campaign_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    write_csv(trials, campaign_dir / "trials.csv")
    md = campaign_dir / "summary.md"
    md.write_text(to_markdown(summary, meta))
    return md
