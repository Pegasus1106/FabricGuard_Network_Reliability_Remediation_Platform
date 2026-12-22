# INC-002: bgpd stopped on spine1

**Source:** `results/experiments/20261222T073945.534Z-bgp/trials.jsonl`,
scenario `daemon_stop`, trial 2 (fault at 2026-12-22T07:45:23.669Z); FRR logs
from spine1 and leaf1 (`/tmp/frr.log`).
**Severity:** loss of redundancy (all leaf<->leaf traffic on spine2 only) for
about 24.9 s. Forwarding impact: 1 probe lost per direction (0.17 % of the window).

## Symptoms

- `daemon:spine1:bgpd` stopped. Sessions leaf1->spine1 and leaf2->spine1 went
  Idle, then Active (retrying).
- ECMP dropped from 2 to 1 next hop on leaf1 for 10.10.2.0/24 and 10.255.1.2/32,
  and on leaf2 for 10.10.1.0/24 and 10.255.1.1/32. Both leaves lost
  10.255.0.1/32 (spine1's loopback) entirely, which is expected because only
  spine1 originates it.
- spine1 lost all of its BGP routes.
- Detected after 0.435 s. Diagnosis `routing_daemon_down` was correct at
  detection and under the fault (in 10/10 trials).

## Evidence

```
07:45:23.674 spine1 BGP:   Terminating on signal
07:45:23.677 spine1 ZEBRA: client 16 disconnected 4 bgp routes removed from the rib
07:45:23.674 leaf1  BGP:   %ADJCHANGE: neighbor 10.0.0.0(spine1) Down Peer closed the session
07:45:24.686 leaf1  BGP:   Can't get remote address and port: Socket not connected   (retry every 5 s)
--- remediation: restart_daemon spine1 bgpd (at +15 s) ---
07:45:41.175 spine1 BGP:   Configuration Read in Took: 00:00:00
07:45:45.181 spine1 BGP:   %ADJCHANGE: neighbor 10.0.0.1(leaf1) Up / 10.0.0.3(leaf2) Up
07:45:46.332 spine1 BGP:   rcvd End-of-RIB from 10.0.0.1 and 10.0.0.3
```

Probe flows before the fault: host1->host2 via spine1 (leaf1 next hop
10.0.0.0), host2->host1 via spine2. Each direction lost exactly one probe.
Native convergence was 0.079 s, the slower of the two directions.

## Root cause

The bgpd process on spine1 was stopped (`watchfrr.sh stop bgpd`). Because it
exited cleanly, it closed its TCP sessions, so the leaves learned of the
failure immediately ("Peer closed the session") instead of after the 9 s hold
timer. zebra removed spine1's BGP routes. In this lab watchfrr is
intentionally not running (see methodology), so nothing restarted the daemon
automatically.

## Resolution

- **Native (FRR):** the leaves removed spine1 from their ECMP groups within
  about 0.08 s, and traffic continued via spine2. No automation was involved.
- **Automation:** at +15 s the remediation engine planned and executed
  `restart_daemon spine1 bgpd` (`watchfrr.sh start bgpd`, which also loads
  bgpd's config). The sessions were up 4 s later. All checks passed, and
  stayed passing for 5 s, at +24.9 s from the fault (repair 9.5 s).

## Follow-ups

- In production, keep watchfrr. It would have restarted bgpd in about 1 s.
- A crash (no clean close) would only be detected through the 9 s hold
  timer. BFD would shorten that and is not configured here.
- Graceful restart would keep spine1 forwarding during a planned restart.
  That is a deliberate trade-off, not tested here.
