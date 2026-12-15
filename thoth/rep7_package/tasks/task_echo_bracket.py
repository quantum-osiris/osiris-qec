"""Held-out task: classify ECHO temporal ordering from execution windows."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from osiris_qec.campaign_infra import require_echo_bracketing, EchoOrderError

def classify(windows, data_arm="data"):
    try:
        require_echo_bracketing(windows, data_arm)
        return "BRACKETED"
    except EchoOrderError:
        return "NOT_BRACKETED"

# grader cases (hidden from trainee until grading): pre-only, post-only, both, none
