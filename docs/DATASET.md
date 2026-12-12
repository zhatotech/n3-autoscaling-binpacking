# Dataset Schema — M2.3 Factorial Campaign

## Structure

```
data/m2.3-campaign/
├── CAMPAIGN_INDEX.json
├── SHA256SUMS
├── MANIFEST_SHA256.txt
└── B{01..10}/
    └── B{XX}_R{01..04}_S{1..4}_A{B}{B}/
        ├── manifest.json
        ├── run_receipt.json
        ├── run_summary.json
        ├── pod_lifecycle_events.json
        ├── http_traces.csv
        ├── telemetry_metrics.csv
        └── checksums.sha256
```

Each block `B{XX}` contains four runs (R01–R04), one per cell. The cell label in
the directory name encodes the configuration (e.g. `S4_A1B1` = actuated
autoscaling + FFD bin-packing).

## CAMPAIGN_INDEX.json

Top-level index (schema `m2.3.campaign-index/v1`) with `run_count` and a `runs`
array; each entry records `run_id`, `block_id`, `cell_id`, `configuration`,
`seed_id`, `status`, `latency_p90_ms`, `cpu_energy_millicore_sec`, `relpath`,
and `sha256`.

## Per-run files

### `run_receipt.json` (schema `m2.3.run-receipt/v1`)

- `run_id`, `block_id`, `seed_id`, `cell_id`, `configuration`
- `target_cluster_ip`, `target_namespace`
- `timestamps`: `start_iso`, `warmup_end_iso`, `measurement_end_iso`,
  `cooldown_end_iso`, `end_iso`, `duration_s`, `time_scale`, `normative`
- `traffic_profile`: `total_requests`, `measurement_requests`,
  `successful_requests`, `failed_requests`, `failure_ratio`,
  `throughput_actual_rps`, `throughput_target_rps`, and per-phase `phase_results`
  (warmup 1.0 RPS, measurement 1.0/2.0/5.0 RPS, cooldown)
- `telemetry_metrics`: sampling interval, valid samples, `latency_p90_ms`,
  `latency_mean_ms`, `latency_p50_ms`, `latency_p99_ms`,
  `cpu_energy_millicore_sec`, `cpu_peak_millicores`, `cpu_mean_millicores`
- `cluster_hygiene`: pre/post-flight checks (baseline replicas, pod status,
  restart delta, host CPU idle, TIME-WAIT drainage, lockfile) and failures
- `evaluation_gate`: `status` (PASS), `eligibility`, `remarks`
- `prometheus`: `base_url` and metric queries
- `runner`: `version`, `time_scale`

### `run_summary.json`

- `run_id`, `block_id`, `cell_id`, `evidence_dir`, `receipt_sha256`,
  `manifest_sha256`, `status` (PASS), `latency_p90_ms`,
  `cpu_energy_millicore_sec`, `quarantine_satisfied`.

### `manifest.json` (schema `m2.3.artifact-manifest/v1`)

- `run_id`, `block_id`, `cell_id`, `configuration`, `seed_id`, `sealed_at_iso`
- `files[]`: per-file `name`, `bytes`, `sha256`
- `manifest_sha256`

### `pod_lifecycle_events.json`

Pre- and post-run pod inventory: per-pod `pod`, `uid`, `phase`, `ready`,
`deletion_timestamp`, `restart_count`, `node`; plus `oom_killed`,
`restart_delta`, `oom_killed_detected`, `collected_at_iso`.

### `http_traces.csv`

Per-request HTTP latency trace produced by the Locust collector.

### `telemetry_metrics.csv`

Per-second telemetry: CPU energy (Riemann integration over millicore-seconds)
and pod-level metrics, sampled at 1.0 s intervals (120 valid samples per run).

## Integrity

- Each run's `manifest.json` carries SHA-256 of every artifact file.
- `checksums.sha256` is the run-level checksum list.
- `SHA256SUMS` and `MANIFEST_SHA256.txt` anchor the whole campaign.
- `CAMPAIGN_INDEX.json` binds every run to its receipt SHA-256.

Verify with: `cd data/m2.3-campaign && sha256sum -c SHA256SUMS`
