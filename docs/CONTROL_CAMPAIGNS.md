# Control Campaigns — No-Limit (Mechanism Correction)

This document records the two control campaigns that resolved the paper's
mechanism claim. They answer the reviewers' question: is the tail-latency
collapse caused by the CPU limits themselves (CFS throttling), or by the
co-location resource contention produced by bin-packing?

## Conclusion

The collapse is driven by **co-location resource contention**, and the per-pod
CPU limits are **protective**. Removing the limits did not relieve the collapse;
it made tail latency worse.

## Campaign 1 — frontend no-limit (`data/m2.3-control-r1/`)

- **Condition:** CPU limit removed on the frontend service only; the backends
  keep their 200 mcore limits.
- **Result:** null — no measurable change in tail latency relative to the
  limited baseline.
- **`control/`:** 10 runs, frontend no-limit.
- **`repro/`:** 10 runs, with-limit reproduction (confirms the baseline is
  reproducible).

## Campaign 2 — backend no-limit (`data/m2.3-control-r2/`)

- **Condition:** CPU limit removed on the frontend and the four heavy backend
  services (currency, productcatalog, recommendation, redis-cart).
- **Result:** tail latency increased relative to the limited baseline:
  - 90th percentile: 258 ms (no-limit) vs 115 ms (limited)
  - 99th percentile: 512 ms (no-limit)
- **`backend/`:** 10 PASS runs (B01–B10, seeds 201–210).
- **`backend-INVALID-attempt1-oomkill/`:** one preserved invalid attempt
  (paymentservice OOMKill); kept for transparency, excluded from the 10-run
  result.

## Run-level statistics (campaign 2, n = 10)

| Run | Seed | P90 (ms) | P99 (ms) | E_cpu (mcore·s) |
|-----|------|----------|----------|-----------------|
| B01 | 201  | 233.6    | 385.1    | 2884.6          |
| B02 | 202  | 179.3    | 444.1    | 3045.5          |
| B03 | 203  | 314.7    | 627.3    | 3013.4          |
| B04 | 204  | 195.2    | 478.4    | 3127.1          |
| B05 | 205  | 201.6    | 387.0    | 3042.8          |
| B06 | 206  | 201.6    | 637.2    | 3236.7          |
| B07 | 207  | 348.2    | 644.0    | 3171.2          |
| B08 | 208  | 309.5    | 616.5    | 3248.9          |
| B09 | 209  | 223.7    | 393.9    | 3127.7          |
| B10 | 210  | 368.2    | 507.1    | 2934.1          |

Summary: P90 mean 257.6 ± 70.3 ms; P99 mean 512.1 ms; E_cpu mean
3083.2 ± 121.2 mcore·s.

## Interpretation

With limits, the co-located services contend for the node's CPU, and the finite
per-pod limit (200 mcore, i.e. a 20,000 µs CFS quota per 100 ms period) caps
their burst headroom. Removing the limit removes that cap; the services then
contend without bound, and tail latency rises. The quota is therefore a
*protective* mechanism, not the cause of the collapse. The revised manuscript
(§5.3 and the Discussion) reflects this corrected mechanism, and the neutral
title "Resource Contention" replaces the earlier "CFS Quota Thrashing".

## Integrity

Both campaigns follow the same sealing and verification discipline as the main
campaign: per-run `manifest.json` + `checksums.sha256`, campaign-level
`SHA256SUMS` / `MANIFEST_SHA256.txt`, and a `CONTROL_INDEX.json`. All runs were
executed on the dedicated research cluster over an SSH tunnel (metrics endpoint
on the loopback interface); no credentials are stored in the dataset.

## Data availability

The control datasets are released under the same terms as
`data/m2.3-campaign/` (CC-BY-4.0).
