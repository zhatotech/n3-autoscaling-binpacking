# Dispersion-Actuation Principle — Code and Dataset

Source code and sealed experimental data for the manuscript:

> **"The Dispersion-Actuation Principle: Unveiling Non-Linear Resource Contention
> in Joint Microservice Autoscaling and Bin-Packing on Kubernetes"**

submitted to the *Journal of Grid Computing* (Springer).

---

## Overview

This repository releases the implementation and the deterministic experimental
dataset behind a **2×2 factorial campaign (N = 40)** that studies the interaction
between **load-metric microservice autoscaling** (factor **A**) and **2D
First-Fit Decreasing (FFD) bin-packing placement** (factor **B**) on Kubernetes.

The four experimental cells are:

| Cell | Configuration | Meaning |
|------|---------------|---------|
| S1   | **A0B0**      | Static replicas + default spread scheduler (baseline) |
| S2   | **A1B0**      | Actuated autoscaling + default spread scheduler |
| S3   | **A0B1**      | Static replicas + 2D-FFD bin-packing scheduler |
| S4   | **A1B1**      | Actuated autoscaling + 2D-FFD bin-packing scheduler |

The campaign applies a **randomized complete block design (RCBD)** with 10
blocks (B01–B10) and 4 cells per block (S1–S4), yielding **40 sealed runs**.
Each run executes a 180 s Online Boutique workload with a quiescent → ramp →
surge traffic profile (1 → 2 → 5 RPS) and records per-request latency and
per-pod CPU energy.

## Repository layout

```
.
├── README.md
├── LICENSE                    # code license (see License section)
├── .gitignore
├── code/
│   ├── controller/            # A1 load-metric autoscaler (Python, stdlib)
│   ├── scheduler/             # B1 2D FFD bin-packing placement policy (Python, stdlib)
│   ├── collector/             # Locust traffic generator + telemetry writer
│   ├── manifests/             # Kubernetes YAML (namespace, RBAC, Online Boutique, controller)
│   ├── tools/                 # run planning, execution, verification, reconciliation
│   ├── analysis/              # RCBD two-way ANOVA + descriptive statistics (Python, stdlib)
│   └── tests/                 # deterministic verification harness (offline test suite)
├── data/
│   ├── m2.3-campaign/         # sealed evidence: 40 runs + CAMPAIGN_INDEX.json + SHA256SUMS
│   ├── m2.3-control-r1/       # control 1: frontend no-limit (control) + with-limit (repro)
│   └── m2.3-control-r2/       # control 2: backend no-limit (10 PASS + preserved invalid attempt)
└── docs/
    ├── PROVENANCE.md          # testbed, cluster, protocol, integrity chain
    ├── DATASET.md             # dataset schema and file formats
    └── CONTROL_CAMPAIGNS.md   # no-limit control campaigns and the mechanism correction
```

## Code components

| Path | Purpose |
|------|---------|
| `code/controller/` | The **A1** actuation controller: a load-metric (RPS-per-pod) autoscaler with a p90 guardrail, implemented in Python standard library (no external deps). |
| `code/scheduler/` | The **B1** placement policy (`policy.py`): a deterministic 2D (CPU + memory) First-Fit Decreasing bin-packing scheduler, pure Python standard library. |
| `code/collector/` | The **traffic generator** (`locustfile.py`) that replays the deterministic 1→2→5 RPS profile and captures per-request raw latency, plus `telemetry_writer.py`. |
| `code/manifests/` | Kubernetes deployment manifests: namespace quota, controller RBAC, the full Online Boutique microservice suite, and the controller deployment. |
| `code/tools/` | Campaign tooling: `run_plan.py` (RCBD plan), `execute_a1b0_campaign.py`, `verify_run.py` (16-gate verifier), `reconcile_metric.py` (dual-gate reconciliation), `analyze_run.py`, `render_manifests.py`, `config_provenance.py`. |
| `code/tests/` | The offline verification harness that pins deterministic behaviour (166/166 checks in the confirmatory campaign). |
| `code/analysis/` | `statistical_analysis.py`: reproduces the RCBD two-way ANOVA and per-cell descriptive statistics (both endpoints) directly from the sealed dataset, in pure stdlib. |

> **Note.** The controller/collector deliberately use **Python standard library
> only** (plus Locust for the load generator) so the whole pipeline is
> reproducible without third-party runtime dependencies.

## Dataset

`data/m2.3-campaign/` contains the sealed evidence for all 40 runs, organised
as `B{01..10}/B{XX}_R{01..04}_S{1..4}_A{B}{B}/`. Each run directory contains:

- `http_traces.csv` — per-request HTTP latency trace
- `telemetry_metrics.csv` — per-second CPU energy (Riemann sum) and pod metrics
- `pod_lifecycle_events.json` — pre/post-run pod placement and restart accounting
- `run_receipt.json` — traffic profile, telemetry summary, hygiene gates, Prometheus queries
- `manifest.json` — per-file SHA-256 checksums for the run
- `run_summary.json` — run-level result (p90 latency, CPU energy, PASS/FAIL)
- `checksums.sha256` — integrity chain

Campaign-level integrity anchors: `CAMPAIGN_INDEX.json` (all 40 runs + seeds +
per-run SHA-256) and `SHA256SUMS` / `MANIFEST_SHA256.txt`.

See [docs/DATASET.md](docs/DATASET.md) for the full schema.

## Control campaigns (no-limit)

In response to reviewer feedback, two control campaigns were run to isolate
whether the tail-latency collapse is caused by the CPU limits themselves (CFS
throttling) or by co-location resource contention. Both reuse the same testbed,
workload, and sealing/verification pipeline as the main campaign.

- **`data/m2.3-control-r1/`** — *frontend no-limit*: removing the CPU limit on
  the frontend alone (`control/`, 10 runs) produced no measurable change (a
  null result); a with-limit reproduction (`repro/`, 10 runs) confirmed the
  baseline is reproducible.
- **`data/m2.3-control-r2/`** — *backend no-limit*: removing the CPU limit on
  the frontend and the four heavy backend services (`backend/`, 10 PASS runs)
  did not relieve the collapse — tail latency instead increased relative to the
  limited baseline (90th percentile 258 ms vs 115 ms; 99th percentile 512 ms).
  A preserved invalid attempt (`backend-INVALID-attempt1-oomkill/`) is kept for
  transparency but is not part of the 10-run PASS result.

Taken together, these controls show the collapse is driven by co-location
resource contention rather than by CFS quota exhaustion, and that the per-pod
CPU limits play a protective role. The revised manuscript (§5.3 and the
Discussion) reports this corrected mechanism. See
[docs/CONTROL_CAMPAIGNS.md](docs/CONTROL_CAMPAIGNS.md) for the full protocol
and results.

## Testbed (corrected)

The campaign ran on a dedicated 4-node k3s research cluster
(`phd-research`):

- **8 vCPU total** (2 vCPU × 4 nodes), **~15.3 GiB RAM** (~3.8 GiB/node)
- **Ubuntu 24.04.5 LTS**, kernel **6.8.0-147-generic**
- **Kubernetes v1.36.2+k3s1**, containerd 2.3.2-k3s2
- Workload: Online Boutique v0.10.0 (11 services + controller), CPU request/limit
  100/200 mcore, memory 128/256 MiB, CFS period 100 ms / quota 20,000 µs

> An earlier draft of the manuscript (and the campaign ledger) referenced a
> 48 vCPU / Ubuntu 22.04 / Kubernetes v1.28.2 cluster. That specification was
> stale — it described a larger cluster used before the research was migrated
> to the dedicated 8 vCPU cluster. The corrected specification above is the
> environment in which **all 40 campaign runs** were actually executed
> (verified from node snapshots captured during the campaign).

## Reproducing the results

1. Provision a 4-node k3s cluster matching the testbed above.
2. Apply the manifests: `kubectl apply -f code/manifests/`.
3. Create the handshake secret at deploy time (never committed):
   `kubectl create secret generic a1b0-controller-token --from-literal=token=<value>`
4. Generate the RCBD plan and run the campaign:
   `python3 code/tools/run_plan.py` then `python3 code/tools/execute_a1b0_campaign.py`.
5. Verify each run: `python3 code/tools/verify_run.py`.
6. Reproduce the inferential statistics (RCBD ANOVA + descriptive stats):
   `python3 code/analysis/statistical_analysis.py`.

## Integrity & determinism

Every run is **sealed**: per-file SHA-256 checksums (`manifest.json`,
`checksums.sha256`), a campaign-level `SHA256SUMS`, and a `CAMPAIGN_INDEX.json`
binding each run to its block, cell, seed, and receipt hash. `verify_run.py`
applies a 16-gate PASS/FAIL verdict (baseline replica count, pod status,
restart delta, host CPU idle, TIME-WAIT drainage, lockfile hygiene, request
conservation, p90 tolerance).

## Citation

If you use this code or dataset, please cite the manuscript above. A
machine-readable citation will be added on publication.

## License

- **Code**: MIT License (see [LICENSE](LICENSE)).
- **Data** (`data/`): Creative Commons Attribution 4.0 (CC-BY-4.0).

*License terms are provisional and subject to the author's final choice.*
