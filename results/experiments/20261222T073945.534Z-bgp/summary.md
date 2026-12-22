# Experiment summary

- Inventory: `bgp.yml` digest `340b1b391684`, git `e49a6c8`
- Started 20261222T073946.244Z, finished 20261222T080555.251Z
- Host: macOS-27.2.1-arm64-arm-64bit-Mach-O, Docker 29.8.0 linux/arm64, 10 CPUs, 7.7 GiB visible to Docker
- Config: `{"trials": 10, "pre_fault_s": 3.0, "hold_s": 15.0, "detect_timeout_s": 30.0, "poll_interval_s": 0.5, "observation_window_s": 5.0, "restore_timeout_s": 90.0, "probe_interval_s": 0.05, "prometheus_url": "http://localhost:9090", "max_remediation_attempts": 3}`
- Timers: `{"bgp_keepalive": 3, "bgp_holdtime": 9, "bgp_connect_retry": 5}`

Values are median / p95 / worst case. Percentiles use the nearest-rank method; with 10 trials, p95 equals the worst case. Raw observations are in `trials.jsonl` and `trials.csv`.

Diagnosis columns count correct classifications at first detection / under the sustained fault.

| Scenario | Trials | Recovered | Detected | Diagnosis correct | Restored by | Detection (s) | Native convergence (s) | Restoration (s) | Repair after restore start (s) | Probe loss ratio | Lost probes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| link_down | 10 | 10 | 10 | 10 / 10 | remediation | 0.303 / 0.331 / 0.331 (n=10) | 0.0 / 0.0 / 0.0 (n=10) | 19.867 / 19.981 / 19.981 (n=10) | 4.403 / 4.483 / 4.483 (n=10) | 0.0 / 0.0 / 0.0 (n=10) | 0.0 / 0 / 0 (n=10) |
| daemon_stop | 10 | 10 | 10 | 10 / 10 | remediation | 0.424 / 0.474 / 0.474 (n=10) | 0.102 / 0.129 / 0.129 (n=10) | 24.865 / 25.067 / 25.067 (n=10) | 9.482 / 9.559 / 9.559 (n=10) | 0.002 / 0.003 / 0.003 (n=10) | 2.0 / 4 / 4 (n=10) |
| prefix_filter | 10 | 10 | 10 | 6 / 10 | remediation | 6.618 / 6.915 / 6.915 (n=10) | n/a | 26.971 / 27.096 / 27.096 (n=10) | 10.607 / 10.642 / 10.642 (n=10) | 0.601 / 0.641 / 0.641 (n=10) | 748.5 / 754 / 754 (n=10) |
| netem | 10 | 10 | 10 | 10 / 10 | harness | 0.412 / 0.438 / 0.438 (n=10) | n/a | 15.799 / 15.844 / 15.844 (n=10) | 0.336 / 0.385 / 0.385 (n=10) | 0.146 / 0.168 / 0.168 (n=10) | 120.0 / 138 / 138 (n=10) |
| collector_stop | 10 | 10 | 10 | 10 / 10 | harness | 4.965 / 5.237 / 5.237 (n=10) | n/a | 19.876 / 20.618 / 20.618 (n=10) | 4.415 / 5.239 / 5.239 (n=10) | 0.0 / 0.0 / 0.0 (n=10) | 0.0 / 0 / 0 (n=10) |
