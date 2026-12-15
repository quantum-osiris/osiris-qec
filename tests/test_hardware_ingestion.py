# SPDX-License-Identifier: Apache-2.0
"""ACT-05 tests for hardware result ingestion: synthetic records + recovered REP7 fixture."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osiris_qec.hardware_ingestion import (
    IngestedJob,
    MalformedRecordError,
    ingest_job,
    no_reset_detector,
    reconstruct_detectors,
    terminal_data_parity,
    terminal_parities,
    xor_bits,
)

EXPECTED = {"syn_r0": 6, "data": 7}


def _pub(i, syn_bits, data_bits, shots):
    return {
        "pub_index": i,
        "metadata": {},
        "syn_r0": {"num_shots": shots, "num_bits": syn_bits, "counts": {},
                   "bitstrings": ["0" * syn_bits] * shots},
        "data": {"num_shots": shots, "num_bits": data_bits, "counts": {},
                 "bitstrings": ["0" * data_bits] * shots},
    }


def test_ingest_preserves_order_and_shape():
    decoded = {"job_id": "j1", "label": "t", "pubs": [_pub(0, 6, 7, 3), _pub(1, 6, 7, 3)]}
    job = ingest_job(decoded, EXPECTED)
    assert isinstance(job, IngestedJob)
    assert job.shots("data") == 3
    assert [p.pub_index for p in job.pubs] == [0, 1]
    assert all(len(p.registers["data"]) == 3 for p in job.pubs)


def test_malformed_rejections():
    base = {"job_id": "j", "label": "t", "pubs": [_pub(0, 6, 7, 2)]}
    with pytest.raises(MalformedRecordError):
        ingest_job({"job_id": "j", "label": "t", "pubs": []}, EXPECTED)  # no pubs
    bad = json.loads(json.dumps(base)); bad["pubs"][0].pop("data")
    with pytest.raises(MalformedRecordError, match="missing register"):
        ingest_job(bad, EXPECTED)
    bad = json.loads(json.dumps(base)); bad["pubs"][0]["syn_r0"]["num_bits"] = 5
    with pytest.raises(MalformedRecordError, match="num_bits"):
        ingest_job(bad, EXPECTED)
    bad = json.loads(json.dumps(base)); bad["pubs"][0]["data"]["bitstrings"] = ["0" * 6 + "2"] * 2
    with pytest.raises(MalformedRecordError, match="non-binary"):
        ingest_job(bad, EXPECTED)
    bad = json.loads(json.dumps(base)); bad["pubs"][0]["data"]["num_shots"] = 9
    with pytest.raises(MalformedRecordError, match="num_shots"):
        ingest_job(bad, EXPECTED)


def test_detector_and_parity_math():
    assert xor_bits("0101", "0011") == "0110"
    assert no_reset_detector("0101", "0101") == "0000"
    assert terminal_data_parity("0101") == "0"
    assert terminal_data_parity("0111") == "1"
    with pytest.raises(MalformedRecordError):
        terminal_data_parity("012")
    decoded = {"job_id": "j", "label": "t", "pubs": [_pub(0, 2, 3, 2), _pub(1, 2, 3, 2)]}
    decoded["pubs"][0]["syn_r0"]["bitstrings"] = ["00", "11"]
    decoded["pubs"][1]["syn_r0"]["bitstrings"] = ["01", "11"]
    decoded["pubs"][0]["data"]["bitstrings"] = ["000", "111"]
    decoded["pubs"][1]["data"]["bitstrings"] = ["001", "110"]
    job = ingest_job(decoded, {"syn_r0": 2, "data": 3})
    dets = reconstruct_detectors(job)
    assert dets[0] == ["00", "11"]
    assert dets[1] == ["01", "00"]
    assert terminal_parities(job) == ["1", "0"]  # last shot of each pub: 111->1, 110->0


def test_real_rep7_fixture_ingests():
    """Recovered baseline_data job (ibm_fez): 40 pubs x 4096 shots, syn_r0(6)+data(7)."""
    fixture = Path.home() / ".osiris/evidence/qec-rep7/raw/baseline_data__dcgoehdq9bcs73a9k6pg__decoded.json"
    if not fixture.exists():
        pytest.skip("REP7 raw evidence not present on this host")
    decoded = json.loads(fixture.read_text())
    job = ingest_job(decoded, EXPECTED)
    assert job.job_id == "dcgoehdq9bcs73a9k6pg"
    assert len(job.pubs) == 40
    assert job.shots("data") == 4096
    parities = terminal_parities(job)
    assert len(parities) == 40 and set(parities) <= {"0", "1"}
