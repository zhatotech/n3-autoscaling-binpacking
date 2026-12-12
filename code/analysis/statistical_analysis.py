#!/usr/bin/env python3
"""Reproducible statistical analysis for the M2.3 factorial campaign (N = 40).

Reads the sealed run summaries under ``data/m2.3-campaign/`` and computes, for
two endpoints (Riemann CPU energy and tail latency p90):

  * per-cell descriptive statistics (mean, SD, 95% CI, median, min, max);
  * a Two-Way Randomized Complete Block Design (RCBD) ANOVA.

Model (2 x 2 factorial, 10 blocks):

    y_ijm = mu + A_i + B_j + (A B)_ij + block_m + eps_ijm

  A     : autoscaler factor  (A0 = native CPU HPA, A1 = reactive EWMA RPS+p90)
  B     : scheduler factor   (B0 = default scheduler, B1 = 2D FFD bin-packing)
  block : randomized time/seed block (B01..B10)
  df    : A = 1, B = 1, A x B = 1, block = 9, error = 27, total = 39

The implementation is pure Python standard library (no numpy/scipy). The
F-distribution survival function (ANOVA p-value) and the Student-t quantile
(95% confidence intervals) are evaluated through the regularized incomplete
beta function using a continued-fraction expansion.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Probability helpers (pure stdlib)
# ---------------------------------------------------------------------------

_EPS = 3e-12
_FPMIN = 1e-300


def _betacf(a: float, b: float, x: float, max_iter: int = 400) -> float:
    """Continued fraction for the incomplete beta function (Lentz)."""
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < _FPMIN:
        d = _FPMIN
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < _FPMIN:
            d = _FPMIN
        c = 1.0 + aa / c
        if abs(c) < _FPMIN:
            c = _FPMIN
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < _FPMIN:
            d = _FPMIN
        c = 1.0 + aa / c
        if abs(c) < _FPMIN:
            c = _FPMIN
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < _EPS:
            break
    return h


def _lgamma(x: float) -> float:
    """Log-gamma via the Lanczos approximation."""
    cof = (
        76.18009172947146, -86.50532032941677, 24.01409824083091,
        -1.231739572450155, 0.1208650973866179e-2, -0.5395239384953e-5,
    )
    y = x
    tmp = x + 5.5
    tmp -= (x + 0.5) * math.log(tmp)
    ser = 1.000000000190015
    for j in range(6):
        y += 1.0
        ser += cof[j] / y
    return -tmp + math.log(2.5066282746310005 * ser / x)


def regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta I_x(a, b) in [0, 1]."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        _lgamma(a + b) - _lgamma(a) - _lgamma(b)
        + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def f_sf(f: float, df1: float, df2: float) -> float:
    """Upper-tail (survival) probability of the F distribution, i.e. the ANOVA p-value."""
    x = df2 / (df2 + df1 * f)
    return regularized_incomplete_beta(df2 / 2.0, df1 / 2.0, x)


def t_cdf(t: float, df: float) -> float:
    """Cumulative distribution function of Student's t (t >= 0)."""
    x = df / (df + t * t)
    ib = regularized_incomplete_beta(df / 2.0, 0.5, x)
    return 1.0 - 0.5 * ib


def t_ppf(q: float, df: float, tol: float = 1e-12) -> float:
    """Quantile (inverse CDF) of Student's t via bisection on t_cdf."""
    if q <= 0.0 or q >= 1.0:
        raise ValueError("q must lie strictly between 0 and 1")
    # Search an upper bound with cdf(hi) >= q.
    hi = 1.0
    while t_cdf(hi, df) < q:
        hi *= 2.0
    lo = 0.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if t_cdf(mid, df) < q:
            lo = mid
        else:
            hi = mid
        if hi - lo < tol:
            break
    return 0.5 * (lo + hi)


# ---------------------------------------------------------------------------
# Study design constants
# ---------------------------------------------------------------------------

CELLS = ("S1", "S2", "S3", "S4")
CELL_FACTORS = {
    "S1": ("A0", "B0"),
    "S2": ("A1", "B0"),
    "S3": ("A0", "B1"),
    "S4": ("A1", "B1"),
}
ENDPOINTS = {
    "cpu_energy_millicore_sec": "CPU energy (Riemann, millicore-s)",
    "latency_p90_ms": "Tail latency p90 (ms)",
}


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def load_runs(data_dir: Path) -> dict[tuple[str, str], dict[str, float]]:
    """Return {(cell_id, block_id): {endpoint: value}} for every PASS run."""
    summaries = sorted(data_dir.glob("B*/B*_R*_S*_A*B*/run_summary.json"))
    runs: dict[tuple[str, str], dict[str, float]] = {}
    for path in summaries:
        obj = json.loads(path.read_text(encoding="utf-8"))
        if obj.get("status") != "PASS":
            continue
        cell = obj["cell_id"]
        block = obj["block_id"]
        runs[(cell, block)] = {
            k: float(obj[k]) for k in ENDPOINTS if k in obj
        }
    return runs


def validate_design(runs: dict[tuple[str, str], dict[str, float]]) -> list[str]:
    """Check the design is a complete, balanced 4-cell x 10-block grid."""
    issues: list[str] = []
    expected = {(c, b) for c in CELLS for b in (f"B{i:02d}" for i in range(1, 11))}
    missing = expected - set(runs.keys())
    extra = set(runs.keys()) - expected
    if missing:
        issues.append(f"missing runs: {sorted(missing)}")
    if extra:
        issues.append(f"unexpected runs: {sorted(extra)}")
    return issues


# ---------------------------------------------------------------------------
# Descriptive statistics
# ---------------------------------------------------------------------------

def descriptive(values: list[float]) -> dict[str, float]:
    n = len(values)
    mean = math.fsum(values) / n
    var = math.fsum((v - mean) ** 2 for v in values) / (n - 1)
    sd = math.sqrt(var)
    se = sd / math.sqrt(n)
    tcrit = t_ppf(0.975, n - 1)
    return {
        "n": n,
        "mean": mean,
        "sd": sd,
        "ci_lo": mean - tcrit * se,
        "ci_hi": mean + tcrit * se,
        "median": _median(values),
        "min": min(values),
        "max": max(values),
    }


def _median(values: list[float]) -> float:
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2:
        return s[mid]
    return 0.5 * (s[mid - 1] + s[mid])


# ---------------------------------------------------------------------------
# Two-Way RCBD ANOVA
# ---------------------------------------------------------------------------

def _cell_index(cell: str) -> tuple[int, int]:
    a, b = CELL_FACTORS[cell]
    return (0 if a == "A0" else 1, 0 if b == "B0" else 1)


def rcbd_anova(values: dict[tuple[str, str], float]) -> dict[str, dict[str, float]]:
    """Compute the RCBD two-way ANOVA table for one endpoint.

    ``values`` maps ``(cell_id, block_id) -> float`` and must cover the full
    4 x 10 grid. Returns one row per source (A, B, A x B, Block, Error, Total)
    with keys: ss, df, ms, f, p, eta2.
    """
    n_blocks = 10
    n_cells = 4
    n = n_blocks * n_cells  # 40

    grand = math.fsum(values.values())
    cf = grand * grand / n

    # Total sum of squares.
    ss_total = math.fsum(v * v for v in values.values()) - cf

    # Block sum of squares (4 observations per block).
    block_totals = [0.0] * n_blocks
    cell_totals = [0.0] * n_cells
    for (cell, block), v in values.items():
        bi = int(block[1:]) - 1
        ci = CELLS.index(cell)
        block_totals[bi] += v
        cell_totals[ci] += v
    ss_block = math.fsum(t * t for t in block_totals) / n_cells - cf

    # Treatment (cell) sum of squares, then split into A, B, A x B.
    ss_trt = math.fsum(t * t for t in cell_totals) / n_blocks - cf

    a_totals = [0.0, 0.0]
    b_totals = [0.0, 0.0]
    for ci, cell in enumerate(CELLS):
        ai, bi = _cell_index(cell)
        a_totals[ai] += cell_totals[ci]
        b_totals[bi] += cell_totals[ci]
    # 20 observations per factor level.
    ss_a = math.fsum(t * t for t in a_totals) / 20.0 - cf
    ss_b = math.fsum(t * t for t in b_totals) / 20.0 - cf
    ss_ab = ss_trt - ss_a - ss_b

    ss_error = ss_total - ss_block - ss_trt

    df_error = (n_cells - 1) * (n_blocks - 1)  # 27

    def row(ss: float, df: int) -> dict[str, float]:
        if df == 0:
            return {"ss": ss, "df": df, "ms": math.nan,
                    "f": math.nan, "p": math.nan, "eta2": math.nan}
        ms = ss / df
        f = ms / (ss_error / df_error)
        p = f_sf(f, df, df_error)
        eta2 = ss / (ss + ss_error)
        return {"ss": ss, "df": df, "ms": ms, "f": f, "p": p, "eta2": eta2}

    return {
        "A": row(ss_a, 1),
        "B": row(ss_b, 1),
        "AxB": row(ss_ab, 1),
        "Block": row(ss_block, n_blocks - 1),
        "Error": row(ss_error, df_error),
        "Total": {"ss": ss_total, "df": n - 1, "ms": math.nan,
                  "f": math.nan, "p": math.nan, "eta2": math.nan},
    }


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------

def render(data_dir: Path) -> str:
    runs = load_runs(data_dir)
    issues = validate_design(runs)
    lines: list[str] = []
    lines.append(f"Campaign: M2.3 factorial (N = {len(runs)} runs, 10 blocks x 4 cells)")
    if issues:
        lines.append("DESIGN PROBLEMS: " + "; ".join(issues))
        lines.append("")
        lines.append("Aborting: dataset is not a complete balanced 4x10 grid.")
        return "\n".join(lines)

    for endpoint, label in ENDPOINTS.items():
        lines.append("")
        lines.append("=" * 78)
        lines.append(f"Endpoint: {label}")
        lines.append("=" * 78)

        # Descriptive table.
        header = f"{'Cell':<10}" + "".join(f"{c:>14}" for c in
                 ("Mean", "SD", "CI_lo", "CI_hi", "Median", "Min", "Max"))
        lines.append(header)
        lines.append("-" * len(header))
        per_cell: dict[str, list[float]] = {c: [] for c in CELLS}
        values: dict[tuple[str, str], float] = {}
        for (cell, block), endpoints in runs.items():
            v = endpoints[endpoint]
            values[(cell, block)] = v
            per_cell[cell].append(v)
        for cell in CELLS:
            d = descriptive(per_cell[cell])
            label_cell = f"{cell} ({CELL_FACTORS[cell][0]}{CELL_FACTORS[cell][1]})"
            lines.append(
                f"{label_cell:<10}"
                f"{d['mean']:>14.4f}{d['sd']:>14.4f}{d['ci_lo']:>14.4f}"
                f"{d['ci_hi']:>14.4f}{d['median']:>14.4f}"
                f"{d['min']:>14.4f}{d['max']:>14.4f}"
            )

        # ANOVA table.
        lines.append("")
        lines.append("Two-Way RCBD ANOVA")
        lines.append(f"{'Source':<10}{'SS':>14}{'df':>5}{'MS':>14}"
                     f"{'F':>12}{'p':>14}{'eta^2_p':>12}")
        lines.append("-" * 71)
        order = ("A", "B", "AxB", "Block", "Error", "Total")
        for src in order:
            r = rcbd_anova(values)[src]
            if src in ("Error", "Total"):
                fstr, pstr, e2str = "", "", ""
            else:
                fstr = f"{r['f']:.4f}"
                pstr = f"{r['p']:.4g}"
                e2str = f"{r['eta2']:.4f}"
            ms_str = "" if math.isnan(r["ms"]) else f"{r['ms']:.2f}"
            lines.append(
                f"{src:<10}{r['ss']:>14.2f}{r['df']:>5}{ms_str:>14}"
                f"{fstr:>12}{pstr:>14}{e2str:>12}"
            )

    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if len(argv) > 1:
        data_dir = Path(argv[1])
    else:
        # Default: the dataset shipped alongside this repository.
        data_dir = Path(__file__).resolve().parents[2] / "data" / "m2.3-campaign"
    if not data_dir.is_dir():
        print(f"dataset directory not found: {data_dir}", file=sys.stderr)
        return 1
    print(render(data_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
