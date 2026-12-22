# Software versions used for the published results

Generated with `scripts/record-versions.sh` on the machine that produced `results/experiments/`.

## Host
- OS: Darwin 27.2.0 arm64
- Docker: 29.8.0 (linux/arm64)
- Docker resources: 10 CPUs, 8319504384 bytes
- Python: Python 3.15.2

## Images
- `quay.io/frrouting/frr:10.2.1` -> `quay.io/frrouting/frr@sha256:e47e67bd612030cb1bedee2bde85b73913f2ea021573b749deb21d94940f03c1`
- `nicolaka/netshoot:v0.13` -> `nicolaka/netshoot@sha256:a20c2531bf35436ed3766cd6cfe89d352b050ccc4d7005ce6400adf97503da1b`
- `ghcr.io/srl-labs/clab:0.83.0` -> `ghcr.io/srl-labs/clab@sha256:402d4b75a5217aa3fde1d944f2b14745c83b151556cc41589517885760ead01d`
- `prom/prometheus:v3.5.0` -> `prom/prometheus@sha256:63805ebb8d2b3920190daf1cb14a60871b16fd38bed42b857a3182bc621f4996`
- `grafana/grafana:12.1.1` -> `grafana/grafana@sha256:a1701c2180249361737a99a01bc770db39381640e4d631825d38ff4535efa47d`
- `python:3.12-slim` -> `python@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14`
- `docker:28-cli` -> `docker@sha256:625d9431a9f54c5a2bc90f24f0e1c3d55b1349fd857dd85035f98c2c9acbdd4d`

## Python packages
- Jinja2==3.1.6
- prometheus_client==0.27.0
- pytest==9.2.0
- PyYAML==6.0.5

## In-lab
- FRR: zebra version 10.2.1_git
- containerlab: 0.83.0
