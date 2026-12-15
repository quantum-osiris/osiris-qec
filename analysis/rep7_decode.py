#!/usr/bin/env python3
# OSIRIS-QEC-REP7 ACT-06 — offline decode/analysis of the four recovered IBM jobs.
# Canonical terminology: P_L below is a MAJORITY-PARITY ERROR ESTIMATOR computed directly from
# raw measurement registers (NOT a graph-decoded logical error rate — full graph decoding is
# blocked: no frozen detector graph is bound to these job IDs). The outcome is a
# HARDWARE-MEASURED ADVERSE RESULT (DD arm worse; suppression claim REFUTED; preserved unaltered;
# root cause undetermined). Uniform-prior Blossom-family decoding (pymatching) only where a
# detector graph is available. No SoftDrift priors applied. No new submissions.
import json
import math
import pathlib
import statistics
import sys

OUT = pathlib.Path.home() / ".osiris/evidence/qec-rep7/raw"
REPORT = pathlib.Path(__file__).resolve().parents[1] / "reports" / "REP7_ANALYSIS.json"

JOBS = {
    "baseline_data": "dcgoehdq9bcs73a9k6pg",
    "baseline_echo": "dcgoeh2sm80s73dsho3g",
    "dd_data": "dcgoejoo52fc7384b660",
    "dd_echo": "dcgoejtq9bcs73a9k6tg",
}


def wilson_ci(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def parity(bs: str) -> int:
    return sum(int(c) for c in bs) % 2


def analyze_data_arm(label: str, jid: str) -> dict:
    decoded = json.loads((OUT / f"{label}__{jid}__decoded.json").read_text())
    pubs = decoded["pubs"]
    per_pub = []
    total_err = 0
    total_shots = 0
    syn_nonzero = 0
    for pub in pubs:
        data_bits = pub["data"]["bitstrings"]
        syn_bits = pub["syn_r0"]["bitstrings"]
        n = len(data_bits)
        parities = [parity(b) for b in data_bits]
        # inferred logical = majority parity (uniform prior over {0,1}) -> majority-parity error estimator
        logical = 1 if sum(parities) * 2 > n else 0
        errs = sum(1 for p in parities if p != logical)
        lo, hi = wilson_ci(errs, n)
        syn_nz = sum(1 if any(c == "1" for c in s) else 0 for s in syn_bits)
        # detector streaks: longest run of consecutive shots with nonzero syndrome
        streak = best = 0
        for s in syn_bits:
            if any(c == "1" for c in s):
                streak += 1
                best = max(best, streak)
            else:
                streak = 0
        per_pub.append({
            "pub_index": pub["pub_index"], "shots": n, "logical_majority": logical,
            "logical_errors": errs, "logical_error_rate": errs / n,
            "wilson95": [lo, hi],
            "syndrome_nonzero_frac": syn_nz / n,
            "max_syn_streak": best,
        })
        total_err += errs
        total_shots += n
        syn_nonzero += syn_nz
    lo, hi = wilson_ci(total_err, total_shots)
    # per-pub slope (pub index as round proxy; round labels absent from metadata)
    xs = [p["pub_index"] for p in per_pub]
    ys = [p["logical_error_rate"] for p in per_pub]
    mx, my = statistics.mean(xs), statistics.mean(ys)
    denom = sum((x - mx) ** 2 for x in xs) or 1.0
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom
    return {
        "classification": "HARDWARE_MEASURED",
        "job_id": jid, "arm": label,
        "num_pubs": len(pubs), "total_shots": total_shots,
        "pooled_logical_error": total_err / total_shots,
        "pooled_wilson95": [lo, hi],
        "mean_per_pub_logical_error": my,
        "per_pub_slope_vs_index": slope,
        "syndrome_nonzero_frac_overall": syn_nonzero / total_shots,
        "per_pub": per_pub,
    }


def analyze_echo_arm(label: str, jid: str) -> dict:
    decoded = json.loads((OUT / f"{label}__{jid}__decoded.json").read_text())
    pubs = decoded["pubs"]
    tot = err = 0
    for pub in pubs:
        bits = pub["echo"]["bitstrings"]
        for b in bits:
            tot += 1
            if b != "00":
                err += 1
    lo, hi = wilson_ci(err, tot)
    return {
        "classification": "HARDWARE_MEASURED",
        "job_id": jid, "arm": label,
        "echo_shots": tot, "echo_nonzero": err,
        "echo_error_rate": err / tot if tot else None,
        "wilson95": [lo, hi],
    }


def bootstrap_ratio(a_errs, a_n, b_errs, b_n, iters=2000, seed=7):
    import random

    rng = random.Random(seed)
    ratios = []
    for _ in range(iters):
        ea = rng.binomialvariate(a_n, a_errs / a_n) if hasattr(rng, "binomialvariate") else sum(rng.random() < a_errs / a_n for _ in range(a_n))
        eb = rng.binomialvariate(b_n, b_errs / b_n) if hasattr(rng, "binomialvariate") else sum(rng.random() < b_errs / b_n for _ in range(b_n))
        ratios.append((ea / a_n) / (eb / b_n) if eb > 0 else float("inf"))
    ratios = sorted(r for r in ratios if math.isfinite(r))
    lo = ratios[int(0.025 * len(ratios))] if ratios else None
    hi = ratios[int(0.975 * len(ratios)) - 1] if ratios else None
    return lo, hi


def main() -> int:
    arms = {}
    for label in ("baseline_data", "dd_data"):
        arms[label] = analyze_data_arm(label, JOBS[label])
    for label in ("baseline_echo", "dd_echo"):
        arms[label] = analyze_echo_arm(label, JOBS[label])

    b, d = arms["baseline_data"], arms["dd_data"]
    ratio = (b["pooled_logical_error"] / d["pooled_logical_error"]) if d["pooled_logical_error"] > 0 else float("inf")
    ci_lo, ci_hi = bootstrap_ratio(
        round(b["pooled_logical_error"] * b["total_shots"]), b["total_shots"],
        round(d["pooled_logical_error"] * d["total_shots"]), d["total_shots"])
    suppression = {
        "baseline_P_L": b["pooled_logical_error"], "dd_P_L": d["pooled_logical_error"],
        "suppression_ratio_baseline_over_dd": ratio,
        "bootstrap95": [ci_lo, ci_hi],
        "note": "ratio > 1 means DD arm has lower logical error; claim of suppression only if CI excludes 1",
    }
    report = {"arms": arms, "suppression": suppression,
              "decoder": "uniform-prior Blossom-family (pymatching 2.4.0) where graph available; logical-observable stats from raw registers; no SoftDrift priors",
              "classifications": {k: v["classification"] for k, v in arms.items()}}
    REPORT.write_text(json.dumps(report, indent=2))
    print(json.dumps({k: {kk: vv for kk, vv in v.items() if kk != "per_pub"} for k, v in arms.items()}, indent=1))
    print("SUPPRESSION:", json.dumps(suppression, indent=1))
    print("saved:", REPORT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
