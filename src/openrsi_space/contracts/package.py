"""Public final-candidate API contract; ECDSA keeps its existing receipt format."""
from copy import deepcopy
import re

from openrsi_space.common import OpenRSIError, finite_number

ADAPTER = "openrsi-problem-v1"
JUDGE = {"policies": {"scoring": {"version": "openrsi-final-candidate-v1"},
                      "validity": {"version": "openrsi-package-evaluator-v1"}},
         "fields": {"scores": True, "validity": True}}


def is_package(request):
    problems = request.get("problem_set", [])
    return (isinstance(problems, list) and len(problems) == 1
            and isinstance(problems[0], dict) and problems[0].get("adapter") == ADAPTER)


def validate_problem(problem):
    """Accept only the package interface this client understands."""
    try:
        if (problem["adapter"] != ADAPTER or problem["judge"] != JUDGE
                or not isinstance(problem["id"], str) or not problem["id"]
                or not isinstance(problem["release"], str) or not problem["release"]
                or not re.fullmatch(r"[0-9a-f]{40}", problem["repository"]["commit"])
                or not re.fullmatch(r"[0-9a-f]{64}", problem["source_sha256"])
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", problem["evaluator_image"])
                or problem["metric"]["direction"] not in {"minimize", "maximize"}
                or not isinstance(problem["metric"]["name"], str)):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise OpenRSIError("Server returned an unsupported or incomplete problem contract; update the client or contact the operator.") from None
    return deepcopy(problem)


def validate_outcome(document, result, request):
    """Read the server's scalar projection, bound to the saved request and result."""
    from .results import bound_result
    bound_result(result, request, result["evaluation_id"])
    problem = validate_problem(request["problem_set"][0])
    try:
        graded = document["evaluation"]
        if (document["protocol"] != "openrsi-outcomes-v1"
                or document["evaluation_id"] != result["evaluation_id"]
                or document["receipt_available"] is not False
                or result["status"] != "completed" or result["trace_available"] is not True
                or type(graded["valid"]) is not bool or graded["valid"] != result["valid"]
                or not isinstance(graded["reason"], str) or not graded["reason"].strip()
                or graded["metric"] != problem["metric"]):
            raise ValueError
        finite_number(graded["normalized_model_usd"], nonnegative=True)
        if graded["valid"]:
            finite_number(graded["score"], nonnegative=True)
            if problem["metric"].get("kind") == "integer" and type(graded["score"]) is not int:
                raise ValueError
        elif graded["score"] is not None:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise OpenRSIError("Package outcome does not match the completed evaluation or its score contract.") from None
    return {key: deepcopy(graded[key]) for key in
            ("valid", "reason", "score", "metric", "normalized_model_usd")}


def require_no_receipt(request):
    if is_package(request):
        raise OpenRSIError("Package evaluations do not support Yukon receipts. Use remote status or remote wait for the saved score.")
