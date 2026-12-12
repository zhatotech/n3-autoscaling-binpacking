# Provenance — M2.3 Factorial Campaign

This document records the environment, protocol, and integrity chain behind the
dataset in `data/m2.3-campaign/`.

## Campaign identity

- **Campaign ID:** `M2.3_CAMPAIGN_FAKTORIAL_B01_B10`
- **Design:** 2×2 factorial (factor A = autoscaling, factor B = placement),
  randomized complete block design (RCBD), 10 blocks × 4 cells = **40 runs**.
- **Cell mapping:** S1 = A0B0, S2 = A1B0, S3 = A0B1, S4 = A1B1.
- **Seeds:** Seed-201 … Seed-210 (one per block; all 4 cells in a block share
  the block seed for within-block comparability).

## Cluster (dedicated research cluster)

- **Name:** `phd-research`
- **Nodes:** `phd-research-control` + `phd-research-worker-1/2/3`
- **Capacity / allocatable (per node):** 2 vCPU, ~4,009,840 KiB memory (~3.8 GiB)
- **Total:** 8 vCPU, ~15.3 GiB RAM
- **OS:** Ubuntu 24.04.5 LTS, kernel 6.8.0-147-generic
- **Kubernetes:** v1.36.2+k3s1, containerd 2.3.2-k3s2
- **Node creation timestamp:** 2026-10-05T00:15:47Z (nodes were already 2 vCPU
  at creation; verified from `nodes.selected.json` / `nodes.stdout` captured
  during the campaign on 2026-10-21)

## Workload

- **Application:** Online Boutique v0.10.0 (11 microservices + controller).
- **Pod spec:** CPU request 100 mcore / limit 200 mcore, memory 128/256 MiB,
  CFS period 100 ms, CFS quota 20,000 µs.
- **Traffic profile:** 180 s total — 30 s warmup (1 RPS), 120 s measurement
  (1 → 2 → 5 RPS), 30 s cooldown. Surge phase: 5.0 RPS (up to 400 concurrent
  client requests).

## Execution & sealing

- **Runner:** `m2.3-runner/1.0.0`.
- **Verifier:** `code/tools/verify_run.py` — 16-gate PASS/FAIL
  (baseline replica count, pod status 12/12, restart delta, host CPU idle ≤5%,
  TIME-WAIT drainage, lockfile hygiene, request conservation, p90 tolerance).
- **Integrity:** per-run `manifest.json` + `checksums.sha256`; campaign-level
  `SHA256SUMS` and `CAMPAIGN_INDEX.json` binding each run to block/cell/seed and
  receipt SHA-256.

## Specification correction note

An earlier version of the manuscript §4.2 (and the `testbed` field of the
statistical-analysis ledger) described a **48 vCPU / 93.6 GiB / Ubuntu 22.04 /
Kubernetes v1.28.2** cluster. That description was **stale**: it referred to a
larger cluster used before the research was migrated to the dedicated 8 vCPU
cluster because the larger cluster was considered excessive for the research
scope. Node snapshots captured during the campaign (2026-10-21) confirm the
environment was already **2 vCPU / ~3.8 GiB per node (8 vCPU / ~15 GiB total)
running Kubernetes v1.36.2+k3s1**. The corrected specification above (8 vCPU /
~15.3 GiB) reflects the environment in which the 40 runs were actually
executed.
