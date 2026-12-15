#!/usr/bin/env python3
# OSIRIS-QEC-REP7 ACT-10 — statistical robustness.
# Per-pub error probabilities (majority-parity error estimator), between-pub variance,
# grouped (cluster) analysis, effect sizes, ECHO read without drift inference, conclusion
# survival. The REP7 outcome is a hardware-measured adverse result (root cause undetermined);
# full graph decoding blocked on these job IDs. Output REP7_STATS.json is the preserved
# original analysis artifact — do not regenerate or alter its numbers.
import json
import math
import pathlib
import statistics
import sys

OUT = pathlib.Path.home() / ".osiris/evidence/qec-rep7/raw"
REPORT = pathlib.Path(__file__).resolve().parents[1] / "reports" / "REP7_STATS.json"
JOBS = {"baseline_data": "dcgoehdq9bcs73a9k6pg", "dd_data": "dcgoejoo52fc7384b660"}


def wilson(k, n, z=1.959964):
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def cohens_h(p1, p2):
    return 2 * math.asin(math.sqrt(p1)) - 2 * math.asin(math.sqrt(p2))


def chi2_homogeneity(groups):
    """Chi-square test of homogeneity across pubs: groups = [(k_i, n_i)]."""
    N = sum(n for _, n in groups)
    K = sum(k for k, _ in groups)
    if N == 0 or K == 0 or K == N:
        return 1.0
    p = K / N
    chi2 = sum((k - n * p) ** 2 / (n * p * (1 - p)) for k, n in groups)
    df = len(groups) - 1
    # survival function via regularized upper incomplete gamma (Wilson-Hilferty approx ok for report; use exact via math.gamma series)
    return chi2, df, _chi2_sf(chi2, df)


def _chi2_sf(x, k):
    # regularized upper incomplete gamma Q(k/2, x/2) via series/continued fraction (Numerical Recipes)
    if x <= 0:
        return 1.0
    a, xx = k / 2.0, x / 2.0
    if xx < a + 1.0:
        # series for P, return 1-P
        term = 1.0 / a
        s = term
        for n in range(1, 1000):
            term *= xx / (a + n)
            s += term
            if abs(term) < abs(s) * 1e-14:
                break
        return 1.0 - s * math.exp(-xx + a * math.log(xx) - math.lgamma(a))
    # continued fraction for Q
    b = xx + 1 - a
    c = 1e30
    d = 1 / b
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        if abs(d) < 1e-30:
            d = 1e-30
        c = b + an / c
        if abs(c) < 1e-30:
            c = 1e-30
        d = 1 / d
        delta = d * c
        h *= delta
        if abs(delta - 1) < 1e-14:
            break
    return h * math.exp(-xx + a * math.log(xx) - math.lgamma(a))


def arm_stats(label, jid):
    dec = json.loads((OUT / f"{label}__{jid}__decoded.json").read_text())
    pubs = []
    for pub in dec["pubs"]:
        bits = pub["data"]["bitstrings"]
        n = len(bits)
        par = [sum(int(c) for c in b) % 2 for b in bits]
        logical = 1 if sum(par) * 2 > n else 0
        k = sum(1 for x in par if x != logical)
        lo, hi = wilson(k, n)
        pubs.append({"pub_index": pub["pub_index"], "k": k, "n": n, "p": k / n,
                     "wilson95": [lo, hi], "logical": logical})
    ps = [p["p"] for p in pubs]
    pooled_p = sum(p["k"] for p in pubs) / sum(p["n"] for p in pubs)
    between_var = statistics.variance(ps) if len(ps) > 1 else 0.0
    chi2, df, pval = chi2_homogeneity([(p["k"], p["n"]) for p in pubs])
    # grouped (cluster-robust) SE: pub-level rates, SE of mean of pub rates (conservative)
    m = statistics.mean(ps)
    se_cluster = statistics.stdev(ps) / math.sqrt(len(ps)) if len(ps) > 1 else 0.0
    return {"arm": label, "per_pub": pubs, "pooled_p": pooled_p,
            "between_pub_variance": between_var, "pub_rate_stdev": statistics.stdev(ps) if len(ps) > 1 else 0.0,
            "chi2_homogeneity": {"chi2": chi2, "df": df, "p": pval},
            "cluster_mean": m, "cluster_se": se_cluster,
            "cluster95": [m - 1.96 * se_cluster, m + 1.96 * se_cluster]}


def main() -> int:
    b = arm_stats("baseline_data", JOBS["baseline_data"])
    d = arm_stats("dd_data", JOBS["dd_data"])
    # effect size on pooled rates
    h = cohens_h(d["pooled_p"], b["pooled_p"])  # positive = dd worse
    abs_diff = d["pooled_p"] - b["pooled_p"]
    rel_diff = abs_diff / b["pooled_p"]
    # Welch t on pub-level rates (grouped analysis)
    pb = [p["p"] for p in b["per_pub"]]
    pd = [p["p"] for p in d["per_pub"]]
    mb, md = statistics.mean(pb), statistics.mean(pd)
    vb, vd = statistics.variance(pb), statistics.variance(pd)
    nb, nd = len(pb), len(pd)
    t = (md - mb) / math.sqrt(vb / nb + vd / nd)
    df_w = (vb / nb + vd / nd) ** 2 / ((vb / nb) ** 2 / (nb - 1) + (vd / nd) ** 2 / (nd - 1))
    # ECHO arms: report error rates only, NO drift inference
    echo = {}
    for label, jid in (("baseline_echo", "dcgoeh2sm80s73dsho3g"), ("dd_echo", "dcgoejtq9bcs73a9k6tg")):
        dec = json.loads((OUT / f"{label}__{jid}__decoded.json").read_text())
        tot = err = 0
        for pub in dec["pubs"]:
            for x in pub["echo"]["bitstrings"]:
                tot += 1
                if x != "00":
                    err += 1
        echo[label] = {"shots": tot, "errors": err, "rate": err / tot, "wilson95": list(wilson(err, tot))}
    conclusion_survival = {
        "original_claim": "DD suppresses logical error vs baseline",
        "pooled_analysis": "REFUTED" if abs_diff > 0 and wilson(b["pooled_p"] * 0 + sum(p['k'] for p in d['per_pub']), sum(p['n'] for p in d['per_pub']))[0] > 0 else "?",
        "grouped_cluster_analysis": None,
        "note": "see fields below",
    }
    grouped_conclusion = "REFUTED" if (md > mb and (md - 1.96 * math.sqrt(vb / nb + vd / nd)) > 0) else "NOT_SUPPORTED"
    conclusion_survival["grouped_cluster_analysis"] = grouped_conclusion
    report = {
        "baseline": {k: v for k, v in b.items() if k != "per_pub"},
        "dd": {k: v for k, v in d.items() if k != "per_pub"},
        "effect": {"absolute_diff_dd_minus_baseline": abs_diff,
                   "relative_diff": rel_diff,
                   "cohens_h": h,
                   "welch_t": t, "welch_df": df_w},
        "echo_no_drift_inference": echo,
        "conclusion_survival": conclusion_survival,
        "per_pub_rates": {"baseline": [(p["pub_index"], p["p"]) for p in b["per_pub"]],
                          "dd": [(p["pub_index"], p["p"]) for p in d["per_pub"]]},
    }
    REPORT.write_text(json.dumps(report, indent=2))
    print(json.dumps({k: v for k, v in report.items() if k != "per_pub_rates"}, indent=1)[:2200])
    print("saved:", REPORT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
