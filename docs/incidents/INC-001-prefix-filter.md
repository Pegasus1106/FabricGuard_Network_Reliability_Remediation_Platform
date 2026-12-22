# INC-001: host1 cannot reach host2 while every BGP session is up

**Source:** `results/experiments/20261222T073945.534Z-bgp/trials.jsonl`,
scenario `prefix_filter`, trial 2 (fault at 2026-12-22T07:51:12.721Z), plus
the hand-run capture in [packet-analysis.md](../packet-analysis.md).
**Severity:** full loss of host1 <-> host2 for 25.6 s.

## Symptoms

- Probes host1->host2 and host2->host1: 377 of 597 lost in each direction
  (63 % over the trial window, which includes the recovery period).
- All 8 BGP session ends Established throughout. Session-based alerting would
  have stayed green.
- Detected 5.186 s after the change, first by probe loss.

## Evidence

| Time since fault | Observation |
|---|---|
| +5.07 s | (packet capture from the hand-run reproduction, same fault) spine1 sends leaf1 an UPDATE withdrawing 10.10.2.0/24. Keepalives continue. |
| +5.19 s | Detector: `probe_loss` on both probes ("4/5 replies"). The first diagnosis said `dataplane_degradation`, which was **wrong**: the route table in that poll had not yet caught up. |
| +15 s | Failing checks: `route:leaf1:10.10.2.0/24`, `route:spine1:10.10.2.0/24`, `route:spine2:10.10.2.0/24` (absent), no session failures. Diagnosis: `route_policy`, correct. |
| +15 s | `netlab remediate` plan: `restore_config leaf2`, diff `+ ip prefix-list PL-ORIGINATED seq 10 permit 10.10.2.0/24` / `+ no ip prefix-list PL-ORIGINATED seq 10 permit 10.10.20.0/24` |

Manual confirmation during the hand-run reproduction:

```
leaf2# show ip prefix-list PL-ORIGINATED
   seq 10 permit 10.10.20.0/24          <- typo
   seq 20 permit 10.255.1.2/32
leaf2# show bgp ipv4 unicast neighbors 10.0.0.2 advertised-routes
 *> 10.255.1.2/32 ...                   <- host prefix no longer advertised
leaf1$ ip route get 10.10.2.10
RTNETLINK answers: Network unreachable
```

## Root cause

leaf2's outbound prefix-list `PL-ORIGINATED` seq 10 was changed from
`10.10.2.0/24` to `10.10.20.0/24` (a typo). Route-map `RM-OUT` matches only
that list, so leaf2 stopped advertising its host network to both spines.
The spines withdrew it from leaf1. The BGP sessions were unaffected, because
policy controls what is exchanged, not whether the session is up. The change
took effect after FRR's 5 s route-map delay timer, so the impact started 5 s
after the edit.

## Resolution

The remediation engine detected that leaf2's running config differed from the
generated intent. It saved the running config to
`results/backups/20261222T075129.183Z/leaf2.conf` and applied the intended config
with `frr-reload.py --reload`. Validation passed 9.1 s after the restore started
(BGP re-advertisement plus the 5 s route-map delay). Total restoration was 25.6 s
from the fault, including the 15 s hold of the experiment.

## Follow-ups

- Alert on expected-route absence, not only on session state
  (`NetlabExpectedRouteMissing`, in place).
- Diagnosis at first detection was wrong in 4 of 10 trials of this scenario.
  Requiring two consecutive polls before classifying would trade about 1.5 s of
  detection latency for accuracy.
- Make config changes go through the inventory (`netlab apply`) rather than
  vtysh, so drift checks catch edits like this before they take effect.
