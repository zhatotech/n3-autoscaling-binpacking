# Statistical analysis (M2.3 factorial campaign)

`statistical_analysis.py` reproduces the inferential statistics for the
M2.3 factorial campaign (`N = 40` runs: 10 randomized blocks x 4 cells) from
the sealed run summaries under `data/m2.3-campaign/`.

The script is pure Python standard library (no numpy/scipy). The
F-distribution survival function (ANOVA p-value) and the Student-t quantile
(95% confidence intervals) are evaluated through a continued-fraction
expansion of the regularized incomplete beta function.

## Run

    python3 code/analysis/statistical_analysis.py [path/to/m2.3-campaign]

## Design

Two-Way Randomized Complete Block Design (RCBD), 2 x 2 factorial:

| Factor | Level 0 | Level 1 |
| --- | --- | --- |
| A (autoscaler) | A0: native CPU HPA | A1: reactive EWMA RPS+p90 |
| B (scheduler)  | B0: default scheduler | B1: 2D FFD bin-packing |

Model (per endpoint, per block `m`):

    y_ijm = mu + A_i + B_j + (A B)_ij + block_m + eps_ijm

Degrees of freedom: A = 1, B = 1, A x B = 1, block = 9, error = 27.

## Endpoints

* `cpu_energy_millicore_sec` — Riemann CPU energy.
* `latency_p90_ms` — tail latency (type-7 90th percentile).

## Key result

The A x B interaction on CPU energy is massive and statistically
overwhelming:

    F(1, 27) = 292.6811, p = 5.1e-16, eta^2_p = 0.9155

Over 91.5% of the treatment variance is explained by the non-linear coupling
between autoscaling and bin-packing alone. The same interaction is not
significant for tail latency p90 (`F(1, 27) = 0.448, p = 0.509`), showing a
latency/energy decoupling.
