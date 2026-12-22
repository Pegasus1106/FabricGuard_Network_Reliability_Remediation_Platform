# Experiment summary

- Inventory: `bgp.yml` digest `340b1b391684`, git `01235b3`
- Started 20261222T080609.411Z, finished 20261222T081106.645Z
- Host: macOS-27.2.1-arm64-arm-64bit-Mach-O, Docker 29.8.0 linux/arm64, 10 CPUs, 7.7 GiB visible to Docker
- Config: `{"trials": 10, "pre_fault_s": 3.0, "hold_s": 15.0, "detect_timeout_s": 30.0, "poll_interval_s": 0.5, "observation_window_s": 5.0, "restore_timeout_s": 90.0, "probe_interval_s": 0.05, "prometheus_url": "http://localhost:9090", "max_remediation_attempts": 3}`
- Timers: `{"bgp_keepalive": 3, "bgp_holdtime": 9, "bgp_connect_retry": 5}`

Values are median / p95 / worst case. Percentiles use the nearest-rank method; with 10 trials, p95 equals the worst case. Raw observations are in `trials.jsonl` and `trials.csv`.

Diagnosis columns count correct classifications at first detection / under the sustained fault.

| Scenario | Trials | Recovered | Detected | Diagnosis correct | Restored by | Detection (s) | Native convergence (s) | Restoration (s) | Repair after restore start (s) | Probe loss ratio | Lost probes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| link_down_remote | 10 | 10 | 10 | 10 / 10 | remediation | 0.359 / 0.385 / 0.385 (n=10) | 0.136 / 0.158 / 0.158 (n=10) | 19.742 / 19.994 / 19.994 (n=10) | 4.42 / 4.633 / 4.633 (n=10) | 0.004 / 0.006 / 0.006 (n=10) | 4.0 / 6 / 6 (n=10) |
