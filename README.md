# Network Reliability and Automated Remediation Lab

A reproducible FRRouting network you can configure from YAML, validate,
monitor, deliberately break, diagnose and recover, with measured results.

- **Two topologies**: an OSPF three-router ring (learning lab) and a BGP
  leaf-spine (2 spines, 2 leaves, 2 hosts, 4 eBGP sessions, ECMP).
- **Declarative inventory**: router configs, the containerlab topology and
  every validation expectation are generated from `inventory/*.yml`.
- **Python tooling** (`netlab/`): inventory validation, config generation,
  structured state collection, intent-vs-observed checks, drift detection,
  idempotent apply, bounded remediation with dry-run/approval/backup/rollback,
  fault injection, an experiment runner and reports.
- **Monitoring**: Prometheus exporter, alert rules that separate collector
  failures from network failures, and a provisioned Grafana dashboard.
- **Failure matrix**: seven scenarios (six on the BGP lab, one on the OSPF
  lab) x 10 trials each, with raw results and median / p95 / worst-case
  summaries. 70 of 70 trials recovered.

Specification: [Meta_Network_Production_Engineer_Project_Specifications.md](Meta_Network_Production_Engineer_Project_Specifications.md)

## Repository layout

```
inventory/            bgp.yml, ospf.yml            - intended state (source of truth)
templates/            Jinja2 templates for FRR config, daemons, topology
labs/{bgp,ospf}/      generated topology + per-router configs (committed, drift-checked)
netlab/               Python package (CLI: python -m netlab)
monitoring/           docker compose: exporter, Prometheus (rules), Grafana (dashboard)
tests/unit            no lab needed (112 tests, real FRR output as fixtures)
tests/integration     against the running labs (12 tests)
results/experiments   raw trial data + summaries per campaign
docs/                 topology, methodology, runbook, incidents, limitations, versions
scripts/              clab wrapper, dashboard builder, version recorder, screenshots
```

## Requirements

- Docker (Linux, or Docker Desktop / OrbStack on macOS). Tested on Docker
  Desktop 29.8 on Apple silicon with 10 CPUs and 8 GB given to Docker. Plan for
  roughly 4 vCPU and 8 GB.
- Python 3.10+.
- containerlab: used natively if installed. Otherwise `scripts/clab.sh` runs
  the pinned `ghcr.io/srl-labs/clab:0.83.0` container, which is how the lab
  runs on macOS.
- No GPU.

Pinned versions and image digests: [docs/VERSIONS.md](docs/VERSIONS.md).

## Setup

```bash
make venv            # .venv with pinned Python deps
make images          # pull pinned images
make generate        # render labs/ from inventory/ (already committed; no-op if current)
make unit            # 112 unit tests, no lab required

make deploy          # BGP leaf-spine lab
make monitoring-up   # exporter :9108, Prometheus :9090, Grafana :3000 (anonymous viewer)
make validate        # all checks must pass
make ospf-deploy     # OSPF ring lab (independent; can run alongside)
make integration     # 12 integration tests against both labs
```

## Teardown

```bash
make monitoring-down
make destroy
make ospf-destroy
```

## Using the tools

```bash
alias netlab='.venv/bin/python -m netlab'
netlab check-inventory                  # validate inventory, print derived sessions/routes
netlab validate [--problems]            # intent vs observed; exit 1 on failure
netlab drift                            # generated files / running config / state drift
netlab apply [--dry-run]                # push intent with frr-reload (idempotent, backs up first)
netlab diagnose                         # evidence-based fault classification
netlab explain-route leaf1 10.10.2.0/24 # intent vs BGP RIB vs kernel FIB
netlab remediate [--dry-run] [--yes]    # bounded recovery actions
netlab rollback --node leaf2 --backup results/backups/<ts>/leaf2.conf
netlab fault inject|clear <scenario>
netlab experiment --trials 10 --yes     # failure matrix
netlab report results/experiments/<campaign>
netlab -i inventory/ospf.yml validate   # any command against the OSPF lab
```

Every command saves a timestamped JSON record under `results/runs/`.

## Results

Measured on 2026-12-22 on a MacBook Pro (Apple silicon, Docker Desktop 29.8,
10 CPUs and 7.7 GiB visible to Docker), FRR 10.2.1. Each value is
**median / worst case** over 10 trials, in seconds. With 10 trials the p95
(nearest-rank method) equals the worst case. Full tables with p95, minimums
and analysis: [docs/results.md](docs/results.md).

| Scenario | Recovered | Detection | Native convergence (FRR) | Repair (after restore started) | Probes lost (of 818-1,758 sent per trial) | Restored by |
|---|---|---|---|---|---|---|
| Link down next to the probe source (leaf1 eth1) | 10/10 | 0.30 / 0.33 | 0 probes lost | 4.40 / 4.48 | 0 / 0 | remediation |
| Link down one hop away (spine1 eth2) | 10/10 | 0.36 / 0.39 | 0.14 / 0.16 | 4.42 / 4.63 | 4 / 6 | remediation |
| bgpd stopped on spine1 | 10/10 | 0.42 / 0.47 | 0.10 / 0.13 | 9.48 / 9.56 | 2 / 4 | remediation |
| Prefix-filter typo on leaf2 | 10/10 | 6.62 / 6.92 | none: no alternate path exists | 10.61 / 10.64 | 749 / 754 | remediation |
| 50 ms delay + 20 % loss on host1 | 10/10 | 0.41 / 0.44 | not applicable (routing healthy) | 0.34 / 0.39 | 120 / 138 | test harness |
| Monitoring collector stopped | 10/10 | 4.97 / 5.24 | not applicable (no network impact) | 4.42 / 5.24 | 0 / 0 | test harness |
| OSPF ring link down (r1 eth1) | 10/10 | 0.33 / 0.35 | 0 probes lost | 9.05 / 9.31 | 0 / 0 | remediation |

Main findings:

- **FRR's native failover kept traffic flowing in every scenario that had an
  alternate path.** A local link failure lost no probes at 50 ms spacing. A
  failure one hop away cost 0.12-0.16 s while the BGP withdraw propagated.
  "0 probes lost" means the outage was shorter than one probe interval, not
  that it was zero.
- **The automation's repair time is mostly protocol re-establishment.** After
  `ip link set up` or a bgpd restart, BGP needs about 4-9 s to re-establish
  sessions and rebuild ECMP. Every remediated trial succeeded on the first
  attempt.
- **The prefix-filter fault is the slowest to detect (5-7 s)** because FRR
  applies prefix-list edits after its 5 s route-map delay timer. A packet
  capture shows the withdraw 5.07 s after the edit.
- **Monitoring separated collector failure from network failure.** In all 10
  collector-stop trials the network checked healthy and no network alert fired.
- **The rule-based diagnosis was correct in 66 of 70 first detections.** The
  4 misses were all prefix-filter trials where the first poll saw packet loss
  before the route table changed. All 70 were correct once the fault had
  settled.

Raw data: `results/experiments/<campaign>/trials.jsonl` (one JSON line per
trial, failures included) and `trials.csv`. Definitions of each measurement:
[docs/methodology.md](docs/methodology.md).

## Replicating the results

These steps take a fresh machine to a new set of experiment results that you
can compare with the published ones. Total time is about 50 minutes, most of
it the experiment runs.

### 1. Prerequisites

- Docker. On macOS, Docker Desktop (or OrbStack) with at least 4 CPUs and
  8 GB of memory assigned in its settings. On Linux, Docker Engine.
- Python 3.10 or newer, `make`, `git`.
- On Linux only, `sudo` access: `scripts/clab.sh` uses a native containerlab
  install with `sudo` if one exists. Otherwise (and always on macOS) it runs
  containerlab inside its pinned container, which needs nothing extra.
- Free local ports 3000, 9090 and 9108.

### 2. Install and run the offline checks (about 3 minutes)

```bash
git clone <this repository> netlab && cd netlab
make venv              # creates .venv with the pinned Python packages
make images            # pulls the pinned FRR, netshoot, containerlab, Prometheus, Grafana images
make unit              # expect: 112 passed
make check-generated   # expect: "generated files match the inventory" (twice)
```

### 3. Start both labs and the monitoring stack (about 3 minutes)

```bash
make deploy            # BGP leaf-spine; containerlab prints a table of 6 running nodes
make ospf-deploy       # OSPF ring; 6 more nodes
make monitoring-up     # builds the exporter image, starts Prometheus and Grafana
sleep 20               # let BGP converge and Prometheus take a few scrapes
```

### 4. Confirm the baseline (about 1 minute)

```bash
.venv/bin/python -m netlab validate                         # expect: 88 pass, 0 fail, 0 unknown
.venv/bin/python -m netlab -i inventory/ospf.yml validate   # expect: 81 pass, 0 fail, 0 unknown
make integration                                            # expect: 12 passed (about 35 s)
```

Open http://localhost:3000: the dashboard should be all green, with
"Exporter scraped" UP and 8 BGP sessions established. Do not continue until
both validations pass. The experiment runner refuses to start a trial from
an unhealthy baseline anyway, and records it as `baseline_failed`.

### 5. Run the experiments (about 37 minutes)

```bash
make experiment        # 6 BGP scenarios x 10 trials, about 31 minutes
make ospf-experiment   # OSPF link failure x 10 trials, about 6 minutes
```

Each command makes changes to the lab (that is the point). It prints one line
per trial and a summary table at the end. Results go to a new directory
`results/experiments/<UTC timestamp>-bgp` (or `-ospf`) containing
`meta.json`, `trials.jsonl`, `trials.csv`, `summary.md` and `summary.json`.

For clean timing numbers:

- Keep both labs and the monitoring stack running, as in the published runs.
- Don't run other heavy work on the machine during the experiments.
- On a laptop, keep it plugged in and awake.

To run a single scenario or a different trial count:

```bash
.venv/bin/python -m netlab experiment --scenarios prefix_filter --trials 10 --yes
.venv/bin/python -m netlab report results/experiments/<campaign>   # rebuild summary.md from raw data
```

### 6. Compare with the published results

Compare your `summary.md` files with the ones in the published campaign
directories (listed in [docs/results.md](docs/results.md)).

What should match on any machine:

- 10/10 recovered in every scenario.
- Zero lost probes for the local link failure and the OSPF link failure.
- No alternate path for the prefix-filter fault, and detection above 5 s
  (FRR's route-map delay timer).
- No network alerts during the collector-stop trials.

What depends on the machine:

- Detection times. Each detector poll costs one round of `docker exec`, which
  is slower on Docker Desktop than on native Linux.
- Convergence and repair times, by tens to hundreds of milliseconds.

Record your environment next to your results:

```bash
make versions          # prints host, Docker, image digests and package versions
```

### 7. Tear down

```bash
make monitoring-down
make destroy
make ospf-destroy
```

## Documentation

| Document | Contents |
|---|---|
| [docs/topology.md](docs/topology.md) | diagrams, addressing plan, BGP policy, route-selection walkthrough, OSPF neighbor states |
| [docs/methodology.md](docs/methodology.md) | trial procedure, measurement definitions, percentile method, native vs automated recovery, timers |
| [docs/results.md](docs/results.md) | measured results per scenario |
| [docs/runbook.md](docs/runbook.md) | validation, apply, remediation, **rollback procedure**, packet capture |
| [docs/incidents/](docs/incidents/) | three incident reports built from recorded trials |
| [docs/packet-analysis.md](docs/packet-analysis.md) | decoded capture of the BGP withdraw and re-advertisement during the prefix-filter fault |
| [docs/limitations.md](docs/limitations.md) | single-host emulation vs production, design limits |
| [docs/ai-assistance.md](docs/ai-assistance.md) | how AI-generated code was reviewed and tested; the deterministic diagnosis evaluation |
| [docs/demo-script.md](docs/demo-script.md) | script for the demonstration video |
| [docs/screenshots/](docs/screenshots/) | dashboard screenshots |

## Completion criteria (from the specification)

| Criterion | Evidence |
|---|---|
| Both topologies rebuild from the instructions | `make destroy deploy`, `make ospf-destroy ospf-deploy`; `make check-generated` |
| Four BGP sessions established | `test_four_ebgp_sessions_established`; `netlab validate` |
| Host networks reachable over the data-plane interfaces | `test_hosts_reachable_over_data_plane_only`, `test_management_down_does_not_affect_data_plane` |
| A single uplink failure leaves an alternate route, with measured behavior | `test_single_uplink_failure_keeps_alternate_path`; `link_down` / `link_down_remote` trials |
| Validators detect deliberately incorrect cases | `tests/unit/test_inventory.py`, `test_checks_diagnose.py`, `test_validator_flags_wrong_host_gateway` |
| Monitoring distinguishes network from collector failures | alert gating in `monitoring/prometheus/alert_rules.yml`; `collector_stop` trials record `network_healthy_during_collector_outage` and the alerts that fired |
| 10 trials per failure scenario | `results/experiments/*/trials.jsonl` (7 scenarios x 10 trials) |
| Recovery: validation, bounded retries, rollback docs | `netlab/remediate.py`, `docs/runbook.md`, `test_bounded_retries_when_fix_fails` |
| Raw results support every claim | `trials.jsonl` / `trials.csv` next to every `summary.md` |
| You can explain it independently | Only you can confirm this one. |
