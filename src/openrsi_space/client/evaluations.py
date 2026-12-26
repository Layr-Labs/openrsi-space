"""Resumable submission, polling, cancellation and retained artifact access."""
from openrsi_space.compatibility import ARTIFACT_PROTOCOL, DIAGNOSTICS_PROTOCOL
from openrsi_space.compatibility import environment as _environment
import base64
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.parse
import uuid
from openrsi_space.common import OpenRSIError, now, read_json, snapshot_directory, write_json
from openrsi_space.credentials import platform_access
from openrsi_space.contracts.harness import SOURCE_EXCLUDES, validate_execution
from openrsi_space.contracts.evaluation import validate_evaluation_config
from openrsi_space.contracts.results import (
    PROTOCOL, PENDING, TERMINAL, digest, judge_input, bound_result,
    judgment, verification_reference, evaluation_id,
)
from openrsi_space.contracts.accounting import evaluation_models, pricing_schedule
from openrsi_space.challenge.catalog import initial_problems
from .configuration import evaluation_config
from .state import request_lock, private_json, export_private_json
from . import transport

MAX_SOURCE_BYTES = 8 * 1024 * 1024
TRACK_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


def validate_track_id(track_id):
    if not isinstance(track_id, str) or not TRACK_ID_RE.fullmatch(track_id):
        raise OpenRSIError(
            "Invalid track_id; expected 1-64 lowercase alphanumeric or hyphen characters starting with an alphanumeric."
        )
    return track_id


def funded_package(base, problem_id, *, track_id=None, evaluation=None):
    from .model_preflight import problem_catalog
    catalog = problem_catalog(base)
    try:
        return _resolve_funded(catalog, problem_id, track_id, evaluation)
    except (KeyError, TypeError, AttributeError):
        raise OpenRSIError("Cannot validate the evaluator's problem catalog.") from None


def _resolve_funded(catalog, problem_id, track_id, evaluation):
    problems = catalog["problems"]
    if track_id is not None:
        tracks = [t for t in catalog.get("tracks", []) if t["id"] == track_id]
        if len(tracks) != 1:
            raise OpenRSIError("Choose a unique track from /public/problems.")
        binding, limits = tracks[0]["problem"], tracks[0]["run_limits"]
        if problem_id is not None and problem_id != binding["id"]:
            raise OpenRSIError("Track and selected problem differ.")
        if evaluation and (evaluation["limits"]["max_seconds"] > limits["max_seconds"]
                           or evaluation["max_model_credits"] > limits["max_model_credits"]):
            raise OpenRSIError(f"Track {track_id} permits --max-seconds {limits['max_seconds']} "
                               f"and --budget {limits['max_model_credits']} at most.")
        problems = [p for p in problems if p["id"] == binding["id"] and p["release"] == binding["release"]
                    and digest([p]) == binding["contract_sha256"]]
        # A track alone can select the installed v1 contract during migration.
        # Never reinterpret an unknown or unfunded package as v1.
        if (problem_id is None and len(problems) == 1 and not problems[0].get("adapter")
                and problems == initial_problems()):
            return None, None
        problem_id = binding["id"]
    funded = catalog.get("funded_packages", {})
    matches = [p for p in problems if p["id"] == problem_id and p.get("adapter") == "openrsi-problem-v1"
               and digest([p]) in funded]
    if len(matches) != 1:
        raise OpenRSIError("Select a unique platform-funded package from /public/problems.")
    problem = matches[0]
    tools = funded[digest([problem])]["tools_sha256"]
    if not isinstance(tools, str) or not re.fullmatch(r"[0-9a-f]{64}", tools):
        raise OpenRSIError("The funded package has no valid tools digest.")
    return problem, tools


def pending_submission(state, base, submission, config, publication, execution, *,
                       problem_id=None, track_id=None, problem_release=None):
    """An uncertain operation is bound to the original contract, even after a cutover."""
    if _environment("OPENRSI_LOCAL_ECDSA") == "1" or _environment("OPENRSI_LOCAL_TEST") == "1":
        return None, None
    source = None
    matches = []
    for folder in (state / "remote/pending", state / "yukon/pending"):
        for path in folder.glob("*.json"):
            if not re.fullmatch(r"[0-9a-f]{64}", path.stem):
                continue
            try:
                saved = read_json(path)
                request_id = saved.pop("request_id")
                # The origin is encoded only in the filename. Other origins may
                # legitimately have pending requests with an identical body.
                if path.name != digest({"base": base, "body": saved}) + ".json":
                    continue
                problem, = saved["problem_set"]
                if not transport.safe_uuid(request_id) or saved["protocol"] != PROTOCOL:
                    raise ValueError
                if (saved["evidence_mode"] != "remote" or saved["evaluation"] != config
                        or saved["publication"] != publication or saved.get("track_id") != track_id
                        or saved["context"] != {"kind": "yukon-solver"}
                        or (problem_id is not None and problem["id"] != problem_id)):
                    continue
                package = (problem_release is None and (problem_id is not None or track_id is not None)
                           and problem.get("adapter") == "openrsi-problem-v1")
                legacy = (problem_id is None and problem.get("adapter") is None
                          and problem["release"] == (problem_release or "v1"))
                if not (package or legacy):
                    continue
                version = saved["source"]["digest"]
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                raise OpenRSIError("Cannot verify a pending submission. Check its status before retrying.") from None
            if source is None:
                source = source_snapshot(submission, execution)[0]["version"]
            if version == source:
                matches.append((request_id, problem))
    if len(matches) > 1:
        raise OpenRSIError("Multiple pending submissions match. Check the existing evaluations before retrying.")
    return matches[0] if matches else (None, None)


def request_body(submission: Path, base: str, *, judge=None, context=None, package_problem=None,
                 evaluation_overrides=None, pricing=None, check_pricing=True, execution=None,
                 publication=None, problem_release=None, track_id=None, pending_legacy=None) -> dict:
    if track_id is not None:
        validate_track_id(track_id)
    from openrsi_space.publication import publication_choices
    publication = publication_choices(publication, require_public=True)
    config = evaluation_config(submission / "evaluation.json", evaluation_overrides,
                               pricing=pricing, check_pricing=check_pricing)
    from openrsi_space.credentials import require_active_models
    require_active_models(evaluation_models(config))
    snapshot, archive = source_snapshot(submission, execution)
    if snapshot["kind"] != "harness":
        raise OpenRSIError("Submission must contain an executable harness.")
    execution = snapshot["document"].get("execution")
    validate_execution(execution)
    if execution["dockerfile"] not in snapshot["files"]:
        raise OpenRSIError("Missing build recipe in harness source.")
    from .source_limits import measure, check, DEFAULT_EXPANDED_BYTES
    check(measure(snapshot, archive), DEFAULT_EXPANDED_BYTES, MAX_SOURCE_BYTES)
    if package_problem is not None:
        if problem_release or _environment("OPENRSI_LOCAL_ECDSA") == "1" or _environment("OPENRSI_LOCAL_TEST") == "1":
            raise OpenRSIError("Select a remote package separately from a legacy release or local fixture.")
        problem_set, mode, judge = [package_problem], "remote", package_problem["judge"]
    elif pending_legacy is not None:
        problem_set, mode = [pending_legacy], "remote"
    else:
        problem_set, mode = initial_problems(release=problem_release), "remote"
    if _environment("OPENRSI_LOCAL_ECDSA") == "1":
        if _environment("OPENRSI_LOCAL_TEST") == "1":
            raise OpenRSIError("Choose OPENRSI_LOCAL_ECDSA or OPENRSI_LOCAL_TEST, not both.")
        if urllib.parse.urlsplit(base).hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise OpenRSIError("Local ECDSA evaluations require a loopback service.")
        mode = "local-ecdsa"
    if _environment("OPENRSI_LOCAL_TEST") == "1":
        if urllib.parse.urlsplit(base).hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise OpenRSIError("Local-test evaluations require a loopback service.")
        fixture_path = _environment("OPENRSI_LOCAL_PROBLEM_SET")
        if not fixture_path:
            raise OpenRSIError("Local-test mode requires OPENRSI_LOCAL_PROBLEM_SET.")
        problem_set, mode = read_json(Path(fixture_path)), "local-test"
    body = {"protocol": PROTOCOL,
            "source": {"digest": snapshot["version"], "archive_base64": base64.b64encode(archive).decode()},
            "evaluation": config, "problem_set": problem_set,
            "publication": publication,
            "pricing": pricing_schedule() if pricing is None else pricing,
            "evidence_mode": mode, "judge": judge if judge is not None else judge_input(None),
            "context": context if context is not None else {"kind": "yukon-solver"}}
    if track_id is not None:
        body["track_id"] = track_id
    return body


def source_snapshot(submission, execution=None):
    document = None
    if execution is not None:
        validate_execution(execution)
        document = {"schema_version": 1, "kind": "harness", "id": "submitted-agent",
                    "title": "Submitted agent", "execution": execution}
    return snapshot_directory(submission, exclude=SOURCE_EXCLUDES, harness_document=document)


class RemoteClient:
    def __init__(self, state: Path, *, bearer=None):
        self.state = state.resolve()
        self.base = transport.endpoint()
        self.bearer = bearer if bearer is not None else transport.solver_token()

    def folder(self, identity):
        return self.state / "remote/evaluations" / evaluation_id(identity)

    def pending_path(self, body):
        name = digest({"base": self.base, "body": body}) + ".json"
        # Preserve uncertain requests created before the standalone client existed.
        legacy = self.state / "yukon/pending" / name
        return legacy if legacy.is_file() else self.state / "remote/pending" / name

    def _saved_operation(self, key):
        if not transport.safe_uuid(key):
            raise OpenRSIError("Expected a canonical request UUID.")
        matches = []
        for folder in (self.state / "remote/pending", self.state / "yukon/pending"):
            for path in folder.glob("*.json"):
                if path.is_symlink() or not path.is_file() or not re.fullmatch("[a-f0-9]{64}", path.stem):
                    continue
                try:
                    request = read_json(path)
                except (OSError, ValueError, RecursionError):
                    continue
                if isinstance(request, dict) and request.get("request_id") == key:
                    body = {k: v for k, v in request.items() if k != "request_id"}
                    if path.stem == digest({"base": self.base, "body": body}):
                        matches.append((path, request))
        if not matches:
            raise OpenRSIError("No saved request for this ID and evaluator. Check the original --state.")
        if len(matches) > 1:
            raise OpenRSIError("Multiple saved requests for this ID. Keep all copies and contact the operator.")
        return matches[0]

    def recover(self, key):
        """Restore polling state from a positive lookup. Never retry admission on a miss."""
        pending, request = self._saved_operation(key)
        with request_lock(pending):
            proof = {"request_id": key, "request_digest": digest(request)}
            try:
                if pending.is_symlink() or not pending.is_file() or digest(read_json(pending)) != proof["request_digest"]:
                    raise ValueError
            except (OSError, ValueError, RecursionError):
                raise OpenRSIError("Pending request changed during recovery.") from None
            try:
                response = transport.solver_fetch(self.base, "/evaluations/resolve", self.bearer,
                                                  document=proof, limit=4096)
            except transport.HTTPFailure as error:
                if error.status == 409:
                    raise OpenRSIError("The saved request differs from the accepted operation. "
                                       "Keep the file and contact the operator before resubmitting.") from None
                raise OpenRSIError(f"Lookup inconclusive (HTTP {error.status}). Check the evaluator and account. "
                                   "Keep the saved request and check with the operator before resubmitting.") from None
            except OSError:
                raise OpenRSIError("Lookup inconclusive. Keep the saved request and retry recovery.") from None
            try:
                reply = json.loads(response)
            except (ValueError, RecursionError):
                raise OpenRSIError("Invalid operation lookup response.") from None
            if not isinstance(reply, dict) or any(reply.get(k) != v for k, v in proof.items()):
                raise OpenRSIError("Evaluator did not confirm this saved request.")
            identity = evaluation_id(reply.get("evaluation_id"))
            path = self.folder(identity) / "session.json"
            if path.exists():
                session = self.session(identity)
                if digest(session.get("request")) != proof["request_digest"]:
                    raise OpenRSIError("Existing evaluation session belongs to a different request.")
            else:
                private_json(path, {"base": self.base, "request": request})
        return {"evaluation_id": identity, "request_id": key}

    def submit(self, submission: Path, *, judge=None, model_token=None, evaluation_overrides=None,
               execution=None, publication=None, problem_release=None, track_id=None,
               local_check=None, auto_publication=None, package_problem=None, pending_legacy=None, _quote_retry=False):
        if os.environ.get("GITHUB_ACTIONS") == "true":
            raise OpenRSIError("GitHub Actions must retrieve an existing result through openrsi-space yukon-run.")
        resume = local_check and local_check.get("status") == "resuming" and not _quote_retry
        if pending_legacy is not None and not resume:
            raise OpenRSIError("A saved legacy contract requires its original pending submission.")
        submission = submission.resolve()
        body = request_body(submission, self.base, judge=judge, evaluation_overrides=evaluation_overrides,
                            check_pricing=False, execution=execution, publication=publication,
                            problem_release=problem_release, track_id=track_id, package_problem=package_problem,
                            pending_legacy=pending_legacy)
        from openrsi_space.credentials import require_remote_models, decode_remote_access
        require_remote_models(evaluation_models(body['evaluation']))
        if local_check is not None:
            from .local_check import request_identity
            if local_check.get('request_identity') != request_identity(body):
                raise OpenRSIError('Submission changed after its local check; review it and retry.')
        quote_path = None
        if resume:
            from .local_check import pending_request
            saved = pending_request(self.state, body, self.base)
            if not saved or saved["request_id"] != local_check["request_id"]:
                raise OpenRSIError("Pending submission changed after its local check. Retry the command.")
            if not isinstance(saved.get("pricing"), dict):
                raise OpenRSIError("Invalid pricing in saved submission.")
            cached = self.state / "remote/quotes" / (digest({"base": self.base, "body": body}) + ".json")
            if cached.is_file() and read_json(cached) == saved["pricing"]:
                quote_path = cached
            body["pricing"] = saved["pricing"]
            if "local_evidence" in saved:
                body["local_evidence"] = saved["local_evidence"]
            try:
                validate_evaluation_config(body["evaluation"], pricing=body["pricing"])
            except (KeyError, TypeError, OpenRSIError) as error:
                raise OpenRSIError("Invalid pricing in saved submission.") from error
        try:
            if not resume:
                validate_evaluation_config(body["evaluation"])
        except OpenRSIError:
            # Shape/provider checks have already passed; resolve new model prices
            # at the service before sending any model credential.
            quote_path = self.state / "remote/quotes" / (digest({"base": self.base, "body": body}) + ".json")
            with request_lock(quote_path):
                if quote_path.is_file():
                    body["pricing"] = read_json(quote_path)
                else:
                    reply = json.loads(transport.solver_fetch(self.base, "/pricing/quote", self.bearer,
                        document={"models": evaluation_models(body["evaluation"]),
                                  **({"funding": "platform"} if platform_access(body["evaluation"]) else {})}))
                    body["pricing"] = reply["pricing"]
                    validate_evaluation_config(body["evaluation"], pricing=body["pricing"])
                    private_json(quote_path, body["pricing"])
            validate_evaluation_config(body["evaluation"], pricing=body["pricing"])
        from openrsi_space.credentials import temporary_access
        if resume and temporary_access(body["evaluation"]):
            # The original credential is never part of the durable operation.
            model_token = None
        elif temporary_access(body["evaluation"]):
            decode_remote_access(body['evaluation'], model_token)
        elif model_token is not None:
            raise OpenRSIError("This access mode does not accept personal model credentials.")
        if platform_access(body['evaluation']) and not resume:
            from .funding import preflight
            preflight(self, body)
            from .local_evidence import attach
            attach(self, body, local_check)
        pending = self.pending_path(body)
        with request_lock(pending):
            if pending.is_file():
                request = read_json(pending)
                if resume and request.get("request_id") != local_check["request_id"]:
                    raise OpenRSIError("Pending submission changed. Retry the command.")
                if {k: v for k, v in request.items() if k != "request_id"} != body:
                    raise OpenRSIError("Saved evaluation request does not match the current source/configuration.")
            elif resume:
                raise OpenRSIError("Pending submission disappeared. Check its status before retrying.")
            else:
                request = {**body, "request_id": str(uuid.uuid4())}
                private_json(pending, request)
            if auto_publication is not None:
                from .yukon_publication import prepare
                prepare(self, request, auto_publication)
            private = {"model_token": model_token} if model_token is not None else {}
            try:
                accepted = json.loads(transport.solver_fetch(self.base, "/evaluations", self.bearer,
                                                   document=request, **private))
                if not isinstance(accepted, dict):
                    raise OpenRSIError("Invalid evaluation response. Retry the same saved request.")
            except transport.HTTPFailure as error:
                error.saved_request_id = transport.safe_uuid(request.get('request_id'))
                # Keep only the transport's allowlisted diagnostic projection, not
                # the raw response, source envelope, headers or model credential.
                local_id = transport.safe_uuid(request.get("request_id"))
                diagnostic = self.state / "remote/diagnostics" / ((local_id or pending.stem) + ".json")
                try:
                    private_json(diagnostic, {"schema_version": 1, "at": now(),
                        "request_id": local_id, "http_status": error.status,
                        "details": error.details})
                    error.diagnostic_path = diagnostic
                except OSError:
                    error.diagnostic_write_failed = True
                if error.status != 410 or _quote_retry or (not resume and quote_path is None):
                    raise
                # A proxy can also return 410. Discard an uncertain operation
                # only on an explicit expiry response for this request.
                if (error.details.get("reason") != "pricing_quote_expired"
                        or error.details.get("request_id") != request["request_id"]):
                    raise
                pending.unlink()
                if quote_path is not None:
                    quote_path.unlink(missing_ok=True)
                if resume:
                    raise OpenRSIError("The saved quote expired before acceptance. Review the current "
                                       "contract and submit again for a new quote.") from error
                accepted = None
            if accepted is None:
                identity = None
            else:
                identity = evaluation_id(accepted.get("evaluation_id"))
                if accepted.get("request_id") != request["request_id"]:
                    raise OpenRSIError("Evaluator accepted a different operation key.")
                session_path = self.folder(identity) / "session.json"
                recorded_check = local_check
                if local_check is not None and local_check.get('status') == 'resuming' and session_path.is_file():
                    recorded_check = read_json(session_path).get('local_check', local_check)
                private_json(session_path, {
                    "base": self.base, "request": request, "submission": str(submission),
                    **({'automatic_publication': True} if auto_publication is not None else {}),
                    **({"evaluation_overrides": evaluation_overrides} if evaluation_overrides else {}),
                    **({"pricing_quote": str(quote_path)} if quote_path else {}),
                    **({"execution": execution} if execution else {}),
                    **({"local_check": recorded_check} if recorded_check is not None else {}),
                })
        if identity is None:
            return self.submit(submission, judge=judge, model_token=model_token,
                               evaluation_overrides=evaluation_overrides, execution=execution,
                               publication=publication, problem_release=problem_release,
                               track_id=track_id, local_check=local_check,
                               auto_publication=auto_publication, package_problem=package_problem, _quote_retry=True)
        return {"evaluation_id": identity, "request_id": request["request_id"],
                "source_digest": body["source"]["digest"], "evidence_mode": body["evidence_mode"],
                **({"publication": {"state": "pending", "benchmark_id": auto_publication['benchmark_id']}}
                   if auto_publication is not None else {})}

    def session(self, identity):
        path = self.folder(identity) / "session.json"
        if not path.is_file():
            raise OpenRSIError("Unknown local evaluation; use the same --state directory that submitted it.")
        session = read_json(path)
        if session["base"] != self.base:
            raise OpenRSIError("Evaluator transport.endpoint differs from the saved evaluation.")
        return session

    def status(self, identity):
        session = self.session(identity)
        result = json.loads(transport.solver_fetch(self.base, f"/evaluations/{identity}", self.bearer))
        bound_result(result, session["request"], identity)
        if result["status"] in TERMINAL:
            private_json(self.folder(identity) / "result.json", result)
        return result

    def clear_pending(self, session):
        body = {k: v for k, v in session["request"].items() if k != "request_id"}
        pending = self.pending_path(body)
        with request_lock(pending):
            if pending.is_file() and read_json(pending) == session["request"]:
                pending.unlink()
            if session.get("pricing_quote"):
                Path(session["pricing_quote"]).unlink(missing_ok=True)

    def diagnostics(self, identity, output=None):
        identity = evaluation_id(identity)
        result = json.loads(transport.solver_fetch(
            self.base, f"/evaluations/{identity}/diagnostics", self.bearer))
        if (not isinstance(result, dict) or result.get("protocol") != DIAGNOSTICS_PROTOCOL
                or result.get("evaluation_id") != identity or result.get("scoring_evidence") is not False):
            raise OpenRSIError("Diagnostic report does not match this evaluation.")
        if output is not None:
            export_private_json(Path(output).expanduser().absolute(), result)
        return result

    def logs(self, identity, output):
        """Download sanitized owner logs; never print harness-controlled text."""
        import io
        import zipfile
        identity = evaluation_id(identity)
        data = transport.solver_fetch(self.base, f"/evaluations/{identity}/logs", self.bearer,
                                      limit=65 * 1024**2)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo("manifest.json")
            if info.file_size > 16384:
                raise OpenRSIError("Oversized log manifest.")
            report = json.loads(archive.read(info))
            if (report.get("protocol") != "openrsi-harness-logs-v1"
                    or report.get("evaluation_id") != identity or report.get("sanitized") is not True
                    or report.get("scoring_evidence") is not False):
                raise OpenRSIError("Log report does not match this evaluation.")
        import tempfile
        target = Path(output).expanduser().absolute()
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
                temporary = Path(stream.name)
                os.fchmod(stream.fileno(), 0o600)
                stream.write(data)
            temporary.replace(target)
        finally:
            if temporary is not None: temporary.unlink(missing_ok=True)
        return {"evaluation_id": identity, "output": str(target), "coverage": report["coverage"]}

    def cancel(self, identity):
        identity = evaluation_id(identity)
        result = json.loads(transport.solver_fetch(
            self.base, f"/evaluations/{identity}/cancel", self.bearer, document={}))
        if result.get("evaluation_id") != identity:
            raise OpenRSIError("Cancellation response does not match this evaluation.")
        if (self.folder(identity) / "session.json").is_file():
            session = self.session(identity)
            bound_result(result, session["request"], identity)
            if result["status"] in TERMINAL:
                private_json(self.folder(identity) / "result.json", result)
                self.clear_pending(session)
        return {key: result[key] for key in (
            "evaluation_id", "status", "cancellation_requested", "trace_available", "reason"
        ) if key in result}

    def wait(self, identity):
        from openrsi_space.progress import progress_line, diagnostic_lines
        folder = self.folder(identity)
        session = self.session(identity)
        previous = None
        started = time.monotonic()
        last_report = started
        with request_lock(folder / "wait.json"):
            while True:
                result = self.status(identity)
                current = time.monotonic()
                if result["status"] != previous or current - last_report >= 15:
                    print(progress_line(result, current - started), file=sys.stderr, flush=True)
                    previous = result["status"]
                    last_report = current
                if result["status"] in TERMINAL:
                    for line in diagnostic_lines(result):
                        print(line, file=sys.stderr, flush=True)
                    if result["status"] != "completed":
                        self.clear_pending(session)
                        reason = result.get("reason")
                        reason = reason[:2048] if isinstance(reason, str) and reason else "No reason supplied."
                        # The remote response is untrusted terminal text.
                        raise OpenRSIError(f"Remote evaluation {result['status']}; reason: "
                                            f"{json.dumps(reason, ensure_ascii=True)}; retained details: {folder}")
                    request = session["request"]
                    if request.get("problem_set") and request["problem_set"][0].get("adapter") == "openrsi-problem-v1":
                        # The hosted package score has no ECDSA metrics or Yukon receipt.
                        observations = result.get("observations")
                        if (not isinstance(observations, list) or len(observations) != 1
                                or not isinstance(observations[0], dict)
                                or not isinstance(observations[0].get("evaluation"), dict)
                                or type(result.get("valid")) is not bool or not isinstance(result.get("reason"), str)):
                            raise OpenRSIError("Remote evaluator omitted the package judgment.")
                        observation = observations[0]
                        problem = request["problem_set"][0]
                        if (observation.get("problem_id") != problem["id"]
                                or observation.get("source_sha256") != problem["source_sha256"]
                                or observation.get("evaluator_image") != problem["evaluator_image"]):
                            raise OpenRSIError("Package result does not match the assigned problem.")
                        artifact = {"package": problem["id"], "valid": result["valid"],
                                    "score": observation["evaluation"].get("score"), "metric": problem["metric"],
                                    "reason": result["reason"]}
                        private_json(folder / "judgment.json", artifact)
                        self.clear_pending(session)
                        return artifact
                    artifact = judgment(result, request)
                    private_json(folder / "judgment.json", artifact)
                    private_json(folder / "verification.json", verification_reference(result, session["request"]))
                    self.clear_pending(session)
                    return artifact
                time.sleep(5)

    def export_reference(self, identity, submission=None):
        session = self.session(identity)
        retained = self.folder(identity) / "verification.json"
        if retained.is_symlink() or not retained.is_file():
            raise OpenRSIError("No retained verification reference. Run remote wait with the evaluation ID.")
        if submission is None:
            # Recovery may have only the private evaluation directory. Never guess an export path.
            if "submission" not in session:
                return retained
            saved = session["submission"]
            if not isinstance(saved, str) or not saved:
                raise OpenRSIError("Invalid submission path in the saved evaluation.")
            submission = Path(saved)
            if not submission.exists():
                return retained
        else:
            submission = Path(submission).resolve()
        snapshot, _ = source_snapshot(submission, session.get("execution"))
        if (snapshot["version"] != session["request"]["source"]["digest"]
                or evaluation_config(submission / "evaluation.json", session.get("evaluation_overrides"),
                                     pricing=session["request"]["pricing"])
                != session["request"]["evaluation"]):
            raise OpenRSIError("Submission changed during evaluation; its original result is retained in remote state.")
        reference = read_json(retained)
        write_json(submission / "verification.json", reference)
        return submission / "verification.json"

    def artifacts(self, identity):
        identity = evaluation_id(identity)
        document = json.loads(transport.solver_fetch(
            self.base, f"/evaluations/{identity}/artifacts", self.bearer))
        if document.get("protocol") != ARTIFACT_PROTOCOL or document.get("evaluation_id") != identity:
            raise OpenRSIError("Artifact manifest does not match this evaluation.")
        return document

    def download_artifact(self, identity, kind, output):
        identity = evaluation_id(identity)
        if kind != "harness":
            raise OpenRSIError("Only harness source can be downloaded. Traces are retained internally.")
        manifest = self.artifacts(identity)
        expected = manifest["artifacts"][kind]
        descriptor = json.loads(transport.solver_fetch(
            self.base, f"/evaluations/{identity}/artifacts/{kind}", self.bearer))
        if any(descriptor.get(k) != expected.get(k) for k in ("sha256", "bytes", "media_type")):
            raise OpenRSIError("Download descriptor does not match the artifact manifest.")
        size, sha = descriptor["bytes"], descriptor["sha256"]
        if (type(size) is not int or not 0 < size <= 512 * 1024 * 1024
                or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)):
            raise OpenRSIError("Invalid artifact size or checksum.")
        options = {"limit": size, "output": output, "expected_sha256": sha, "expected_size": size}
        url = descriptor["url"]
        local = f"/evaluations/{identity}/artifacts/{kind}/content"
        if url == local:
            transport.solver_fetch(self.base, local, self.bearer, **options)
        else:
            parts = urllib.parse.urlsplit(url)
            if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.fragment:
                raise OpenRSIError("Artifact object downloads require HTTPS.")
            transport.fetch(url, "", **options)  # Never forward the solver's credential to object storage.
        return {"evaluation_id": identity, "kind": kind, "sha256": sha,
                "bytes": size, "path": str(Path(output).resolve())}

    def sharing(self, identity, changes=None):
        identity = evaluation_id(identity)
        route = f"/evaluations/{identity}/sharing"
        body = {"protocol": ARTIFACT_PROTOCOL, **changes} if changes is not None else None
        result = json.loads(transport.solver_fetch(self.base, route, self.bearer, document=body))
        if result.get("harness") or result.get("traces"):
            result["public_manifest"] = self.base + f"/public/evaluations/{identity}/artifacts"
            result["public_page"] = self.base + f"/public/evaluations/{identity}"
        return result
