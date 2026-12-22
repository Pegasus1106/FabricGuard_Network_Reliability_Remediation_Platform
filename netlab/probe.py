"""Continuous timestamped data-plane probe used during experiments.

`ping -D -O` runs inside the source host, pinned to its data interface, and
writes to a file in the container. Every sequence number gets a line: either
a reply or "no answer yet", each stamped with the lab kernel clock.
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass

from . import parsers
from .inventory import Inventory, Probe
from .runner import Runner


@dataclass
class ProbeWindow:
    sent: int
    lost: int
    loss_ratio: float | None
    longest_gap_s: float
    convergence_s: float | None
    first_loss_ts: float | None
    last_loss_ts: float | None
    rtt_avg_ms: float | None


class BackgroundProbe:
    def __init__(self, inv: Inventory, runner: Runner, probe: Probe, interval: float = 0.05, tag: str = "exp"):
        self.inv, self.runner, self.probe, self.interval = inv, runner, probe, interval
        self.host = inv.hosts[probe.source]
        self.log = f"/tmp/netlab-probe-{tag}.log"
        self.pid: str | None = None

    def start(self) -> None:
        cmd = (f"ping -D -O -n -i {self.interval} -W 1 -I {self.host.interface} {self.probe.target}"
               f" > {shlex.quote(self.log)} 2>&1 & echo $!")
        res = self.runner.sh(self.inv.container(self.probe.source), cmd)
        self.pid = res.stdout.strip().splitlines()[-1] if res.ok and res.stdout.strip() else None
        if not self.pid:
            raise RuntimeError(f"could not start probe: {res.stderr}")

    def stop(self) -> list[parsers.ProbeSample]:
        c = self.inv.container(self.probe.source)
        if self.pid:
            self.runner.sh(c, f"kill -INT {self.pid} 2>/dev/null; sleep 0.3")
        res = self.runner.sh(c, f"cat {shlex.quote(self.log)}; rm -f {shlex.quote(self.log)}", timeout=30)
        return parsers.parse_ping_timestamped(res.stdout)


def analyse(samples: list[parsers.ProbeSample], start: float, end: float, fault_ts: float | None,
            fault_end: float | None, interval: float) -> ProbeWindow:
    """Loss over [start, end]; convergence over the fault period [fault_ts, fault_end].

    Convergence time is the time from the fault to the first reply after the
    last lost probe inside the fault period. Zero means no probe was lost at
    this probe interval. None means forwarding never recovered before the
    fault period ended (no working alternate path).
    """
    win = [s for s in samples if start <= s.ts <= end]
    lost = [s for s in win if not s.received]
    rtts = [s.rtt_ms for s in win if s.received and s.rtt_ms is not None]
    longest, run_start = 0.0, None
    for s in win:
        if not s.received and run_start is None:
            run_start = s.ts
        elif s.received and run_start is not None:
            longest = max(longest, s.ts - run_start)
            run_start = None
    if run_start is not None and win:
        longest = max(longest, win[-1].ts - run_start)

    convergence = None
    if fault_ts is not None and fault_end is not None:
        period = [s for s in samples if fault_ts <= s.ts <= fault_end]
        period_lost = [s for s in period if not s.received]
        if not period_lost:
            convergence = 0.0
        else:
            last_loss = period_lost[-1].ts
            after = [s for s in period if s.received and s.ts > last_loss]
            convergence = (after[0].ts - fault_ts) if after else None
    return ProbeWindow(
        sent=len(win), lost=len(lost), loss_ratio=(len(lost) / len(win)) if win else None,
        longest_gap_s=round(longest, 3), convergence_s=None if convergence is None else round(convergence, 3),
        first_loss_ts=lost[0].ts if lost else None, last_loss_ts=lost[-1].ts if lost else None,
        rtt_avg_ms=round(sum(rtts) / len(rtts), 3) if rtts else None,
    )
