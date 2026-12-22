# Known limitations

## Single-host emulation versus a production network

| This lab | A production multi-vendor network |
|---|---|
| Every node is a container sharing one Linux kernel (Docker Desktop's VM on macOS). The links are veth pairs. | Separate devices with their own CPUs, ASICs, optics and clocks. |
| A "link failure" is `ip link set down`. Both veth ends lose carrier at the same instant. | Fiber cuts, flapping optics, unidirectional failures, and gray failures (CRC errors, partial loss) that do not drop carrier. Detection there depends on BFD, LACP, or the hold timer, not on carrier. |
| One routing stack (FRR 10.2.1) everywhere. | Several vendor stacks with different defaults (timers, multipath, `ebgp-requires-policy`, MRAI, graceful restart) and different bugs. |
| The forwarding plane is the Linux kernel FIB. Route installation is a netlink call. | Hardware FIB programming, which takes much longer for large tables and can fail separately from the control plane ("RIB says yes, FIB says no"). |
| About 10 prefixes. | Full tables or thousands of prefixes, where convergence time scales with table size. |
| Probes are ICMP between two hosts, and ECMP hashes them onto one path per direction. | Many flows spread over all paths, plus application-level SLOs. |
| Timing is shared CPU time on a laptop. Docker Desktop adds tens of milliseconds per `docker exec`, which sets the detection floor. | Dedicated management planes and streaming telemetry (gNMI) with sub-second push. |
| Management is `docker exec`, out-of-band by construction. | A real out-of-band network that can itself fail. |

Treat the measured times as properties of **this lab on this host**, not
predictions for production hardware.

## Design limitations

- **No BFD.** Link failures are detected through carrier loss. A gray failure
  that keeps carrier up would only be detected by the 9 s BGP hold timer. BFD
  is the natural next addition.
- **No graceful restart.** When bgpd stops on a spine, its routes are removed
  at once. Graceful restart would keep forwarding through a restart. That is
  a different trade-off, and it is not measured here.
- **watchfrr is disabled** so that daemon failures persist (see methodology).
  Production should keep it.
- **The intent simulator models this lab's policy vocabulary only.** It
  handles eBGP, `originated`/`all` export, `peer-originated` or prefix-range
  import, AS-path loop prevention, shortest AS path and a multipath limit. It
  does not model local-pref, MED, communities, iBGP or route reflection.
  The OSPF intent assumes equal interface costs.
- **Single area OSPF, IPv4 only.**
- **Prometheus has no Alertmanager.** Alerts are visible in Prometheus and in
  the Grafana "Firing alerts" panel but are not routed to anyone.
- **The exporter's network view is as good as `docker exec`.** If the Docker
  daemon is unhealthy, every node reads as unreachable (`unknown`). That is
  reported as a telemetry failure, not as a network failure.
- **Remediation scope is intentionally narrow.** Four actions, all inside the
  lab. It cannot fix data-plane degradation, and it will not act on missing
  evidence.
- **Ten trials per scenario.** p95 equals the worst case under nearest-rank.
  The raw data is published so readers can draw their own conclusions.

## Deliverables that require a person

The repository contains everything that can be generated and measured. These
items must be produced by hand:

- Dashboard screenshots: see `docs/screenshots/README.md` for what to
  capture.
- The demonstration video: see `docs/demo-script.md` for a script that
  follows the completion criteria.
- Being able to explain the configs, code and trade-offs without notes. The
  docs are written to help with that, not to replace it.
