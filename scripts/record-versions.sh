#!/usr/bin/env bash
# Print the exact software versions used, for docs/VERSIONS.md.
set -uo pipefail
echo "## Host"
echo "- OS: $(uname -srm)"
echo "- Docker: $(docker version --format '{{.Server.Version}} ({{.Server.Os}}/{{.Server.Arch}})')"
echo "- Docker resources: $(docker info --format '{{.NCPU}} CPUs, {{.MemTotal}} bytes')"
echo "- Python: $(.venv/bin/python --version 2>&1)"
echo
echo "## Images"
for img in quay.io/frrouting/frr:10.2.1 nicolaka/netshoot:v0.13 ghcr.io/srl-labs/clab:0.83.0 \
           prom/prometheus:v3.5.0 grafana/grafana:12.1.1 python:3.12-slim docker:28-cli; do
  digest=$(docker image inspect --format '{{index .RepoDigests 0}}' "$img" 2>/dev/null || echo "not pulled")
  echo "- \`$img\` -> \`$digest\`"
done
echo
echo "## Python packages"
.venv/bin/pip freeze 2>/dev/null | grep -iE '^(pyyaml|jinja2|prometheus.client|pytest)==' | sed 's/^/- /'
echo
echo "## In-lab"
echo "- FRR: $(docker run --rm --entrypoint /usr/lib/frr/zebra quay.io/frrouting/frr:10.2.1 --version 2>/dev/null | head -1)"
echo "- containerlab: $(docker run --rm ghcr.io/srl-labs/clab:0.83.0 containerlab version 2>/dev/null | grep -E 'version:' | awk '{print $2}')"
