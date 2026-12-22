# INC-003: latency and packet loss with a healthy control plane

**Source:** `results/experiments/20261222T073945.534Z-bgp/trials.jsonl`,
scenario `netem`, trial 2 (fault at 2026-12-22T07:57:08.376Z).
**Severity:** degraded host1 <-> host2 traffic (about 50 ms added RTT, about 20 % loss)
for 15.4 s.

## Symptoms

- Probe RTT rose from about 0.1 ms to 50.6 ms (host1->host2) and 51.2 ms
  (host2->host1).
- Probe loss was about 20 % in each direction during the fault (110 of 818
  probes over the whole trial window, which includes recovery).
- **Every BGP session Established, every expected route present with full
  ECMP, every interface up.** The only failing checks were `probe_loss` and
  `probe_latency`.
- Detected after 0.408 s. Diagnosis `dataplane_degradation` (correct in 10/10).

## Evidence

```
failing checks under fault:
  probe_loss:host1:host1-to-host2      expected <= 0%   observed 20% (4/5 replies)
  probe_latency:host1:host1-to-host2   expected <= 20 ms observed 50.760 ms
  probe_loss:host2:host2-to-host1      expected <= 0%   observed 20%
  probe_latency:host2:host2-to-host1   expected <= 20 ms observed 51.046 ms
remediation engine: no_action. No control-plane fault matches the failing checks.
```

Both directions show the same added delay. That points to a component on the
shared path that delays packets in one direction (each RTT crosses it once),
not to a routing change. The host-side link is the only element both
directions share outside the routers. Inspecting it (output from a hand-run
reproduction of the same fault at 08:26 UTC):

```
$ docker exec clab-netlab-bgp-host1 tc qdisc show dev eth1
qdisc netem 800c: root refcnt 11 limit 1000 delay 50ms loss 20% seed 17794036233616492814
# after clearing:
qdisc noqueue 0: root refcnt 2
```

## Root cause

A `netem` queueing discipline on host1's data interface (eth1) added 50 ms of
delay and dropped 20 % of egress packets. Routing was unaffected, so no
routing-level signal existed.

## Resolution

The remediation engine correctly declined to act, because no automated action
is defined for data-plane degradation. The qdisc was removed by the harness
(`tc qdisc del dev eth1 root`). All checks passed 0.32 s later and remained
passing for the 5 s observation window.

## Follow-ups

- Session- and route-based monitoring cannot see this class of fault. The
  host-to-host probe alerts (`NetlabProbeLoss`, `NetlabProbeLatencyHigh`,
  `NetlabDataPlaneDegradedRoutingHealthy`) are what caught it.
- Add per-interface `tc -s qdisc` and error counters to the collector, so the
  diagnosis can point to the exact interface instead of a host link.
