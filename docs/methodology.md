# Measurement methodology

This file defines what each number in `results/experiments/*/summary.md` means,
how it is measured, and what affects it. The raw per-trial data in
`trials.jsonl` and `trials.csv` supports every number in the summary.

## Trial procedure (`netlab/experiment.py`)

1. **Baseline.** All validation checks must pass, including probes. If not,
   the harness clears every known fault and retries up to 3 times. A trial
   that cannot reach baseline is recorded as `baseline_failed`, not skipped.
2. **Probes start.** In both directions (host1->host2, host2->host1),
   `ping -D -O -i 0.05 -W 1 -I eth1` runs inside the hosts. `-D` stamps each
   line with the lab kernel clock, and `-O` prints a line for every
   unanswered sequence number.
3. **Pre-fault**: 3 s of probes.
4. **Fault injection.** The command runs as `echo $EPOCHREALTIME; <fault>`
   inside the affected container, so the fault timestamp comes from the same
   clock as the probe timestamps. Only `collector_stop` (a `docker stop` on
   the Docker host) uses the host clock plus a measured offset.
5. **Detection.** The detector polls every 0.5 s (plus collection time,
   about 1 s per poll on Docker Desktop). Each poll runs the full validation
   with a short probe burst (5 pings at 50 ms). The first poll with any
   non-passing check marks detection. For `collector_stop` the detector
   instead queries Prometheus for `up{job="netlab"} == 0`.
6. **Hold.** The fault is held until 15 s after injection. During this time
   only FRR acts, so any recovery seen in the probes is **native** failover.
   At the end of the hold the state is collected and diagnosed again.
7. **Restore.** For `link_down`, `daemon_stop` and `prefix_filter`, the
   netlab remediation engine (`netlab/remediate.py`) restores service. Approval
   is given up front by `--yes` and recorded in each trial. For `netem` and
   `collector_stop`, the remediation engine has no defined action, so the
   harness clears the fault. Each trial records which of the two acted
   (`restored_by`).
8. **Observation window.** All checks (and, for `collector_stop`, Prometheus
   `up == 1`) must pass continuously for 5 s.
9. **Probe analysis.** Covers the interval from fault injection to the end of
   the observation window.

## Measurement definitions

| Measurement | Definition used here | Resolution / error |
|---|---|---|
| Detection time | Fault injection timestamp to the completion of the first detector poll that reports any failing check (or Prometheus `up == 0`). | Bounded below by poll interval plus collection time (about 1-1.5 s per cycle); host-to-lab clock offset is measured per trial, uncertainty recorded as `clock_uncertainty_s` (RTT/2 of a `docker exec`, typically 10-20 ms). |
| Native convergence time | Fault injection to the first successful probe after the last lost probe *within the hold period*, taking the slower of the two directions. `0` means no probe was lost at 50 ms spacing. `null` means at least one direction never recovered before the hold ended (no alternate path). Reported only for scenarios where native failover is expected. | 50 ms probe interval. |
| Restoration time | Fault injection to the **start** of a 5 s window in which every check passes on every poll. It includes the 15 s hold, so it is not a measure of repair speed. | Poll interval. |
| Repair time | Restore-action start to the start of that stable window. This is the part attributable to remediation (or to the harness). | Poll interval. |
| Packet loss | Probes without a reply divided by probes sent, summed over both directions, from fault injection to the end of the observation window. Late replies count as received. | Per-probe; per-direction counts are in `probe.per_probe`. |
| Recovery success | Whether the stable 5 s healthy window was reached within 90 s of the restore start. | |

## Statistics

- Median, p95 and worst case per scenario, computed from the raw values in
  `trials.jsonl` (`netlab/stats.py`).
- Percentiles use the **nearest-rank** method: p95 of n values is the value at
  rank `ceil(0.95 * n)`. With n = 10 that is the 10th value, so **p95 equals the
  worst case**. Ten trials cannot estimate a tail percentile any better. Treat p95
  as a coarse figure and read the raw observations.
- A trial without a value (for example no detection) is counted in `n_missing`
  and excluded from the statistic, never treated as zero.
- Failed trials stay in the data set.

## Native failover versus automation

| Scenario | What restores forwarding during the fault | What restores the full baseline |
|---|---|---|
| link_down | FRR: the leaf1-spine1 session drops when the interface goes down, the ECMP route loses one next hop, and traffic uses spine2. | netlab remediation: `restore_interface` |
| daemon_stop | FRR: bgpd on spine1 sends a NOTIFICATION as it exits, and the leaves withdraw spine1 paths and use spine2. | netlab remediation: `restart_daemon` |
| prefix_filter | Nothing: there is no alternate path to a prefix that is not advertised. | netlab remediation: `restore_config` (frr-reload) |
| netem | Nothing: routing is healthy, the degradation is on the host link. | Harness: removes the qdisc |
| collector_stop | No network impact. | Harness: `docker start netlab-exporter` |

`convergence_s` is only ever FRR's behavior. `repair_s` is the time taken by
the remediation engine or the harness. The summary never adds the two.

## Settings that affect the numbers

| Setting | Value | Where |
|---|---|---|
| BGP keepalive / hold | 3 s / 9 s (FRR `datacenter` defaults) | `inventory/bgp.yml` `timers` |
| BGP connect retry | 5 s | inventory |
| BGP route-map delay timer | 5 s (FRR default). A prefix-list edit takes effect up to 5 s later, which dominates `prefix_filter` detection. | FRR default |
| Fast external failover | on (FRR default). A session on a downed interface is reset immediately, without waiting for the hold timer. | FRR default |
| OSPF hello / dead | 1 s / 4 s | `inventory/ospf.yml` |
| OSPF SPF delay | 0 ms initial, 50 ms min hold, 5000 ms max hold (FRR defaults) | `show ip ospf` |
| Experiment detector poll | 0.5 s sleep + collection time | `ExperimentConfig.poll_interval_s` |
| Probe interval | 50 ms, `-W 1` | `ExperimentConfig.probe_interval_s` |
| Fault hold | 15 s | `--hold` |
| Observation window | 5 s | `--window` |
| Exporter cycle | 5 s; probe burst 10 x 100 ms | `monitoring/docker-compose.yml` |
| Prometheus scrape / rule evaluation | 5 s / 5 s | `monitoring/prometheus/prometheus.yml` |
| Alert `for:` | 5 s routing, 10 s collector-down and data-plane | `alert_rules.yml` |
| netem fault | 50 ms delay, 20 % loss, egress on host1 eth1 | `netlab/faults.py` |
| watchfrr | not running (daemons started directly) | `labs/*/frr-start.sh` |

**About watchfrr.** The stock FRR image runs `watchfrr`, which restarts a
dead daemon within about a second. That is useful in production, but here it
would make "routing daemon stops" a measurement of watchfrr. The lab starts
the daemons without it, so a stopped daemon stays stopped until the
remediation engine starts it. A production design would keep watchfrr and
treat it as another native recovery layer.

**Host resources.** Every campaign records the platform, Docker version, CPUs
and memory visible to Docker, image digests, the inventory digest and the git
commit in `meta.json`. On Docker Desktop for macOS each `docker exec` costs tens
of milliseconds, which sets the floor for detection time. On a native Linux
host the floor is lower, so these numbers should not be compared directly with
measurements taken elsewhere.

**Exporter load.** The monitoring exporter keeps running during the BGP
campaign (the collector scenario needs it). It adds one collection cycle every
5 s.

## Reproducing

```
make deploy monitoring-up
make experiment                         # BGP failure matrix, 10 trials each
make ospf-deploy && make ospf-experiment
python -m netlab report results/experiments/<campaign>
```
