# Scope and future work

The lab runs entirely on one machine, so anyone can rebuild it and repeat the
measurements. This document covers how the design handles the problems a
single-host emulation creates, what the measurements cover, and what comes
next.

## Single-host problems and how the lab handles them

| Concern | How the lab handles it |
|---|---|
| Management access could hide a forwarding failure | Management uses `docker exec` only. Hosts route through their leaf on eth1, probes are pinned with `ping -I eth1`, and the routers' Docker default route is removed at boot, so traffic cannot leak onto the management network. An integration test disables host1's management interface and confirms the data-plane probe still passes. |
| Lab and host clocks can differ | Fault and probe timestamps both come from the lab kernel clock (`$EPOCHREALTIME` inside the containers). Host-side timestamps are corrected with a per-trial clock-offset measurement, and its uncertainty is recorded with each trial. |
| Supervision can mask a daemon failure | watchfrr is disabled, so a stopped daemon stays stopped and its recovery is measured. FRR's native failover and the automation's repair are reported separately in every trial. |
| Missing evidence could be mistaken for health or for failure | Every check returns pass, fail or **unknown**. Unknown results are never acted on and are reported as a telemetry problem. |
| A route can be present but use the wrong path | Validation computes the expected shortest path and ECMP width from the inventory and compares the actual next hops, not just route presence. |
| The collector itself can fail | The alert rules separate collector failures from network failures, and this was tested in 10 collector-stop trials with no false network alerts. |
| Probe resolution limits the timing claims | Probes run every 50 ms in both directions. Results state that "0 probes lost" means the outage was shorter than one probe interval. |
| Small sample sizes | Every scenario has 10 trials, the percentile method is documented, and all raw observations are published, including any failed trials. |

## What the measurements cover

The published numbers describe the lab running on the recorded platform
(Docker Desktop on Apple silicon, FRR 10.2.1, about 10 prefixes). They are
reproducible on that kind of setup with the steps in the README. Running on
native Linux or real hardware would shift the absolute times, mainly
detection, which includes `docker exec` latency. The behavior they show
carries over: failover without loss on a local link failure, convergence
bounded by withdraw propagation for a remote failure, and route-policy faults
that leave sessions up.

## Future work

Planned next steps, roughly in priority order:

1. **BFD on the leaf-spine links.** This would give sub-second detection of
   failures that keep carrier up (gray failures). The experiment framework
   can measure it without changes: add a scenario that drops packets
   without taking the link down.
2. **Graceful restart and watchfrr as extra recovery layers.** Add them as
   configurable inventory options and measure them against the current
   baseline, with each layer reported separately.
3. **A second routing stack**, for example a different network OS image in
   containerlab, to test interoperability and differing defaults.
4. **Scale testing.** Inject thousands of prefixes to measure how
   convergence and FIB programming time grow with table size.
5. **A richer policy model** in the intent simulator: local-pref, MED,
   communities, iBGP and route reflection. Also multi-area OSPF and IPv6.
6. **Alertmanager routing and streaming telemetry (gNMI)** to replace the
   5 s polling cycle.
7. **Wider remediation coverage**, for example detecting and removing a
   rogue `tc` qdisc. Each new action would get the same dry-run, approval,
   backup and validation steps.
8. **Two-poll confirmation in the diagnosis**, to remove the 4/10
   first-detection misclassifications seen for the prefix-filter fault
   (about 1.5 s of extra detection latency).
9. **More trials per scenario**, so p95 can be estimated separately from
   the worst case.
