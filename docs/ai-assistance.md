# Responsible use of AI tools

## AI-generated code

Most of this repository was drafted with an AI coding assistant. Nothing in
it is trusted because of where it came from. It is trusted only as far as it
has been tested against the running lab:

- 112 unit tests, with fixtures captured from real FRR 10.2.1 output, not
  invented JSON.
- 12 integration tests that inject faults into the live labs and check that
  the validators, diagnosis and remediation behave as claimed.
- Every documented behavior was observed in the lab before it was written
  down (for example the OSPF metric 20 -> 30 failover, or the empty
  frr-reload diff when configs are in sync).

Defects found by that testing and fixed before the experiments:

| Defect | How it was caught | Fix |
|---|---|---|
| The generated BGP config repeated FRR defaults (`timers bgp 3 9`, `bgp log-neighbor-changes`, `neighbor activate`), so a correct router always showed drift. | `frr-reload.py --test` against the live lab | Templates render FRR's canonical form |
| The drift parser treated "no Lines To Delete section" as unparseable, so in-sync routers showed as *unknown*. | `netlab drift` on the live lab | Parser handles omitted sections; fixture `frr_reload_test_in_sync.txt` |
| Routers kept Docker's default route via the management interface. A router that lost a data-plane route could send traffic to the management bridge. | Pinging an unrouted address returned no "unreachable" | `frr-start.sh` removes it; integration test asserts there is no router default route |
| OSPF validation passed while r1 still used the 3-hop path after a link was restored, because it only checked that the route was present. | Manual comparison with `show ip route` after remediation | Intent now computes shortest paths, and the check compares the actual next hops |
| Diagnosis returned "unknown" instead of "telemetry failure" when no node could be reached. | Unit test | Rule now keys on all collection checks being unknown |
| The stock image's watchfrr restarted a killed bgpd within a second, so a "daemon stop" was silently undone. | Manual experiment before writing the scenario | Lab starts daemons without watchfrr (documented trade-off) |

## Diagnostic summaries (optional component)

The optional "AI-assisted diagnosis" from the specification is implemented as
a **deterministic, rule-based** classifier (`netlab/diagnose.py`), not as an
LLM. Every statement it produces cites a check result. It never changes the
lab: configuration changes stay behind the remediation engine's deterministic
checks and the approval prompt.

It is evaluated against the known injected fault in every experiment trial,
twice:

- `diagnosis_correct`: at the moment of first detection.
- `diagnosis_under_fault_correct`: at the end of the 15 s hold.

Incorrect conclusions are kept in the results. During development the
classifier labeled the first detection of `prefix_filter` as
`dataplane_degradation`. That was wrong: the probes notice the missing route
before the route check on the next poll. The result was kept, and the second
evaluation was added to show that the classification is correct once the
evidence is complete. See [results.md](results.md) for the counts from the
final campaign.

An LLM summarizer could be added on top of `netlab diagnose`'s JSON output
(saved under `results/runs/*-diagnose.json`). It would have to be scored the
same way, with unsupported claims recorded, before being trusted.
