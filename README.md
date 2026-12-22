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
- **Failure matrix**: five scenarios x 10 trials each, with raw results and
  median / p95 / worst-case summaries.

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

Campaign data lives in `results/experiments/`. See
[docs/results.md](docs/results.md) for the measured numbers, how to read them
and which component restored service in each scenario, and
[docs/methodology.md](docs/methodology.md) for definitions, timers and
polling intervals.

## Documentation

| Document | Contents |
|---|---|
| [docs/topology.md](docs/topology.md) | diagrams, addressing plan, BGP policy, route-selection walkthrough, OSPF neighbor states |
| [docs/methodology.md](docs/methodology.md) | trial procedure, measurement definitions, percentile method, native vs automated recovery, timers |
| [docs/results.md](docs/results.md) | measured results per scenario |
| [docs/runbook.md](docs/runbook.md) | validation, apply, remediation, **rollback procedure**, packet capture |
| [docs/incidents/](docs/incidents/) | three incident reports built from recorded trials |
| [docs/packet-analysis.md](docs/packet-analysis.md) | tcpdump of a BGP session reset during a link failure |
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
| 10 trials per failure scenario | `results/experiments/*/trials.jsonl` |
| Recovery: validation, bounded retries, rollback docs | `netlab/remediate.py`, `docs/runbook.md`, `test_bounded_retries_when_fix_fails` |
| Raw results support every claim | `trials.jsonl` / `trials.csv` next to every `summary.md` |
| You can explain it independently | Only you can confirm this one. |
