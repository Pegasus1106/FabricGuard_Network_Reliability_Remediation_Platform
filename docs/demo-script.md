# Demonstration video script (about 6 minutes)

Record a terminal plus the Grafana dashboard (http://localhost:3000). Each
step maps to a completion criterion from the project specification.

| # | Time | Show | Say |
|---|---|---|---|
| 1 | 0:00 | `cat inventory/bgp.yml`, `netlab check-inventory` | The inventory is the single source of truth. Validation derives 8 session ends and the expected routes, including AS paths and ECMP width. |
| 2 | 0:40 | Edit the inventory to duplicate an address, run `check-inventory`, revert | The validator rejects duplicate addresses, overlapping subnets and one-sided peers before anything is deployed. |
| 3 | 1:00 | `make destroy deploy` | The lab is rebuilt from generated files. |
| 4 | 1:30 | `netlab validate`, then `explain-route leaf1 10.10.2.0/24` | All 4 eBGP sessions are up, the routes are installed with two next hops, and host-to-host probes run over eth1. |
| 5 | 2:00 | `netlab apply` twice | The first run is "nothing to apply". Applying the same intent again changes nothing. |
| 6 | 2:20 | Dashboard, then `netlab fault inject link_down --yes` | The BGP session timeline turns red for leaf1-spine1, ECMP drops to 1, probe loss stays at 0: FRR's native failover. |
| 7 | 3:00 | `netlab diagnose`, `netlab remediate --dry-run`, `netlab remediate` | The diagnosis cites the evidence. The dry run shows the planned change, and approval is required before it runs. Afterwards validation passes, and a second remediate is a no-op. |
| 8 | 3:50 | `netlab fault inject prefix_filter --yes`, `netlab drift` | The sessions stay Established but the route is missing. Drift shows the exact prefix-list line. Remediate restores it from the known-good config. |
| 9 | 4:40 | `docker stop netlab-exporter`, dashboard and Prometheus alerts | NetlabCollectorDown fires and no routing alert fires. `netlab validate` run directly shows the network is fine. |
| 10 | 5:20 | `results/experiments/<campaign>/summary.md` and `trials.csv` | 10 trials per scenario: median, p95 (equal to worst case at n = 10), raw data, and which component restored service. |
| 11 | 5:50 | `docs/limitations.md` | This is a single-host emulation. The numbers describe this lab, not production hardware. |
