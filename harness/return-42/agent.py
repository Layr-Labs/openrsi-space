"""Offline Echo 42 harness: write the expected answer in the run workspace."""
from pathlib import Path

answer = Path("answer/answer.txt")
answer.parent.mkdir(parents=True, exist_ok=True)
answer.write_text("42\n")
