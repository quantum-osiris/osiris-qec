#!/usr/bin/env python3
"""Deterministic synthetic REP7-like fixtures for held-out tasks (no hardware data)."""
import json, pathlib, random
OUT = pathlib.Path(__file__).parent
rng = random.Random(20261215)
def pub(i, shots=64, syn_bits=6, data_bits=7, logical=0):
    syn = ["".join("1" if rng.random() < 0.2 else "0" for _ in range(syn_bits)) for _ in range(shots)]
    data = ["".join("1" if (rng.random() < 0.1 or (j == 0 and logical)) else "0" for j in range(data_bits)) for _ in range(shots)]
    return {"pub_index": i, "metadata": {"logical": logical},
            "syn_r0": {"num_shots": shots, "num_bits": syn_bits, "counts": {}, "bitstrings": syn},
            "data": {"num_shots": shots, "num_bits": data_bits, "counts": {}, "bitstrings": data}}
job = {"job_id": "fixture-synthetic-0001", "label": "fixture", "pubs": [pub(i, logical=i % 2) for i in range(4)]}
(OUT / "synthetic_job.json").write_text(json.dumps(job))
print("wrote", OUT / "synthetic_job.json")
