"""The seeded faults and the observations which confirm each one."""

from dataclasses import dataclass
import re

from runtime import replace_once


@dataclass(frozen=True)
class Fault:
    name: str
    stage: int
    message: str
    point: str
    seed: object
    observe: object


def wrong_catalog_digest(case, target):
    repo, declarations = target
    if repo != "openrsi-problems":
        return target
    return repo, [(package, field, "0" * 64 if (package, field, path) == (
        "echo.42/v1", "snapshot", "catalog/legacy-guides.json") else value, path)
            for package, field, value, path in declarations]


def corrupt_tar(case, first_chunk):
    return bytes([first_chunk[0] ^ 1]) + first_chunk[1:] if first_chunk else first_chunk


def edit_frozen_harness(case, harness):
    with (harness / "agent.py").open("a") as agent:
        agent.write("\n# Edited after freezing.\n")


def zero_call_harness(case, harness):
    (harness / "agent.py").write_bytes((case.manager / "harness/return-42/agent.py").read_bytes())


def drift_gateway_pin(case, path):
    replace_once(path, case.inputs["pins"]["sources"]["dungeness"], "0" * 40)


def different_hashes(observation):
    expected, actual = observation["expected"], observation["actual"]
    return (isinstance(expected, str) and isinstance(actual, str)
            and len(expected) == len(actual) and len(actual) in {40, 64}
            and re.fullmatch(r"[0-9a-f]+", expected) and re.fullmatch(r"[0-9a-f]+", actual)
            and expected != actual)


def zero_requests(observation):
    return observation["actual"] == {"requests": 0, "state": "settled", "method": "gateway"}


FAULTS = (
    Fault("consumer digest mismatch", 2, "Echo 42 v1 consumer snapshot mismatch",
          "consumer declarations", wrong_catalog_digest, different_hashes),
    Fault("corrupted package", 2, "Echo 42 v1 archive digest mismatch",
          "Echo archive", corrupt_tar, different_hashes),
    Fault("harness differs from the frozen copy", 3, "frozen harness hash mismatch",
          "frozen harness", edit_frozen_harness, different_hashes),
    Fault("zero-call harness", 3, "no settled model request through the gateway",
          "harness", zero_call_harness, zero_requests),
    Fault("fixture answers 41", 3, "Echo 42 v1 score mismatch",
          "fixture answer", lambda case, answer: "41",
          lambda observation: type(observation["actual"]) in (int, float) and observation["actual"] == 0),
    Fault("pin drift", 7, "workspace gateway pin declaration differs",
          "gateway pin", drift_gateway_pin, different_hashes),
)
