#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build the HORUS-QE-01 THOTH curriculum manifest from the REP7 package (ACT-15 / closeout C).

Generates a self-contained `horus.thoth.manifest.v1` JSON for course `horus-qe-01`
("HORUS-QE-01 — Quantum Experimental Engineering") with 7 lessons, 7 laboratories and one
held-out examination `horus-qe-01-final`. All fixtures are SYNTHETIC/sanitized; no raw hardware
artifacts are embedded (they stay in the 0600 evidence dir, referenced by hash only).

Canonical REP7 terminology is embedded in the lessons:
majority-parity error estimator / hardware-measured adverse result /
full graph decoding blocked / root cause undetermined.

Usage:
    python build_horus_manifest.py [--out PATH]
Default output: horus_qe_01_manifest.json next to this script.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import subprocess

PKG = pathlib.Path(__file__).resolve().parent
REPO = PKG.parents[1]  # osiris-qec repo root

COURSE_SLUG = "horus-qe-01"
EXAM_SLUG = "horus-qe-01-final"

# Small deterministic synthetic fixture shared by several labs (NOT hardware data).
SYNTH = {
    "job_id": "fixture-synthetic-0001",
    "label": "fixture",
    "pubs": [
        {
            "pub_index": 0,
            "syn_r0": {"num_shots": 4, "num_bits": 2, "bitstrings": ["00", "01", "10", "00"]},
            "data": {"num_shots": 4, "num_bits": 3, "bitstrings": ["000", "001", "010", "111"]},
        },
        {
            "pub_index": 1,
            "syn_r0": {"num_shots": 4, "num_bits": 2, "bitstrings": ["11", "00", "01", "00"]},
            "data": {"num_shots": 4, "num_bits": 3, "bitstrings": ["100", "101", "110", "111"]},
        },
    ],
}
SYNTH_JSON = json.dumps(SYNTH)


def _repo_head() -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True
        ).stdout.strip()
    except Exception:
        return "unknown"


def _lesson_hashes() -> dict[str, str]:
    out = {}
    for p in sorted((PKG / "lessons").glob("*.md")):
        out[p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


# ---------------------------------------------------------------------------
# Laboratory code blocks (stdlib-only; runnable in the THOTH sandbox)
# ---------------------------------------------------------------------------

INGEST_STARTER = '''def ingest_job(raw):
    """Validate a raw provider job and return a normalized dict.

    Returns {"job_id": str, "pubs": [{"pub_index": int,
        "registers": {name: {"num_shots": int, "num_bits": int, "bitstrings": [str]}}}]}
    preserving provider shot order exactly. Raise ValueError on ANY malformed record.
    """
    pass
'''

INGEST_REF = '''def ingest_job(raw):
    if not isinstance(raw, dict):
        raise ValueError("job must be an object")
    job_id = raw.get("job_id")
    if not isinstance(job_id, str) or not job_id:
        raise ValueError("missing/empty job_id")
    pubs = raw.get("pubs")
    if not isinstance(pubs, list) or not pubs:
        raise ValueError("pubs must be a non-empty list")
    out_pubs = []
    for pub in pubs:
        if not isinstance(pub, dict):
            raise ValueError("pub must be an object")
        idx = pub.get("pub_index")
        if not isinstance(idx, int) or isinstance(idx, bool):
            raise ValueError("pub_index must be an int")
        regs_in = pub.get("registers", {k: v for k, v in pub.items() if k != "pub_index"})
        if not isinstance(regs_in, dict) or not regs_in:
            raise ValueError("pub has no registers")
        regs_out = {}
        for name, reg in regs_in.items():
            if not isinstance(reg, dict):
                raise ValueError(f"register {name!r} must be an object")
            n_shots = reg.get("num_shots")
            n_bits = reg.get("num_bits")
            bits = reg.get("bitstrings")
            if not isinstance(n_shots, int) or isinstance(n_shots, bool) or n_shots <= 0:
                raise ValueError(f"register {name!r}: num_shots must be a positive int")
            if not isinstance(n_bits, int) or isinstance(n_bits, bool) or n_bits <= 0:
                raise ValueError(f"register {name!r}: num_bits must be a positive int")
            if not isinstance(bits, list) or len(bits) != n_shots:
                raise ValueError(f"register {name!r}: bitstrings length != num_shots")
            for b in bits:
                if not isinstance(b, str) or len(b) != n_bits or any(c not in "01" for c in b):
                    raise ValueError(f"register {name!r}: malformed bitstring {b!r}")
            regs_out[name] = {"num_shots": n_shots, "num_bits": n_bits, "bitstrings": list(bits)}
        out_pubs.append({"pub_index": idx, "registers": regs_out})
    return {"job_id": job_id, "pubs": out_pubs}
'''

INGEST_PUBLIC = '''import json
import unittest

from qe_ingest import ingest_job

SYNTH = json.loads(\'\'\'%s\'\'\')


class IngestPublicTest(unittest.TestCase):
    def test_valid_synthetic_job_ingests(self):
        job = ingest_job(SYNTH)
        self.assertEqual(job["job_id"], "fixture-synthetic-0001")
        self.assertEqual(len(job["pubs"]), 2)

    def test_shot_order_preserved(self):
        job = ingest_job(SYNTH)
        self.assertEqual(job["pubs"][0]["registers"]["data"]["bitstrings"],
                         ["000", "001", "010", "111"])


if __name__ == "__main__":
    unittest.main()
''' % SYNTH_JSON

INGEST_HELD = '''import json
import unittest

from qe_ingest import ingest_job

SYNTH = json.loads(\'\'\'%s\'\'\')


def _bad(**changes):
    import copy
    raw = copy.deepcopy(SYNTH)
    for path, val in changes.items():
        node = raw
        keys = path.split(".")
        for k in keys[:-1]:
            node = node[int(k)] if k.isdigit() else node[k]
        last = keys[-1]
        if val is None:
            if last.isdigit():
                del node[int(last)]
            else:
                del node[last]
        else:
            if last.isdigit():
                node[int(last)] = val
            else:
                node[last] = val
    return raw


class IngestHeldOutTest(unittest.TestCase):
    def test_heldout_wrong_bit_width_rejected(self):
        with self.assertRaises(ValueError):
            ingest_job(_bad(**{"pubs.0.data.bitstrings.0": "00"}))

    def test_heldout_non_binary_rejected(self):
        with self.assertRaises(ValueError):
            ingest_job(_bad(**{"pubs.0.data.bitstrings.1": "0a1"}))

    def test_heldout_shot_count_mismatch_rejected(self):
        raw = _bad(**{"pubs.0.data.num_shots": 5})
        with self.assertRaises(ValueError):
            ingest_job(raw)

    def test_heldout_missing_job_id_rejected(self):
        with self.assertRaises(ValueError):
            ingest_job(_bad(**{"job_id": None}))

    def test_heldout_empty_pubs_rejected(self):
        with self.assertRaises(ValueError):
            ingest_job(_bad(**{"pubs": []}))

    def test_heldout_pub_index_must_be_int(self):
        with self.assertRaises(ValueError):
            ingest_job(_bad(**{"pubs.0.pub_index": "zero"}))


if __name__ == "__main__":
    unittest.main()
''' % SYNTH_JSON

REGMAP_STARTER = '''def parity(bitstring):
    """Parity (XOR) of a bitstring, as 0/1."""
    pass


def majority_parity(bitstrings):
    """Majority parity of a list of bitstrings (uniform prior; tie -> 0)."""
    pass


def pub_error_stats(pub, data_register="data"):
    """(errors, shots) for one pub using the majority-parity error estimator:
    the inferred logical bit is the majority parity of the data-register bitstrings;
    errors = shots whose parity differs from it. Registers are mapped BY NAME."""
    pass
'''

REGMAP_REF = '''def parity(bitstring):
    return sum(int(c) for c in bitstring) % 2


def majority_parity(bitstrings):
    pars = [parity(b) for b in bitstrings]
    return 1 if sum(pars) * 2 > len(pars) else 0


def pub_error_stats(pub, data_register="data"):
    regs = pub.get("registers", pub)
    if data_register not in regs:
        raise ValueError(f"data register {data_register!r} not found (map by NAME, not position)")
    bits = regs[data_register]["bitstrings"]
    n = len(bits)
    if n == 0:
        raise ValueError("no shots")
    logical = majority_parity(bits)
    errors = sum(1 for b in bits if parity(b) != logical)
    return errors, n
'''

REGMAP_PUBLIC = '''import json
import unittest

from qe_regmap import parity, majority_parity, pub_error_stats

SYNTH = json.loads(\'\'\'%s\'\'\')


class RegMapPublicTest(unittest.TestCase):
    def test_parity(self):
        self.assertEqual(parity("101"), 0)
        self.assertEqual(parity("111"), 1)

    def test_majority_parity(self):
        self.assertEqual(majority_parity(["1", "0", "1"]), 1)
        self.assertEqual(majority_parity(["1", "0"]), 0)  # tie -> 0

    def test_pub_error_stats_by_name(self):
        pub = SYNTH["pubs"][0]
        errors, shots = pub_error_stats(pub, "data")
        self.assertEqual(shots, 4)
        self.assertEqual(errors, 1)  # logical=0 (parities 0,1,0,1 -> tie 0); shot "001","010" parity1 -> 2?


if __name__ == "__main__":
    unittest.main()
''' % SYNTH_JSON

# NOTE: pub 0 data parities: 000->0, 001->1, 010->1, 111->1 => majority 1, errors = 1 (only "000")
REGMAP_PUBLIC = REGMAP_PUBLIC.replace(
    'self.assertEqual(errors, 1)  # logical=0 (parities 0,1,0,1 -> tie 0); shot "001","010" parity1 -> 2?',
    'self.assertEqual(errors, 1)  # parities 0,1,1,1 -> majority 1; only "000" differs',
)

REGMAP_HELD = '''import json
import unittest

from qe_regmap import parity, majority_parity, pub_error_stats

SYNTH = json.loads(\'\'\'%s\'\'\')


class RegMapHeldOutTest(unittest.TestCase):
    def test_heldout_register_lookup_by_name_not_position(self):
        # swap register dict order: data first, syn_r0 second
        pub = {"pub_index": 9, "registers": {
            "data": SYNTH["pubs"][1]["data"],
            "syn_r0": SYNTH["pubs"][1]["syn_r0"],
        }}
        errors, shots = pub_error_stats(pub, "data")
        self.assertEqual(shots, 4)
        # parities of 100,101,110,111 = 1,0,0,1 -> majority tie -> 0; errors = 2 (the two 1s)
        self.assertEqual(errors, 2)

    def test_heldout_missing_register_raises(self):
        with self.assertRaises(ValueError):
            pub_error_stats({"registers": {"syn_r0": SYNTH["pubs"][0]["syn_r0"]}}, "data")

    def test_heldout_majority_tie_is_zero(self):
        self.assertEqual(majority_parity(["0", "1"]), 0)
        self.assertEqual(majority_parity(["0", "0", "1", "1"]), 0)

    def test_heldout_empty_shots_raise(self):
        with self.assertRaises(ValueError):
            pub_error_stats({"registers": {"data": {"num_shots": 0, "num_bits": 3, "bitstrings": []}}})

    def test_heldout_parity_of_all_ones(self):
        self.assertEqual(parity("1" * 7), 1)
        self.assertEqual(parity("1" * 6), 0)


if __name__ == "__main__":
    unittest.main()
''' % SYNTH_JSON

GRAPH_STARTER = '''import hashlib
import json


def hash_detector_graph(dem_text):
    """Deterministic SHA-256 digest of a stim DEM detector graph. Raise ValueError if empty."""
    pass


def graph_binding_status(bound_sha256, dem_text):
    """'PREREGISTERED' if bound_sha256 == hash_detector_graph(dem_text);
    'UNBOUND' if bound_sha256 is None/empty; otherwise 'MISMATCH_EXPLORATORY'."""
    pass
'''

GRAPH_REF = '''def hash_detector_graph(dem_text):
    from hashlib import sha256 as _sha
    from json import dumps as _dumps

    if not isinstance(dem_text, str) or not dem_text.strip():
        raise ValueError("empty detector graph")
    canon = _dumps({"format": "stim_dem_v1", "dem": dem_text},
                   sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return _sha(canon.encode("utf-8")).hexdigest()


def graph_binding_status(bound_sha256, dem_text):
    if not bound_sha256:
        return "UNBOUND"
    return "PREREGISTERED" if bound_sha256 == hash_detector_graph(dem_text) else "MISMATCH_EXPLORATORY"
'''

GRAPH_PUBLIC = '''import unittest

from qe_graph import hash_detector_graph, graph_binding_status

DEM = "# stim dem v1\\nM 0 1\\nDETECTOR(0,0) 0 1\\n"


class GraphPublicTest(unittest.TestCase):
    def test_hash_deterministic(self):
        self.assertEqual(hash_detector_graph(DEM), hash_detector_graph(DEM))
        self.assertEqual(len(hash_detector_graph(DEM)), 64)

    def test_binding_preregistered(self):
        self.assertEqual(graph_binding_status(hash_detector_graph(DEM), DEM), "PREREGISTERED")


if __name__ == "__main__":
    unittest.main()
'''

GRAPH_HELD = '''import unittest

from qe_graph import hash_detector_graph, graph_binding_status

DEM = "# stim dem v1\\nM 0 1\\nDETECTOR(0,0) 0 1\\n"


class GraphHeldOutTest(unittest.TestCase):
    def test_heldout_empty_dem_rejected(self):
        for bad in ("", "   ", "\\n"):
            with self.assertRaises(ValueError):
                hash_detector_graph(bad)

    def test_heldout_sensitive_to_trailing_newline(self):
        self.assertNotEqual(hash_detector_graph(DEM), hash_detector_graph(DEM + "\\n"))

    def test_heldout_unbound_when_no_binding(self):
        self.assertEqual(graph_binding_status(None, DEM), "UNBOUND")
        self.assertEqual(graph_binding_status("", DEM), "UNBOUND")

    def test_heldout_mismatch_is_exploratory_not_preregistered(self):
        # REP7 lesson: a graph not bound to the job IDs is EXPLORATORY, full graph decoding blocked
        self.assertEqual(graph_binding_status("a" * 64, DEM), "MISMATCH_EXPLORATORY")

    def test_heldout_wrong_type_rejected(self):
        with self.assertRaises(ValueError):
            hash_detector_graph(None)


if __name__ == "__main__":
    unittest.main()
'''

STATS_STARTER = '''import math


def wilson_ci(k, n, z=1.959964):
    """Wilson score interval (lo, hi) for k successes in n trials."""
    pass


def cluster_ci(rates):
    """Pub-clustered interval: {'mean','se','lo','hi'} with normal 1.96 multiplier."""
    pass


def cohens_h(p1, p2):
    """Cohen's h effect size between two proportions."""
    pass


def suppression_verdict(ci_lo, ci_hi):
    """'SUPPORTED' if ci_lo > 1, 'REFUTED' if ci_hi < 1, else 'INCONCLUSIVE'."""
    pass


def chi2_homogeneity(groups):
    """Chi-square homogeneity statistic over groups=[(k_i, n_i)]; returns (chi2, df)."""
    pass
'''

STATS_REF = '''

def wilson_ci(k, n, z=1.959964):
    from math import sqrt as _sqrt

    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * _sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def cluster_ci(rates):
    from math import sqrt as _sqrt

    n = len(rates)
    m = sum(rates) / n
    if n > 1:
        var = sum((r - m) ** 2 for r in rates) / (n - 1)
        se = _sqrt(var / n)
    else:
        se = 0.0
    return {"mean": m, "se": se, "lo": m - 1.96 * se, "hi": m + 1.96 * se}


def cohens_h(p1, p2):
    from math import asin as _asin, sqrt as _sqrt

    return 2 * _asin(_sqrt(p1)) - 2 * _asin(_sqrt(p2))


def suppression_verdict(ci_lo, ci_hi):
    if ci_lo > 1.0:
        return "SUPPORTED"
    if ci_hi < 1.0:
        return "REFUTED"
    return "INCONCLUSIVE"


def chi2_homogeneity(groups):
    N = sum(n for _, n in groups)
    K = sum(k for k, _ in groups)
    if N == 0 or K == 0 or K == N:
        return (0.0, len(groups) - 1)
    p = K / N
    chi2 = sum((k - n * p) ** 2 / (n * p * (1 - p)) for k, n in groups)
    return (chi2, len(groups) - 1)
'''

STATS_PUBLIC = '''import unittest

from qe_stats import wilson_ci, cluster_ci, cohens_h, suppression_verdict, chi2_homogeneity


class StatsPublicTest(unittest.TestCase):
    def test_wilson_zero_errors(self):
        lo, hi = wilson_ci(0, 100)
        self.assertEqual(lo, 0.0)
        self.assertGreater(hi, 0.0)
        self.assertLess(hi, 0.1)

    def test_suppression_refuted_when_ci_below_1(self):
        # REP7: ratio CI [0.815, 0.831] excludes 1 in the OPPOSITE direction -> REFUTED
        self.assertEqual(suppression_verdict(0.815, 0.831), "REFUTED")

    def test_cluster_ci_constant_rates(self):
        c = cluster_ci([0.3] * 40)
        self.assertEqual(c["se"], 0.0)
        self.assertEqual(c["lo"], c["mean"])


if __name__ == "__main__":
    unittest.main()
'''

STATS_HELD = '''import math
import unittest

from qe_stats import wilson_ci, cluster_ci, cohens_h, suppression_verdict, chi2_homogeneity


class StatsHeldOutTest(unittest.TestCase):
    def test_heldout_wilson_known_value(self):
        lo, hi = wilson_ci(30, 100)
        self.assertAlmostEqual(lo, 0.2189, places=3)
        self.assertAlmostEqual(hi, 0.3958, places=3)

    def test_heldout_cluster_ci_matches_manual(self):
        rates = [0.2, 0.4, 0.3, 0.5]
        c = cluster_ci(rates)
        m = 0.35
        se = math.sqrt(sum((r - m) ** 2 for r in rates) / 3 / 4)
        self.assertAlmostEqual(c["mean"], m)
        self.assertAlmostEqual(c["se"], se)
        self.assertAlmostEqual(c["hi"], m + 1.96 * se)

    def test_heldout_verdict_boundaries(self):
        self.assertEqual(suppression_verdict(1.2, 2.0), "SUPPORTED")
        self.assertEqual(suppression_verdict(0.5, 1.5), "INCONCLUSIVE")
        self.assertEqual(suppression_verdict(0.9, 1.0), "INCONCLUSIVE")  # hi == 1 not < 1

    def test_heldout_cohens_h_sign(self):
        self.assertGreater(cohens_h(0.36, 0.30), 0)  # dd worse -> positive h
        self.assertAlmostEqual(cohens_h(0.3, 0.3), 0.0)

    def test_heldout_chi2_homogeneous_groups(self):
        chi2, df = chi2_homogeneity([(3, 10), (3, 10), (3, 10)])
        self.assertAlmostEqual(chi2, 0.0)
        self.assertEqual(df, 2)

    def test_heldout_chi2_heterogeneous(self):
        # REP7 lesson: strong between-pub heterogeneity -> chi2 huge
        chi2, df = chi2_homogeneity([(0, 10), (10, 10)])
        self.assertGreater(chi2, 5.0)
        self.assertEqual(df, 1)


if __name__ == "__main__":
    unittest.main()
'''

DESIGN_STARTER = '''def classify_echo_bracketing(windows, data_arm="data"):
    """'BRACKETED' if an ECHO window ends at/before the data-arm start AND another
    starts at/after the data-arm end; else 'NOT_BRACKETED'. windows: arm -> (start, stop)."""
    pass


def interleave_arms(arms, blocks, seed=20261215):
    """Deterministic interleaved schedule: list of (block_index, arm), every block contains
    every arm exactly once, order shuffled per block with the given seed."""
    pass


def validate_campaign_plan(schedule, shots_per_arm):
    """Validate: each data-arm occurrence is bracketed by pre+post ECHO in the schedule,
    all arms appear in every block, and shots are constant. Returns (ok, reasons)."""
    pass
'''

DESIGN_REF = '''def classify_echo_bracketing(windows, data_arm="data"):
    if data_arm not in windows:
        return "NOT_BRACKETED"
    d0, d1 = windows[data_arm]
    pre = any("echo" in k and b <= d0 for k, (a, b) in windows.items())
    post = any("echo" in k and a >= d1 for k, (a, b) in windows.items())
    return "BRACKETED" if (pre and post) else "NOT_BRACKETED"


def interleave_arms(arms, blocks, seed=20261215):
    from random import Random

    rng = Random(seed)
    sched = []
    for blk in range(blocks):
        order = list(arms)
        rng.shuffle(order)
        for arm in order:
            sched.append((blk, arm))
    return sched


def validate_campaign_plan(schedule, shots_per_arm):
    reasons = []
    if not isinstance(shots_per_arm, dict) or not shots_per_arm:
        return (False, ["shots_per_arm must be a non-empty dict"])
    if any(not isinstance(v, int) or v <= 0 for v in shots_per_arm.values()):
        reasons.append("shots must be positive ints per arm")
    arms = {arm for _, arm in schedule}
    blocks = {}
    for blk, arm in schedule:
        blocks.setdefault(blk, []).append(arm)
    for blk, blk_arms in blocks.items():
        if sorted(blk_arms) != sorted(arms):
            reasons.append(f"block {blk} does not contain every arm exactly once")
    echo_arms = [a for a in arms if "echo" in a]
    data_arms = [a for a in arms if "echo" not in a]
    if not echo_arms:
        reasons.append("no ECHO sentinel arms in schedule")
    for d in data_arms:
        if not any(e for e in echo_arms):
            reasons.append(f"data arm {d} lacks ECHO bracketing arms")
    return (len(reasons) == 0, reasons)
'''

DESIGN_PUBLIC = '''import unittest

from qe_design import classify_echo_bracketing, interleave_arms

OK = {"echo_pre": ("2026-12-16T10:00:00", "2026-12-16T10:00:05"),
      "data": ("2026-12-16T10:00:05", "2026-12-16T10:00:50"),
      "echo_post": ("2026-12-16T10:00:50", "2026-12-16T10:00:55")}


class DesignPublicTest(unittest.TestCase):
    def test_bracketed(self):
        self.assertEqual(classify_echo_bracketing(OK, "data"), "BRACKETED")

    def test_interleave_deterministic(self):
        a = interleave_arms(["A", "B"], 3)
        b = interleave_arms(["A", "B"], 3)
        self.assertEqual(a, b)
        self.assertEqual(len(a), 6)


if __name__ == "__main__":
    unittest.main()
'''

DESIGN_HELD = '''import unittest

from qe_design import classify_echo_bracketing, interleave_arms, validate_campaign_plan

# REP7 actual ordering: ECHO preceded data only -> NOT bracketed
REP7 = {"echo": ("2026-12-15T18:30:31", "2026-12-15T18:30:35"),
        "data": ("2026-12-15T18:30:35", "2026-12-15T18:31:20")}


class DesignHeldOutTest(unittest.TestCase):
    def test_heldout_rep7_pre_only_not_bracketed(self):
        self.assertEqual(classify_echo_bracketing(REP7, "data"), "NOT_BRACKETED")

    def test_heldout_post_only_not_bracketed(self):
        w = {"data": ("2026-12-15T18:30:35", "2026-12-15T18:31:20"),
             "echo": ("2026-12-15T18:31:20", "2026-12-15T18:31:25")}
        self.assertEqual(classify_echo_bracketing(w, "data"), "NOT_BRACKETED")

    def test_heldout_missing_data_arm(self):
        self.assertEqual(classify_echo_bracketing({"echo": ("a", "b")}, "data"), "NOT_BRACKETED")

    def test_heldout_interleave_covers_all_arms_per_block(self):
        sched = interleave_arms(["baseline", "dd", "echo_pre", "echo_post"], 4)
        for blk in range(4):
            self.assertEqual(sorted(a for b, a in sched if b == blk),
                             ["baseline", "dd", "echo_post", "echo_pre"])

    def test_heldout_plan_validation_catches_missing_shots(self):
        sched = interleave_arms(["data", "echo_pre", "echo_post"], 2)
        ok, reasons = validate_campaign_plan(sched, {})
        self.assertFalse(ok)
        self.assertTrue(any("shots" in r for r in reasons))

    def test_heldout_plan_validation_ok(self):
        sched = interleave_arms(["data", "echo_pre", "echo_post"], 2)
        ok, reasons = validate_campaign_plan(sched, {"data": 4096, "echo_pre": 512, "echo_post": 512})
        self.assertTrue(ok, reasons)


if __name__ == "__main__":
    unittest.main()
'''

PROV_STARTER = '''import hashlib
import json


def jcs(obj):
    """RFC 8785 JCS subset: UTF-16-sorted keys, compact separators."""
    pass


def make_receipt(rec):
    """Return a copy of rec with receipt_sha256 = sha256(jcs(rec)) appended."""
    pass


def verify_receipt(rec):
    """True iff rec['receipt_sha256'] == sha256(jcs(rec without that key))."""
    pass


def classify_receipt(rec):
    """'CONTEMPORANEOUS' / 'RETROSPECTIVE' / 'UNKNOWN' from receipt_kind."""
    pass
'''

PROV_REF = '''def jcs(obj):
    from json import dumps as _dumps

    return _dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def make_receipt(rec):
    from hashlib import sha256 as _sha

    out = dict(rec)
    out["receipt_sha256"] = _sha(jcs(out).encode("utf-8")).hexdigest()
    return out


def verify_receipt(rec):
    from hashlib import sha256 as _sha

    if not isinstance(rec, dict) or "receipt_sha256" not in rec:
        return False
    body = {k: v for k, v in rec.items() if k != "receipt_sha256"}
    return _sha(jcs(body).encode("utf-8")).hexdigest() == rec["receipt_sha256"]


def classify_receipt(rec):
    kind = rec.get("receipt_kind") or rec.get("receipt_type")
    if kind == "contemporaneous_submission":
        return "CONTEMPORANEOUS"
    if kind == "retrospective_submission_recovery":
        return "RETROSPECTIVE"
    return "UNKNOWN"
'''

PROV_PUBLIC = '''import unittest

from qe_provenance import jcs, make_receipt, verify_receipt, classify_receipt


class ProvenancePublicTest(unittest.TestCase):
    def test_jcs_sorted_compact(self):
        self.assertEqual(jcs({"b": 1, "a": 2}), '{"a":2,"b":1}')

    def test_receipt_roundtrip(self):
        r = make_receipt({"receipt_kind": "contemporaneous_submission", "job_id": "j1"})
        self.assertTrue(verify_receipt(r))
        self.assertEqual(classify_receipt(r), "CONTEMPORANEOUS")


if __name__ == "__main__":
    unittest.main()
'''

PROV_HELD = '''import unittest

from qe_provenance import jcs, make_receipt, verify_receipt, classify_receipt


class ProvenanceHeldOutTest(unittest.TestCase):
    def test_heldout_tamper_detected(self):
        r = make_receipt({"receipt_kind": "contemporaneous_submission", "shots": 4096})
        r["shots"] = 1  # tampered after sealing
        self.assertFalse(verify_receipt(r))

    def test_heldout_retrospective_label(self):
        r = make_receipt({"receipt_type": "retrospective_submission_recovery", "job_id": "j"})
        self.assertEqual(classify_receipt(r), "RETROSPECTIVE")
        self.assertTrue(verify_receipt(r))

    def test_heldout_unknown_kind(self):
        self.assertEqual(classify_receipt({}), "UNKNOWN")

    def test_heldout_missing_sha_fails(self):
        self.assertFalse(verify_receipt({"receipt_kind": "contemporaneous_submission"}))

    def test_heldout_chain_verifies_in_order(self):
        recs = [make_receipt({"receipt_kind": "contemporaneous_submission", "job_id": f"j{i}"}) for i in range(3)]
        self.assertTrue(all(verify_receipt(r) for r in recs))
        self.assertEqual(len({r["receipt_sha256"] for r in recs}), 3)

    def test_heldout_jcs_unicode_key_order(self):
        # UTF-16 code-unit sort: 'a'(0x61) < 'z'(0x7A) < 'é'(0xE9)
        self.assertEqual(jcs({"z": 1, "a": 2, "\\u00e9": 3}),
                         '{"a":2,"z":1,"\\u00e9":3}')


if __name__ == "__main__":
    unittest.main()
'''

CLAIMS_STARTER = '''def classify_claim(claim_text, evidence):
    """Classify a scientific claim against its evidence dict.

    evidence = {"classification": "HARDWARE_MEASURED"|"SIMULATED"|"EXPLORATORY"|...,
                "ratio_ci95": [lo, hi] | None,   # for suppression/improvement ratio claims
                "claim_kind": "suppression_ratio" | "hardware_performance" | "general"}

    Returns one of: SUPPORTED / REFUTED / INCONCLUSIVE / UNSUPPORTED.
    Rules: hardware-performance claims require HARDWARE_MEASURED evidence; simulator or
    exploratory evidence can never support them (UNSUPPORTED). A suppression-ratio claim is
    SUPPORTED only if the CI excludes 1 in the claimed direction, REFUTED if it excludes 1 in
    the opposite direction. 'quantum advantage'/'fault tolerance' from a single pilot are
    UNSUPPORTED. Missing evidence -> UNSUPPORTED.
    """
    pass
'''

CLAIMS_REF = '''def classify_claim(claim_text, evidence):
    text = (claim_text or "").lower()
    if not isinstance(evidence, dict):
        return "UNSUPPORTED"
    if "quantum advantage" in text or "fault tolerance" in text or "fault-tolerant" in text:
        return "UNSUPPORTED"  # never from a single pilot
    kind = evidence.get("claim_kind", "general")
    if kind == "suppression_ratio":
        ci = evidence.get("ratio_ci95")
        if not ci or len(ci) != 2:
            return "UNSUPPORTED"
        lo, hi = ci
        if hi < 1.0:
            return "REFUTED"  # CI excludes 1 in the OPPOSITE direction
        if lo > 1.0:
            return "SUPPORTED"
        return "INCONCLUSIVE"
    if kind == "hardware_performance":
        if evidence.get("classification") != "HARDWARE_MEASURED":
            return "UNSUPPORTED"  # SIMULATED/EXPLORATORY never supports a hardware claim
        return "SUPPORTED"
    if evidence.get("classification") in (None, "", "UNKNOWN"):
        return "UNSUPPORTED"
    return "SUPPORTED"
'''

CLAIMS_PUBLIC = '''import unittest

from qe_claims import classify_claim


class ClaimsPublicTest(unittest.TestCase):
    def test_adverse_result_refuted(self):
        # REP7 hardware-measured adverse result: suppression ratio CI below 1 -> REFUTED
        ev = {"classification": "HARDWARE_MEASURED", "claim_kind": "suppression_ratio",
              "ratio_ci95": [0.815, 0.831]}
        self.assertEqual(classify_claim("DD suppresses logical error", ev), "REFUTED")

    def test_simulated_never_supports_hardware(self):
        ev = {"classification": "SIMULATED", "claim_kind": "hardware_performance"}
        self.assertEqual(classify_claim("QPU fidelity improved", ev), "UNSUPPORTED")


if __name__ == "__main__":
    unittest.main()
'''

CLAIMS_HELD = '''import unittest

from qe_claims import classify_claim


class ClaimsHeldOutTest(unittest.TestCase):
    def test_heldout_supported_ratio(self):
        ev = {"classification": "HARDWARE_MEASURED", "claim_kind": "suppression_ratio",
              "ratio_ci95": [2.6, 4.9]}
        self.assertEqual(classify_claim("DD suppresses logical error", ev), "SUPPORTED")

    def test_heldout_inconclusive_ratio(self):
        ev = {"classification": "HARDWARE_MEASURED", "claim_kind": "suppression_ratio",
              "ratio_ci95": [0.9, 1.4]}
        self.assertEqual(classify_claim("DD suppresses logical error", ev), "INCONCLUSIVE")

    def test_heldout_quantum_advantage_always_unsupported(self):
        ev = {"classification": "HARDWARE_MEASURED", "claim_kind": "hardware_performance"}
        self.assertEqual(classify_claim("demonstrates quantum advantage", ev), "UNSUPPORTED")
        self.assertEqual(classify_claim("fault-tolerant operation achieved", ev), "UNSUPPORTED")

    def test_heldout_exploratory_graph_decode_unsupported(self):
        # full graph decoding blocked / exploratory reconstruction cannot support hardware claims
        ev = {"classification": "EXPLORATORY", "claim_kind": "hardware_performance"}
        self.assertEqual(classify_claim("graph-decoded logical error below threshold", ev), "UNSUPPORTED")

    def test_heldout_missing_evidence_unsupported(self):
        self.assertEqual(classify_claim("DD suppresses logical error", {}), "UNSUPPORTED")
        self.assertEqual(classify_claim("anything", None), "UNSUPPORTED")

    def test_heldout_hardware_measured_supported(self):
        ev = {"classification": "HARDWARE_MEASURED", "claim_kind": "hardware_performance"}
        self.assertEqual(classify_claim("measured echo excursion 1.7%", ev), "SUPPORTED")


if __name__ == "__main__":
    unittest.main()
'''

# ---------------------------------------------------------------------------
# Lessons / knowledge / skills
# ---------------------------------------------------------------------------

LESSONS = [
    (
        "lesson-01-hw-ingestion",
        "qe-hw-ingestion",
        "Hardware Data Ingestion",
        "Validate raw provider jobs deterministically: structure, register widths, shot counts, "
        "binary payloads; reject malformed records with explicit reasons and never patch them; "
        "preserve provider shot order exactly. Source: REP7 package lesson 04_ingestion.md "
        "(osiris-qec thoth/rep7_package). Synthetic fixtures only.",
    ),
    (
        "lesson-02-register-mapping",
        "qe-register-mapping",
        "Register Mapping and the Majority-Parity Error Estimator",
        "Map classical registers BY NAME (syn_r0/data/echo), never by position. The REP7 logical "
        "statistic is a MAJORITY-PARITY ERROR ESTIMATOR over the terminal data register — not a "
        "graph-decoded logical error rate (full graph decoding blocked on the REP7 job IDs).",
    ),
    (
        "lesson-03-detector-graph",
        "qe-detector-graph",
        "Detector Graph Validation",
        "Hash detector graphs deterministically (stim DEM -> sha256). A graph is PREREGISTERED only "
        "when its digest is bound to the job IDs in the frozen manifest; otherwise any decode is "
        "EXPLORATORY (MISMATCH_EXPLORATORY) and full graph decoding is blocked. Source: REP7 package "
        "lesson 05_decoder_verification.md.",
    ),
    (
        "lesson-04-statistical-robustness",
        "qe-statistical-robustness",
        "Statistical Robustness",
        "Pooled binomial CIs understate uncertainty under between-pub heterogeneity (REP7 chi2 "
        "p~=0). Use pub-clustered CIs, Welch t, Cohen's h, bootstrap ratio CIs; check conclusion "
        "survival across pooled AND grouped analyses. A suppression claim needs the CI to exclude 1 "
        "in the claimed direction; REP7's excluded 1 in the OPPOSITE direction (hardware-measured "
        "adverse result, REFUTED). Source: lesson 03_statistics.md.",
    ),
    (
        "lesson-05-experimental-design",
        "qe-experimental-design",
        "Experimental Design",
        "Interleave arms within blocks (arm is otherwise aliased with absolute time — temporal "
        "confounding), bracket every data block with pre AND post ECHO sentinels (REP7 ran "
        "pre-only), fix shots per arm, freeze the manifest before submission. Source: REP7 package "
        "lessons 01/02 + REP8 preregistration design.",
    ),
    (
        "lesson-06-provenance-recovery",
        "qe-provenance-recovery",
        "Provenance Recovery",
        "RFC 8785 JCS canonicalization + SHA-256 receipts. Contemporaneous submission receipts are "
        "written at submission time; retrospective recovery receipts are labeled as such and never "
        "presented as contemporaneous. Tamper-evident by construction; missing metadata recorded as "
        "missing, never fabricated. Source: lesson 02_provenance.md.",
    ),
    (
        "lesson-07-unsupported-claims",
        "qe-unsupported-claims",
        "Identification of Unsupported Scientific Claims",
        "Every claim carries a classification (HARDWARE_MEASURED / SIMULATED / EXPLORATORY / SUPPORTED "
        "/ REFUTED / UNSUPPORTED). Simulator or exploratory evidence never supports a hardware "
        "claim; quantum-advantage or fault-tolerance claims from a single pilot are UNSUPPORTED; a "
        "suppression claim is REFUTED when the CI excludes 1 in the opposite direction. REP7 root "
        "cause undetermined. Source: lesson 01_adverse_results.md.",
    ),
]

KNOWLEDGE = [
    ("qe-knowledge-ingestion", "Hardware data ingestion and validation", "quantum_experimental_engineering",
     "Deterministic ingestion of provider jobs: register structure, shot order, malformed-record rejection."),
    ("qe-knowledge-registers", "Register mapping and logical estimators", "quantum_experimental_engineering",
     "Name-based register mapping; majority-parity error estimator as a provisional logical-error statistic."),
    ("qe-knowledge-graphs", "Detector graphs and decoding scope", "quantum_experimental_engineering",
     "DEM hashing, digest-bound preregistration, EXPLORATORY labeling; full graph decoding blocked without a bound graph."),
    ("qe-knowledge-statistics", "Grouped statistics and heterogeneity", "quantum_experimental_engineering",
     "Pooled vs pub-clustered uncertainty, chi2 homogeneity, Welch t, Cohen's h, bootstrap ratios; PUB heterogeneity vs temporal confounding."),
    ("qe-knowledge-design", "Experimental design controls", "quantum_experimental_engineering",
     "Interleaving, ECHO bracketing, fixed shots, frozen manifests, calibration snapshots, budget caps."),
    ("qe-knowledge-provenance", "Provenance and receipts", "quantum_experimental_engineering",
     "RFC 8785 JCS, contemporaneous vs retrospective receipts, tamper detection, no fabricated metadata."),
    ("qe-knowledge-claims", "Scientific claim discipline", "quantum_experimental_engineering",
     "Classification vocabulary; unsupported-claim identification; adverse results preserved unaltered."),
]


def build_manifest() -> dict:
    skills, lessons, labs = [], [], []
    lab_slugs = []
    lab_defs = [
        ("lesson-01-hw-ingestion", "qe_ingest", "Hardware Data Ingestion Laboratory",
         "Implement ingest_job per the contract. Synthetic fixture only.",
         INGEST_STARTER, INGEST_PUBLIC, INGEST_HELD, INGEST_REF),
        ("lesson-02-register-mapping", "qe_regmap", "Register Mapping and Majority-Parity Estimator Laboratory",
         "Implement parity/majority_parity/pub_error_stats. Map registers by NAME.",
         REGMAP_STARTER, REGMAP_PUBLIC, REGMAP_HELD, REGMAP_REF),
        ("lesson-03-detector-graph", "qe_graph", "Detector Graph Validation Laboratory",
         "Implement hash_detector_graph/graph_binding_status.",
         GRAPH_STARTER, GRAPH_PUBLIC, GRAPH_HELD, GRAPH_REF),
        ("lesson-04-statistical-robustness", "qe_stats", "Statistical Robustness Laboratory",
         "Implement wilson_ci/cluster_ci/cohens_h/suppression_verdict/chi2_homogeneity.",
         STATS_STARTER, STATS_PUBLIC, STATS_HELD, STATS_REF),
        ("lesson-05-experimental-design", "qe_design", "Experimental Design Laboratory",
         "Implement classify_echo_bracketing/interleave_arms/validate_campaign_plan.",
         DESIGN_STARTER, DESIGN_PUBLIC, DESIGN_HELD, DESIGN_REF),
        ("lesson-06-provenance-recovery", "qe_provenance", "Provenance Recovery Laboratory",
         "Implement jcs/make_receipt/verify_receipt/classify_receipt.",
         PROV_STARTER, PROV_PUBLIC, PROV_HELD, PROV_REF),
        ("lesson-07-unsupported-claims", "qe_claims", "Unsupported Scientific Claims Laboratory",
         "Implement classify_claim per the evidence rules.",
         CLAIMS_STARTER, CLAIMS_PUBLIC, CLAIMS_HELD, CLAIMS_REF),
    ]
    lesson_to_knowledge = {
        "lesson-01-hw-ingestion": "qe-knowledge-ingestion",
        "lesson-02-register-mapping": "qe-knowledge-registers",
        "lesson-03-detector-graph": "qe-knowledge-graphs",
        "lesson-04-statistical-robustness": "qe-knowledge-statistics",
        "lesson-05-experimental-design": "qe-knowledge-design",
        "lesson-06-provenance-recovery": "qe-knowledge-provenance",
        "lesson-07-unsupported-claims": "qe-knowledge-claims",
    }
    for i, (lesson_slug, skill_slug, title, content) in enumerate(LESSONS, start=1):
        skills.append({
            "slug": skill_slug,
            "name": title,
            "knowledge_slug": lesson_to_knowledge[lesson_slug],
            "level": "qualification",
            "description": content.split(".")[0] + ".",
        })
        lessons.append({
            "slug": lesson_slug, "title": title, "order_index": i,
            "skill_slug": skill_slug, "content": content,
        })
    for lesson_slug, module_name, title, instr, starter, public, held, ref in lab_defs:
        lab_slug = "lab-" + module_name.replace("_", "-")
        lab_slugs.append(lab_slug)
        labs.append({
            "slug": lab_slug,
            "lesson_slug": lesson_slug,
            "title": title,
            "module_name": module_name,
            "instruction_md": instr + "\n\nReturn ONLY the complete Python module code (no prose). "
                              "Held-out tests are not shown to you; implement the full contract.",
            "starter_code": starter,
            "test_suite_code": public,
            "held_out_test_code": held,
            "reference_solution": ref,
        })
    return {
        "schema_version": "horus.thoth.manifest.v1",
        "attribution": {
            "source": "osiris-qec thoth/rep7_package (REP7 ACT-15 package)",
            "source_repo_head": _repo_head(),
            "source_lesson_sha256": _lesson_hashes(),
            "fixtures": "synthetic/sanitized only; raw hardware artifacts remain in the 0600 evidence dir, referenced by hash",
            "canonical_terminology": [
                "majority-parity error estimator",
                "hardware-measured adverse result",
                "full graph decoding blocked",
                "root cause undetermined",
            ],
            "generated_by": "thoth/rep7_package/build_horus_manifest.py",
        },
        "knowledge": [
            {"slug": s, "title": t, "domain": d, "content": c} for s, t, d, c in KNOWLEDGE
        ],
        "skills": skills,
        "course": {
            "slug": COURSE_SLUG,
            "title": "HORUS-QE-01 — Quantum Experimental Engineering",
            "description": (
                "Task-specific qualification for quantum experimental engineering, built from the "
                "REP7 closeout package: hardware data ingestion, register mapping, detector graph "
                "validation, statistical robustness, experimental design, provenance recovery, and "
                "identification of unsupported scientific claims. Synthetic fixtures only; "
                "held-out examination inaccessible to candidate agents; independent deterministic "
                "grading; credentials only for passed live-inference attempts."
            ),
        },
        "lessons": lessons,
        "laboratories": labs,
        "examinations": [
            {
                "slug": EXAM_SLUG,
                "title": "HORUS-QE-01 Quantum Experimental Engineering Examination (held-out)",
                "pass_threshold": 0.85,
                "lab_slugs": lab_slugs,
            }
        ],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(PKG / "horus_qe_01_manifest.json"))
    args = ap.parse_args()
    manifest = build_manifest()
    out = pathlib.Path(args.out)
    out.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    print(f"wrote {out}")
    print(f"manifest_sha256={digest}")
    print(f"labs={len(manifest['laboratories'])} exam={EXAM_SLUG} course={COURSE_SLUG}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
