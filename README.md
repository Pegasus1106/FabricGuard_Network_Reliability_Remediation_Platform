# FabricGuard: Network Reliability & Remediation Platform

**An intent-driven platform that builds, monitors, breaks, diagnoses and
repairs a BGP/OSPF data center fabric, and measures every step.**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![FRRouting](https://img.shields.io/badge/FRRouting-10.2.1-2E7D32)
![Containerlab](https://img.shields.io/badge/Containerlab-0.83-0A66C2)
![Prometheus](https://img.shields.io/badge/Prometheus-3.5-E6522C?logo=prometheus&logoColor=white)
![Grafana](https://img.shields.io/badge/Grafana-12.1-F46800?logo=grafana&logoColor=white)
![Tests](https://img.shields.io/badge/tests-124%20passing-brightgreen)

FabricGuard runs a leaf-spine fabric and an OSPF ring as containers on a
single host. One YAML inventory per network describes the intended state. From
it, FabricGuard generates the router configurations and topology, and derives
what the network *should* look like: sessions, routes, AS paths and ECMP next
hops. It then continuously compares that intent with the live network,
exports the result to Prometheus and Grafana, and repairs the faults it can
explain, with dry-run, approval, backup, bounded retries and rollback.

A built-in experiment harness injects seven kinds of failure, 10 trials each.
It measures detection, native FRR failover, automated repair and packet loss,
and keeps every raw observation.

<p align="center">
  <img src="docs/screenshots/01-baseline.png" alt="FabricGuard Grafana dashboard" width="820">
</p>

---

## Contents

- [Highlights](#highlights)
- [Architecture](#architecture)
- [Network design](#network-design)
- [How it works](#how-it-works)
- [Results](#results)
- [Quick start](#quick-start)
- [Replicating the results](#replicating-the-results)
- [CLI reference](#cli-reference)
- [Testing](#testing)
- [Repository layout](#repository-layout)
- [Documentation](#documentation)
- [Roadmap](#roadmap)

---

## Highlights

| Area | What FabricGuard does |
|---|---|
| **Network design** | 2-spine / 2-leaf eBGP fabric with ECMP and per-peer prefix filtering, plus an OSPF point-to-point ring. All addressing is planned in /31s, with a separate management network. |
| **Intent and consistency** | A declarative YAML inventory is validated for duplicate addresses, overlapping subnets and one-sided peers. A path-vector simulation then derives the expected routes, AS paths and ECMP width. |
| **Automation** | Deterministic Jinja2 config generation. Idempotent apply via `frr-reload`, with automatic backups: re-applying the same intent makes no changes. Config-drift detection against both the inventory and the running routers. |
| **Monitoring** | A Prometheus exporter feeds 13 alert rules and a provisioned Grafana dashboard. Network alerts are gated on collector health, so a telemetry outage is never reported as a network failure. |
| **Remediation** | Four explicit recovery actions, a dry-run plan with a config diff, an approval prompt, backups, bounded retries, post-change validation and a documented rollback. |
| **Root-cause analysis** | A rule-based diagnosis engine that cites its evidence and is scored against the known injected fault in every trial. Three incident reports backed by FRR logs and packet captures. |
| **Measurement** | 70 fault-injection trials: 50 ms bidirectional probes, lab-clock timestamps, nearest-rank percentiles, and all raw data published. |

---

## Architecture

```mermaid
flowchart LR
    subgraph Intent["Intent"]
        INV["inventory/*.yml<br/>declarative intent"]
        VAL["inventory.py<br/>schema and address checks"]
        SIM["intent.py<br/>BGP path-vector and<br/>OSPF SPF simulation"]
        GEN["render.py with Jinja2<br/>config and topology generation"]
    end

    subgraph Lab["Lab (containerlab)"]
        TOPO["topology.clab.yml"]
        R["FRR routers<br/>spines / leaves / ring"]
        H["Linux hosts<br/>netshoot"]
    end

    subgraph Ops["Operations engine (netlab)"]
        COL["collect.py<br/>docker exec, sectioned JSON"]
        CHK["checks.py<br/>pass / fail / unknown"]
        DIAG["diagnose.py<br/>evidence-based RCA"]
        REM["remediate.py<br/>plan, approve, act, validate"]
        CFG["configsync.py<br/>diff, backup, apply, rollback"]
        EXP["experiment.py<br/>fault injection and timing"]
    end

    subgraph Obs["Observability"]
        EXPO["exporter.py<br/>:9108"]
        PROM["Prometheus<br/>alert rules"]
        GRAF["Grafana<br/>dashboard"]
    end

    INV --> VAL --> SIM
    VAL --> GEN --> TOPO --> R
    TOPO --> H
    R -. management: docker exec .-> COL
    H -. management: docker exec .-> COL
    SIM --> CHK
    COL --> CHK --> DIAG
    CHK --> REM --> CFG --> R
    CHK --> EXPO --> PROM --> GRAF
    EXP --> REM
    EXP --> CHK
    EXP --> RES[("results/experiments<br/>trials.jsonl, summary.md")]
```

**Design principles**

- **The inventory is the single source of truth.** Configs, topology and every
  validation expectation come from it, and generated files are drift-checked
  against it.
- **Management and data plane are separate.** Management is `docker exec`
  only. Hosts route through their leaf on eth1, probes are pinned to eth1, and
  routers have no default route toward the management network.
- **Missing evidence is "unknown", never "pass" or "fail".** The remediation
  engine never acts on unknowns, and alerts treat them as telemetry problems.
- **Native recovery and automated repair are reported separately.** FRR's
  failover is measured during a held fault, before any automation runs.
- **Every change is reversible.** The engine backs up before each change and
  validates after it, and running it again on a healthy network does nothing.

---

## Network design

### BGP leaf-spine fabric (main topology)

```mermaid
flowchart TD
    S1["spine1<br/>AS 65000<br/>10.255.0.1"] ---|"10.0.0.0/31"| L1["leaf1<br/>AS 65101<br/>10.255.1.1"]
    S1 ---|"10.0.0.2/31"| L2["leaf2<br/>AS 65102<br/>10.255.1.2"]
    S2["spine2<br/>AS 65000<br/>10.255.0.2"] ---|"10.0.0.4/31"| L1
    S2 ---|"10.0.0.6/31"| L2
    L1 ---|"10.10.1.0/24"| H1["host1<br/>10.10.1.10"]
    L2 ---|"10.10.2.0/24"| H2["host2<br/>10.10.2.10"]
```

| Element | Design |
|---|---|
| ASNs | Spines share private AS 65000. Leaves use AS 65101 and 65102. |
| Sessions | 4 eBGP sessions over directly connected /31 links. |
| Multipath | `maximum-paths 2` on the leaves, so each remote host prefix is installed with 2 ECMP next hops. |
| Export policy | Leaves advertise only their own host /24 and loopback (`PL-ORIGINATED`), so they can never act as transit. Spines re-advertise what they accept. |
| Import policy | Spines accept from each leaf only that leaf's prefixes (`PL-FROM-<LEAF>`). Leaves accept `10.10.0.0/16 le 24` and `10.255.0.0/16 le 32`. |
| Timers | Keepalive 3 s, hold 9 s, connect retry 5 s (FRR `datacenter` profile). |
| Management | Separate `172.30.30.0/24` network. Routers have their Docker default route removed at boot. |

### OSPF ring (learning topology)

Three routers in a ring (`10.1.0.0/31`, `10.1.0.2/31`, `10.1.0.4/31`), one
host per router. Area 0, point-to-point links, hello/dead timers of 1 s/4 s,
and passive host and loopback interfaces. When the r1-r2 link fails, r1's
route to pc2 moves from `metric 20 via r2` to `metric 30 via r3` with no lost
probes, and returns once the link is restored.

Full addressing plan, a route-selection walkthrough (AS path, next hop,
installation, loop prevention) and OSPF neighbor states:
[docs/topology.md](docs/topology.md).

---

## How it works

### 1. Intent to configuration

```
inventory/bgp.yml --validate--> Inventory model --render--> labs/bgp/configs/<router>/frr.conf
                                       |                    labs/bgp/topology.clab.yml
                                       +--simulate--> expected sessions, routes, AS paths, ECMP width
```

The validator collects *all* problems in one pass: duplicate addresses,
overlapping subnets (including the management range), one-sided or unlinked
BGP peers, iBGP pairs, prefixes that can't be originated, wrong host
gateways, and malformed fields.

Templates render configuration in FRR's canonical form, so a healthy router
shows an empty `frr-reload` diff against its intended file.

### 2. Collection and validation

The collector reads each router in a single `docker exec` that returns
delimited sections:

- daemon status
- `show bgp summary json` or `show ip ospf neighbor json`
- `show ip route json`
- `ip -j addr`

Each section is parsed separately, so a truncated or failed section becomes
`unknown` without affecting the others. A full validation of the BGP lab
runs **88 checks**, and of the OSPF lab **81 checks**:

| Check category | Verifies |
|---|---|
| `daemon` | zebra, mgmtd, staticd and bgpd/ospfd are running |
| `interface`, `interface_address` | intended interfaces are up and carry the intended addresses |
| `bgp_session`, `bgp_unexpected_peer` | expected sessions are Established with the right remote AS, and no unknown peers exist |
| `ospf_adjacency` | expected neighbors are Full on the intended interfaces |
| `route`, `route_ecmp` | expected prefixes are installed with the intended number **and identity** of next hops |
| `host_gateway` | each host's default route points at its leaf over eth1 |
| `probe_loss`, `probe_latency` | host-to-host ICMP over the data plane |

### 3. Monitoring and alerting

The exporter runs a collection cycle every 5 s and publishes the results for
Prometheus to scrape:

- session, route, ECMP, interface and daemon gauges
- probe loss and RTT
- collector health

The alert rules fall into two groups:

| Group | Alerts | Gating |
|---|---|---|
| Telemetry | `NetlabCollectorDown`, `NetlabCollectorCannotReadLab`, `NetlabCollectorStale`, `NetlabNodeUnreachable` | none: these fire on the collector's own health |
| Network / data plane | `NetlabRoutingDaemonDown`, `NetlabBgpSessionDown`, `NetlabOspfAdjacencyDown`, `NetlabExpectedRouteMissing`, `NetlabRouteRedundancyLost`, `NetlabInterfaceDown`, `NetlabProbeLoss`, `NetlabProbeLatencyHigh`, `NetlabDataPlaneDegradedRoutingHealthy` | `and on() up{job="netlab"} == 1` (and collector-cycle OK) |

When the exporter dies its series go stale, not zero, so no network alert can
fire from missing data. Only the telemetry alert fires.

### 4. Remediation

```mermaid
flowchart LR
    A[collect and check] --> B{failing checks?}
    B -- no --> OK[healthy: no changes]
    B -- yes --> C[plan actions<br/>with config diff]
    C --> D{dry run?}
    D -- yes --> P[print plan, stop]
    D -- no --> E{approved?}
    E -- no --> N[stop, record]
    E -- yes --> F[back up running config<br/>execute actions]
    F --> G{all checks pass<br/>within settle timeout?}
    G -- yes --> R[remediated]
    G -- no --> H{attempts left?}
    H -- yes --> A
    H -- no --> X[failed: stop, record,<br/>leave for investigation]
```

| Evidence | Action |
|---|---|
| a routing daemon has stopped | `restart_daemon` |
| an interface is administratively down | `restore_interface` (only on the side that was disabled) |
| the running config differs from intent | `restore_config` via `frr-reload`, after a backup |
| a host's default route is wrong | `restore_host` |

The engine does not act on unknown evidence. It reports data-plane
degradation with healthy routing as `no_action` rather than guessing at a
fix. The rollback procedure is in [docs/runbook.md](docs/runbook.md).

### 5. Experiments

Each trial follows the same sequence:

1. Verify the baseline.
2. Start 50 ms probes in both directions.
3. Inject the fault, timestamped with the lab kernel clock.
4. Poll until the fault is detected.
5. Hold the fault for 15 s to observe FRR's native failover.
6. Restore it through the remediation engine or the harness.
7. Require 5 s of continuously passing checks.

All fields are defined in [docs/methodology.md](docs/methodology.md).

---

## Results

70 trials across 7 scenarios, run on Apple silicon with Docker Desktop
29.8 and FRR 10.2.1. Values are **median / worst case** in seconds over 10
trials. With n = 10 the nearest-rank p95 equals the worst case.

| Scenario | Recovered | Detection | Native failover (FRR) | Automated repair | Probes lost* | Restored by |
|---|---|---|---|---|---|---|
| Link down next to the probe source (leaf1 eth1) | **10/10** | 0.30 / 0.33 | 0 probes lost | 4.40 / 4.48 | 0 / 0 | remediation |
| Link down one hop away (spine1 eth2) | **10/10** | 0.36 / 0.39 | 0.14 / 0.16 | 4.42 / 4.63 | 4 / 6 | remediation |
| bgpd stopped on spine1 | **10/10** | 0.42 / 0.47 | 0.10 / 0.13 | 9.48 / 9.56 | 2 / 4 | remediation |
| Prefix-filter typo on leaf2 | **10/10** | 6.62 / 6.92 | no alternate path exists | 10.61 / 10.64 | 749 / 754 | remediation |
| 50 ms delay + 20 % loss on host1 | **10/10** | 0.41 / 0.44 | routing unaffected | 0.34 / 0.39 | 120 / 138 | test harness |
| Monitoring collector stopped | **10/10** | 4.97 / 5.24 | no network impact | 4.42 / 5.24 | 0 / 0 | test harness |
| OSPF ring link down (r1 eth1) | **10/10** | 0.33 / 0.35 | 0 probes lost | 9.05 / 9.31 | 0 / 0 | remediation |

<sub>*Both directions combined, out of 818-1,758 probes sent per trial at 50 ms intervals.</sub>

**Key findings**

- **70/70 trials recovered, every remediation on its first attempt.**
- **No probe loss when the failed link was local to the traffic.** Only
  0.12-0.16 s of loss when it was one hop away and the BGP withdraw had to
  propagate.
- **Detection under 0.5 s** for link, daemon, data-plane and OSPF faults.
  Prefix-filter faults take 5-7 s because FRR applies prefix-list edits
  after its 5 s route-map delay timer. A packet capture confirms the
  withdraw 5.07 s after the edit.
- **No false network alerts** in 10 collector outages. Direct validation
  confirmed the network stayed healthy each time.
- **The diagnosis engine was correct in 66/70 first detections** and 70/70
  once the fault settled. The 4 early misses are kept in the data.

Full tables with p95, analysis and field reference:
[docs/results.md](docs/results.md). Raw data:
`results/experiments/<campaign>/trials.jsonl` and `trials.csv`.

---

## Quick start

**Requirements:**

- Docker (Engine on Linux, or Docker Desktop/OrbStack on macOS) with at
  least 4 CPUs and 8 GB of memory.
- Python 3.10+, `make` and `git`.
- containerlab: used natively if installed. Otherwise it runs automatically
  from its pinned container, which is how it runs on macOS.

```bash
git clone https://github.com/Pegasus1106/FabricGuard_Network_Reliability_Remediation_Platform.git fabricguard
cd fabricguard

make venv images       # Python environment + pinned container images
make unit              # 112 unit tests, no lab required

make deploy            # BGP leaf-spine fabric
make ospf-deploy       # OSPF ring
make monitoring-up     # exporter :9108, Prometheus :9090, Grafana :3000
make validate          # expect: 88 pass, 0 fail, 0 unknown
```

Open **http://localhost:3000** for the dashboard (anonymous read-only access).

Break something and watch it recover:

```bash
alias netlab='.venv/bin/python -m netlab'
netlab fault inject prefix_filter --yes   # sessions stay up, the route disappears
netlab diagnose                           # -> route_policy, with evidence
netlab remediate --dry-run                # shows the exact prefix-list diff
netlab remediate                          # asks for approval, fixes, validates
```

Tear everything down:

```bash
make monitoring-down destroy ospf-destroy
```

---

## Replicating the results

Going from a fresh clone to a new set of results takes about 50 minutes.

| Step | Command | Expected result |
|---|---|---|
| 1. Install | `make venv images` | dependencies and images in place |
| 2. Offline checks | `make unit check-generated` | `112 passed`; generated files match the inventory |
| 3. Start labs | `make deploy ospf-deploy monitoring-up && sleep 20` | 12 lab containers + 3 monitoring containers running |
| 4. Baseline | `make validate` and `.venv/bin/python -m netlab -i inventory/ospf.yml validate` | 88 and 81 checks pass |
| 5. Integration | `make integration` | `12 passed` (about 35 s) |
| 6. BGP experiments | `make experiment` | 6 scenarios x 10 trials (about 31 min) |
| 7. OSPF experiments | `make ospf-experiment` | 10 trials (about 6 min) |
| 8. Record environment | `make versions` | host, Docker, image digests |

Each campaign writes `results/experiments/<UTC timestamp>-{bgp,ospf}/` with
`meta.json`, `trials.jsonl`, `trials.csv` and `summary.md`. To rebuild a
summary from the raw data, run `.venv/bin/python -m netlab report <dir>`.

For clean timing numbers:

- Keep both labs and the monitoring stack running during the experiments,
  as in the published runs.
- Avoid other heavy work on the machine.

**Expected to match on any host:**

- 10/10 recovery in every scenario.
- Zero loss on local-link and OSPF failures.
- No alternate path and detection above 5 s for the prefix-filter fault.
- No network alerts during collector outages.

**Expected to vary:** absolute detection times (they include `docker exec`
latency, which is lower on native Linux), and convergence and repair times by
tens to hundreds of milliseconds.

---

## CLI reference

All commands accept `-i inventory/ospf.yml` to target the OSPF lab, and each
run saves a timestamped JSON record under `results/runs/`.

| Command | Purpose |
|---|---|
| `netlab check-inventory` | Validate the inventory and print the derived sessions, routes, AS paths and ECMP width |
| `netlab generate [--check]` | Render configs and topology, or check that the committed files are current |
| `netlab collect [--json]` | Collect structured state from every node |
| `netlab validate [--problems]` | Compare observed state with intent; exits 1 on failure |
| `netlab drift` | Report generated-file, running-config and operational-state drift |
| `netlab apply [--dry-run] [--yes]` | Push intended config with backup and post-change verification (idempotent) |
| `netlab diagnose` | Classify the current fault, with cited evidence and next steps |
| `netlab explain-route <node> <prefix>` | Show intent, the BGP RIB (AS path, best/multipath) and the kernel FIB side by side |
| `netlab remediate [--dry-run] [--yes] [--max-attempts N]` | Plan and run bounded recovery actions |
| `netlab rollback --node <n> --backup <file>` | Restore a saved running config |
| `netlab fault inject\|clear <scenario>` | Inject or clear a failure by hand |
| `netlab experiment [--scenarios ...] [--trials N]` | Run fault-injection trials |
| `netlab report <campaign dir>` | Rebuild summaries from raw trial data |
| `netlab exporter` | Run the Prometheus exporter |

Scenarios:

- BGP lab: `link_down`, `link_down_remote`, `daemon_stop`, `prefix_filter`,
  `netem`, `collector_stop`
- OSPF lab: `ospf_link_down`

---

## Testing

| Suite | Count | Scope |
|---|---|---|
| `tests/unit` | 112 | Inventory validation (valid and malformed inputs), deterministic and idempotent rendering, the BGP/OSPF intent simulation, parsers (fixtures captured from real FRR 10.2.1 output, plus truncated, empty and garbage cases), check logic, diagnosis rules, the remediation engine (dry run, approval, idempotence, bounded retries), statistics and probe analysis |
| `tests/integration` | 12 | Live labs: 4 sessions Established, data-plane-only reachability, management isolation, applying twice changes nothing, uplink failure keeps an alternate path, prefix-filter and daemon faults remediated, wrong gateway detected, OSPF ring failover and restoration |

```bash
make unit           # no lab required
make integration    # labs must be running
make test           # both
```

---

## Repository layout

```
├── inventory/              bgp.yml, ospf.yml: intended state (source of truth)
├── templates/              Jinja2: FRR config, daemons, start script, containerlab topology
├── labs/{bgp,ospf}/        generated topology and per-router configs (committed, drift-checked)
├── netlab/                 Python package, about 3,500 lines
│   ├── inventory.py        schema, address and peer validation
│   ├── intent.py           BGP path-vector / OSPF shortest-path simulation
│   ├── render.py           deterministic config and topology generation
│   ├── runner.py           docker exec transport (+ fake runner for tests)
│   ├── parsers.py          FRR, iproute2 and ping parsers
│   ├── collect.py          sectioned state collection
│   ├── checks.py           intent-vs-observed checks
│   ├── configsync.py       diff, backup, apply, rollback
│   ├── remediate.py        bounded remediation engine
│   ├── diagnose.py         evidence-based fault classification
│   ├── faults.py           fault-injection scenarios
│   ├── probe.py            timestamped probe analysis
│   ├── experiment.py       trial runner
│   ├── stats.py, report.py nearest-rank statistics, summaries
│   ├── exporter.py         Prometheus exporter
│   └── cli.py              command-line interface
├── monitoring/             docker compose: exporter image, Prometheus + alert rules, Grafana + dashboard
├── tests/                  unit/, integration/, fixtures/ (real FRR output)
├── results/experiments/    raw trial data and summaries per campaign
├── docs/                   design, methodology, results, runbook, incidents, packet analysis
└── scripts/                containerlab wrapper, dashboard builder, version recorder, screenshots
```

---

## Documentation

| Document | Contents |
|---|---|
| [Topology and addressing](docs/topology.md) | Diagrams, full addressing plan, BGP policy, route-selection walkthrough, OSPF neighbor states |
| [Methodology](docs/methodology.md) | Trial procedure, measurement definitions, percentile method, native vs automated recovery, timers and polling intervals |
| [Results](docs/results.md) | Full results, analysis, raw-data field reference |
| [Runbook](docs/runbook.md) | Validation, apply, remediation, rollback procedure, packet capture |
| [Incident reports](docs/incidents/) | Prefix-filter outage, bgpd failure, data-plane degradation: symptoms, evidence, root cause, resolution |
| [Packet analysis](docs/packet-analysis.md) | Decoded BGP withdraw and re-advertisement during the prefix-filter fault |
| [Scope and future work](docs/scope-and-future-work.md) | How the design handles single-host emulation, and next steps |
| [Versions](docs/VERSIONS.md) | Pinned image digests and package versions |
| [Screenshots](docs/screenshots/) | Dashboard in baseline, link-failure and collector-outage states |

---

## Roadmap

- BFD for sub-second detection of failures that keep carrier up (gray failures)
- Graceful restart and watchfrr as additional, separately measured recovery layers
- A second network OS for interoperability testing
- Scale testing with thousands of prefixes
- iBGP / route reflection, communities, multi-area OSPF, IPv6 and IS-IS
- Streaming telemetry (gNMI) and Alertmanager routing

Details: [docs/scope-and-future-work.md](docs/scope-and-future-work.md).
