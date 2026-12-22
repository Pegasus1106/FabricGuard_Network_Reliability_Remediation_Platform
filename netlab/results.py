"""Timestamped result storage. Every validation, drift, apply and remediation
run writes one JSON document under results/runs/."""
from __future__ import annotations

import dataclasses
import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .render import ROOT

RESULTS = ROOT / "results"


def utc_stamp(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")[:-4] + "Z"


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds")


def git_commit() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                             timeout=5)
        if out.returncode != 0:
            return None
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True,
                               timeout=5).stdout.strip()
        return out.stdout.strip() + ("-dirty" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        return None


def _default(o: Any):
    if dataclasses.is_dataclass(o):
        return dataclasses.asdict(o)
    if isinstance(o, (set, tuple)):
        return list(o)
    if isinstance(o, Path):
        return str(o)
    return str(o)


def to_json(data: Any) -> str:
    return json.dumps(data, indent=2, default=_default, sort_keys=False)


def save_run(kind: str, payload: dict, directory: Path | None = None) -> Path:
    directory = directory or RESULTS / "runs"
    directory.mkdir(parents=True, exist_ok=True)
    stamp = utc_stamp()
    doc = {"kind": kind, "timestamp": stamp, "git_commit": git_commit(), **payload}
    path = directory / f"{stamp}-{kind}.json"
    path.write_text(to_json(doc) + "\n")
    return path
