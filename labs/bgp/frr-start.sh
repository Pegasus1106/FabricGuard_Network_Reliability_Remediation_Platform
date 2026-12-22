#!/bin/bash
# Lab start script for FRR nodes (generated).
#
# The stock image runs watchfrr, which restarts a dead daemon within about a
# second. That native supervision would hide the "routing daemon stops"
# experiment, so this lab starts the daemons directly and leaves supervision
# to the netlab remediation tooling. See docs/methodology.md.
set -u
sysctl -qw net.ipv4.ip_forward=1
sysctl -qw net.ipv4.conf.all.rp_filter=0
sysctl -qw net.ipv4.conf.default.rp_filter=0
# Remove the docker-provided default route via the management interface.
# Without this, a router that loses its data-plane route would quietly send
# traffic toward the management bridge instead of dropping it.
ip route del default dev eth0 2>/dev/null || true
/usr/lib/frr/watchfrr.sh start all
exec tail -f /dev/null
