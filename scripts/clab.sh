#!/usr/bin/env bash
# Run containerlab natively on Linux, or inside the official container on
# macOS / hosts without a native install (Docker Desktop, OrbStack, Colima).
#
#   scripts/clab.sh deploy -t labs/bgp/topology.clab.yml
#
# Override the image with CLAB_IMAGE, or force container mode with CLAB_MODE=container.
set -euo pipefail

CLAB_IMAGE="${CLAB_IMAGE:-ghcr.io/srl-labs/clab:0.83.0}"
CLAB_MODE="${CLAB_MODE:-auto}"
WORKDIR="$(pwd)"

if [[ "$CLAB_MODE" != "container" ]] && command -v containerlab >/dev/null 2>&1; then
  if [[ "$(id -u)" -eq 0 ]]; then
    exec containerlab "$@"
  fi
  exec sudo -E containerlab "$@"
fi

# Container mode. The docker socket, host network and host PID namespace are
# required so containerlab can create veth pairs between lab containers.
TTY_FLAGS=(-i)
[[ -t 0 && -t 1 ]] && TTY_FLAGS=(-it)
exec docker run --rm "${TTY_FLAGS[@]}" \
  --privileged \
  --network host \
  --pid host \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /var/run/netns:/var/run/netns \
  -v "${WORKDIR}:${WORKDIR}" \
  -w "${WORKDIR}" \
  "${CLAB_IMAGE}" containerlab "$@"
