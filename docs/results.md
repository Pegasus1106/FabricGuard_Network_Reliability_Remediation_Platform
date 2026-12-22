# Measured results

All numbers come from three campaigns run on 2026-12-22 on one MacBook Pro
(Apple silicon, Docker Desktop 29.8, 10 CPUs and 7.7 GiB visible to Docker),
FRR 10.2.1. Each campaign directory holds `meta.json` (config, timers, image
digests, git commit), `trials.jsonl` (raw, one line per trial), `trials.csv`
and `summary.md`.

| Campaign | Scenarios | Duration | Git commit |
|---|---|---|---|
| `results/experiments/20261222T073945.534Z-bgp` | link_down, daemon_stop, prefix_filter, netem, collector_stop | 26.2 min | 8c8241c |
| `results/experiments/20261222T080608.780Z-bgp` | link_down_remote | 5.0 min | 657c335 (marked `-dirty` only because the first campaign's result files were not yet committed) |
| `results/experiments/20261222T081106.804Z-ospf` | ospf_link_down | 5.8 min | 657c335 (same) |

The `git_commit` field inside each `meta.json` holds the ID the commit had
when the campaign ran (`e49a6c8` and `01235b3`). The repository history was
later rewritten to update author metadata, which changed the IDs to the ones in
the table. The code is the same.

`link_down_remote` was added after the first campaign, so it has its own
directory. `make experiment` now runs it together with the other five.

Definitions are in [methodology.md](methodology.md). Values are **median / p95 /
worst case** over 10 trials. p95 uses nearest rank, so with n = 10 it equals
the worst case. Times are in seconds.

## Summary

| Scenario | Recovered | Detection | Native convergence | Restoration | Repair | Lost probes (both directions) | Restored by |
|---|---|---|---|---|---|---|---|
| link_down (leaf1 eth1) | 10/10 | 0.303 / 0.331 / 0.331 | 0.000 / 0.000 / 0.000 | 19.87 / 19.98 / 19.98 | 4.40 / 4.48 / 4.48 | 0 / 0 / 0 | remediation |
| link_down_remote (spine1 eth2) | 10/10 | 0.359 / 0.385 / 0.385 | 0.136 / 0.158 / 0.158 | 19.74 / 19.99 / 19.99 | 4.42 / 4.63 / 4.63 | 4 / 6 / 6 | remediation |
| daemon_stop (bgpd on spine1) | 10/10 | 0.424 / 0.474 / 0.474 | 0.102 / 0.129 / 0.129 | 24.87 / 25.07 / 25.07 | 9.48 / 9.56 / 9.56 | 2 / 4 / 4 | remediation |
| prefix_filter (leaf2 export typo) | 10/10 | 6.618 / 6.915 / 6.915 | no alternate path | 26.97 / 27.10 / 27.10 | 10.61 / 10.64 / 10.64 | 748.5 / 754 / 754 | remediation |
| netem (50 ms, 20 % loss, host1 eth1) | 10/10 | 0.412 / 0.438 / 0.438 | n/a (routing healthy) | 15.80 / 15.84 / 15.84 | 0.34 / 0.39 / 0.39 | 120 / 138 / 138 | harness |
| collector_stop | 10/10 | 4.965 / 5.237 / 5.237 | n/a | 19.88 / 20.62 / 20.62 | 4.42 / 5.24 / 5.24 | 0 / 0 / 0 | harness |
| ospf_link_down (r1 eth1) | 10/10 | 0.326 / 0.351 / 0.351 | 0.000 / 0.000 / 0.000 | 24.53 / 24.79 / 24.79 | 9.05 / 9.31 / 9.31 | 0 / 0 / 0 | remediation |

Restoration includes the deliberate 15 s hold. Repair is the part after the
restore action started.

## What the numbers show

**Native failover (FRR, no automation involved).**
- `link_down`: zero probes lost in all 10 trials. The probe flows were
  hashed onto spine1 (host1->host2) and spine2 (host2->host1) before the
  fault (`paths_before`). Downing leaf1 eth1 removes that next hop from
  leaf1's FIB at once. The local ECMP partner is already installed, so no
  probe at 50 ms spacing was lost. That only shows the outage was shorter
  than one probe interval. It does not prove a zero-length outage.
- `link_down_remote`: the same failure one hop away (spine1-leaf2) cost
  4-6 probes and 0.12-0.16 s. leaf1 still sent host1->host2 traffic to
  spine1 until spine1's BGP withdraw arrived and leaf1 reprogrammed its
  ECMP group. This is the difference between local repair and
  control-plane convergence.
- `daemon_stop`: 2-4 probes and 0.08-0.13 s. bgpd closes its sessions as it
  exits ("Peer closed the session" in leaf1's log), so the leaves withdraw
  spine1's paths without waiting for the 9 s hold timer.
- `ospf_link_down`: zero loss. r1 recomputes SPF immediately on the
  interface event (initial SPF delay 0 ms) and switches to the 3-hop path
  via r3.

**Automation.**
- Repair after restoring a link took about 4.4 s (BGP) and about 9.1 s (OSPF).
  Most of that is protocol re-establishment plus the validator's poll
  cycle, not the action itself (`ip link set up` returns in milliseconds).
  For BGP the new session must reach Established and rebuild the ECMP
  group. For OSPF the adjacency must reach Full and SPF must move r1 back to
  the direct path. The validator requires the intended next hops, not just
  a route.
- Repair after a bgpd restart took about 9.5 s. In trial 2, spine1's log
  shows bgpd back at 07:45:41.2, the sessions Up at 07:45:45.2, and
  End-of-RIB at 07:45:46.3. The rest is the validator confirming.
- Every remediated trial needed exactly one attempt. None reached the
  bounded-retry limit. That path is covered by
  `test_bounded_retries_when_fix_fails`, not by these experiments.

**Detection.**
- About 0.3-0.45 s for faults visible in a single poll. That is the cost of one
  collection cycle over `docker exec` on Docker Desktop.
- `prefix_filter` takes 5.2-6.9 s. The prefix-list edit only takes effect
  after FRR's 5 s route-map delay timer. A packet capture shows the withdraw
  5.07 s after the edit ([packet-analysis.md](packet-analysis.md)). The two
  clusters (about 5.2 s and about 6.9 s) are the poll cycle catching it on
  one poll or the next.
- `collector_stop`: about 5 s, the Prometheus scrape interval. `up` only
  becomes 0 at the next failed scrape.

**Diagnosis evaluation** (deterministic classifier, scored against the
injected fault):

| Scenario | Correct at first detection | Correct under sustained fault |
|---|---|---|
| link_down, link_down_remote, daemon_stop, netem, collector_stop, ospf_link_down | 10/10 each | 10/10 each |
| prefix_filter | **6/10** | 10/10 |

The 4 wrong first classifications were all `dataplane_degradation`. In those
polls the probe burst caught the moment of withdrawal (e.g. "4/5 replies"),
while the route table read in the same poll still had the route. The
evidence was genuinely incomplete. Once the routes were gone, the classifier
said `route_policy` in every trial. These misclassifications are kept in the
data.

**Monitoring distinguishes collector failure from network failure.** In all
10 `collector_stop` trials, direct validation during the outage found the
network healthy (`network_healthy_during_collector_outage: true`), and no
network or data-plane alert fired. `NetlabCollectorDown` had fired by the
15 s check in only 1 of 10 trials. With a 5 s scrape, 5 s rule evaluation and
`for: 10s`, it is expected to fire about 15-20 s after the stop (firing time
was not measured separately). That is visible in
`docs/screenshots/03-collector-down.png`, taken 35 s after stopping the
exporter.

## Reading the raw data

Each line of `trials.jsonl` is one trial, including failed ones. The fields
used above:

| Field | Meaning |
|---|---|
| `fault_time`, `fault_ts` | when the fault was injected (lab clock) |
| `detection_s`, `detected_by` | detection time and the checks that first failed |
| `convergence_s` | native FRR convergence (slower probe direction); `null` = no alternate path |
| `restoration_s`, `repair_s` | fault to stable health; restore start to stable health |
| `probe.sent`, `probe.lost`, `probe.per_probe` | probe counts, total and per direction |
| `paths_before` | which spine each probe flow used before the fault |
| `remediation.actions`, `remediation.backups` | what the remediation engine did, and the config backups it took |
| `diagnosis`, `diagnosis_under_fault` | classifier output at detection and at the end of the hold |
| `notes`, `status` | anything unusual; `ok`, `recovery_failed`, `baseline_failed` or `error` |

Example: list every trial's convergence for one scenario.

```bash
python3 -c "
import json
for l in open('results/experiments/20261222T080608.780Z-bgp/trials.jsonl'):
    t = json.loads(l); print(t['trial'], t['convergence_s'], t['probe']['lost'])"
```

`trials.csv` has the same main fields for spreadsheets. To recompute a
summary from the raw data: `.venv/bin/python -m netlab report <campaign dir>`.

## Reproducing these results

The full step-by-step procedure is in the README under
[Replicating the results](../README.md#replicating-the-results). In short:

```bash
make venv images unit check-generated     # install; expect 112 passed
make deploy ospf-deploy monitoring-up     # both labs plus monitoring
sleep 20
.venv/bin/python -m netlab validate                         # expect 88 pass
.venv/bin/python -m netlab -i inventory/ospf.yml validate   # expect 81 pass
make experiment                           # 6 BGP scenarios x 10, about 31 min
make ospf-experiment                      # 10 OSPF trials, about 6 min
make versions                             # record your environment
```

The published runs used these settings. Change any of them and the numbers
change too:

- Both labs and the monitoring stack were running for every campaign.
- Experiment defaults: probes every 50 ms, a detector poll every 0.5 s, the
  fault held for 15 s, and a 5 s observation window.
- Timers: BGP 3/9 s, OSPF hello/dead 1/4 s, Prometheus scrape 5 s.

**Expected to match on any machine:** 10/10 recovery, zero probe loss for
the local link failure and the OSPF failure, no alternate path and detection
above 5 s for the prefix filter, and no network alerts during collector-stop.

**Expected to differ:** detection times (they include `docker exec` latency,
which is higher on Docker Desktop than on native Linux), and convergence and
repair times by tens to hundreds of milliseconds.

## Scope of the measurements

- Recovery times are stated at the resolution of the measurement: "0 probes
  lost" means the outage was shorter than the 50 ms probe interval.
- The absolute times are for the recorded platform (Docker Desktop on Apple
  silicon). Detection includes `docker exec` latency, so a native Linux host
  would show lower detection times. The behavior shown is the same on any
  host (see [scope-and-future-work.md](scope-and-future-work.md)).
