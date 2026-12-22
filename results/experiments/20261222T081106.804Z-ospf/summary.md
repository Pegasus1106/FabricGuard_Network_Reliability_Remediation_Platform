# Experiment summary

- Inventory: `ospf.yml` digest `087580522036`, git `01235b3-dirty`
- Started 20261222T081107.485Z, finished 20261222T081653.031Z
- Host: macOS-27.2.1-arm64-arm-64bit-Mach-O, Docker 29.8.0 linux/arm64, 10 CPUs, 7.7 GiB visible to Docker
- Config: `{"trials": 10, "pre_fault_s": 3.0, "hold_s": 15.0, "detect_timeout_s": 30.0, "poll_interval_s": 0.5, "observation_window_s": 5.0, "restore_timeout_s": 90.0, "probe_interval_s": 0.05, "prometheus_url": "http://localhost:9090", "max_remediation_attempts": 3}`
- Timers: `{"ospf_hello": 1, "ospf_dead": 4}`

Values are median / p95 / worst case. Percentiles use the nearest-rank method; with 10 trials, p95 equals the worst case. Raw observations are in `trials.jsonl` and `trials.csv`.

Diagnosis columns count correct classifications at first detection / under the sustained fault.

| Scenario | Trials | Recovered | Detected | Diagnosis correct | Restored by | Detection (s) | Native convergence (s) | Restoration (s) | Repair after restore start (s) | Probe loss ratio | Lost probes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| ospf_link_down | 10 | 10 | 10 | 10 / 10 | remediation | 0.326 / 0.351 / 0.351 (n=10) | 0.0 / 0.0 / 0.0 (n=10) | 24.529 / 24.789 / 24.789 (n=10) | 9.052 / 9.31 / 9.31 (n=10) | 0.0 / 0.0 / 0.0 (n=10) | 0.0 / 0 / 0 (n=10) |
