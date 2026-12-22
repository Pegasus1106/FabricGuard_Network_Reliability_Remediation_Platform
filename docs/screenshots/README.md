# Dashboard screenshots

The PNGs in this folder were captured from the provisioned Grafana dashboard
(`monitoring/grafana/dashboards/netlab.json`) with headless Chrome, using
`scripts/screenshot.sh`. Each one shows the real lab state at the time listed.

| File | Lab state when captured |
|---|---|
| `01-baseline.png` | Healthy baseline |
| `02-link-down.png` | `link_down` injected (leaf1 eth1 down), before remediation |
| `03-collector-down.png` | Exporter stopped: telemetry panels red, no network alerts |

To re-capture: `make deploy monitoring-up`, put the lab in the state you want,
wait about 30 s for the panels to fill, then run
`scripts/screenshot.sh docs/screenshots/<name>.png`.

Known dashboard quirk: when the exporter is down, stat panels show "NO DATA"
in the color of their lowest threshold, so some appear green. Read the
"Exporter scraped" panel first. If it is DOWN, every other panel is unknown,
not healthy.
