"""Paths to the frozen data used by the historical v1 client contract."""
from pathlib import Path

PROBLEM_SET = Path(__file__).resolve().parents[1] / "compatibility-data" / "ecdsa-legacy-v1"

# Trusted package directories; never selected from submitted source.
PROBLEM_DIRECTORIES = {"ecdsa.fail": PROBLEM_SET / "ecdsa-fail"}
