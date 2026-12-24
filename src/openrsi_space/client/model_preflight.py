"""Credential-free funding compatibility check before local builds or inference."""
import json

from openrsi_space.common import OpenRSIError
from openrsi_space.compatibility import FUNDING_PROTOCOL
from openrsi_space.contracts.accounting import model_prices
from openrsi_space.contracts.model_cutoffs import validate_dev_eval_cap
from openrsi_space.contracts.model_registry import remote_model
from . import transport


def problem_catalog(base):
    try:
        catalog = json.loads(transport.fetch(base + '/public/problems', None, limit=2 * 1024 * 1024, timeout=10))
        if not isinstance(catalog['problems'], list):
            raise ValueError
        return catalog
    except (ValueError, KeyError, TypeError):
        raise OpenRSIError('Cannot validate the evaluator problem catalog.') from None


def track_entry(catalog, track_id):
    """Resolve a unique track record from a fetched /public/problems catalog."""
    from .evaluations import validate_track_id
    validate_track_id(track_id)
    raw_tracks = catalog.get('tracks', []) if isinstance(catalog, dict) else []
    if not isinstance(raw_tracks, list):
        raise OpenRSIError('Choose a unique track from /public/problems.')
    tracks = [t for t in raw_tracks if isinstance(t, dict) and t.get('id') == track_id]
    if len(tracks) != 1:
        raise OpenRSIError('Choose a unique track from /public/problems.')
    return tracks[0]


def track_max_dev_evaluations(track_doc):
    """Extract and validate an optional max_dev_evaluations cap from a track document."""
    if not isinstance(track_doc, dict):
        return None
    run_limits = track_doc.get('run_limits')
    if isinstance(run_limits, dict) and run_limits.get('max_dev_evaluations') is not None:
        return validate_dev_eval_cap(run_limits['max_dev_evaluations'], 'run_limits.max_dev_evaluations')
    return None


def check_funded_package(
    problem_id,
    *,
    release=None,
    source_sha256=None,
    tools_sha256=None,
    track_id=None,
    evaluation=None,
    base=None,
):
    """Verify a local package against the hosted catalog, threading optional track_id."""
    from . import evaluations

    endpoint = transport.endpoint() if base is None else base
    track_doc = None
    if track_id is not None:
        evaluations.validate_track_id(track_id)
        catalog = problem_catalog(endpoint)
        try:
            hosted, tools_sha = evaluations._resolve_funded(catalog, problem_id, track_id, evaluation)
        except (KeyError, TypeError, AttributeError):
            raise OpenRSIError("Cannot validate the evaluator's problem catalog.") from None
        track_doc = track_entry(catalog, track_id)
        track_max_dev_evaluations(track_doc)
    else:
        hosted, tools_sha = evaluations.funded_package(
            endpoint, problem_id, track_id=None, evaluation=evaluation
        )
    if hosted is None:
        raise OpenRSIError('Select a unique platform-funded package from /public/problems.')
    if ((release is not None and hosted.get('release') != release)
            or (source_sha256 is not None and hosted.get('source_sha256') != source_sha256)
            or (tools_sha256 is not None and tools_sha != tools_sha256)):
        raise OpenRSIError('Local package or tools differ from the funded release. No local run started.')
    return hosted, tools_sha, track_doc


def check_bundled_problem(problem):
    """Stop before local spend if the hosted service retired this contract."""
    catalog = problem_catalog(transport.endpoint())
    if problem not in catalog['problems']:
        raise OpenRSIError(
            'The evaluator no longer accepts this bundled problem. No local run started. '
            'Prepare the active package from /public/problems, then use local run --problem-dir '
            'with --interactive-evaluation. Use --local-only for an independent experiment.')


def check(models, pricing):
    remotes = []
    for model in models:
        remote = remote_model(model)
        if remote is None:
            raise OpenRSIError(
                f"No supported remote equivalent for {model['provider']}/{model['name']}. "
                'Update the client or choose a supported model before testing. '
                'Use --local-only only for experiments without a remote eligibility check.')
        try:
            model_prices(model, pricing)
        except OpenRSIError:
            raise OpenRSIError('Selected local model has no reference pricing. Update the client '
                               'or supply a trusted --pricing schedule before testing.') from None
        remotes.append(remote)
    try:
        policy = json.loads(transport.fetch(transport.endpoint() + '/public/funding-policy',
                                           None, limit=65536, timeout=10))
        if not isinstance(policy, dict) or policy.get('protocol') != FUNDING_PROTOCOL:
            raise ValueError
        equivalences = policy['local_evidence_models']['equivalences']
        if not isinstance(equivalences, list):
            raise ValueError
        providers = policy.get('providers', [])
        if not isinstance(providers, list) or any(not isinstance(provider, str) for provider in providers):
            raise ValueError
        if policy.get('enabled') is not True or 'openrouter' not in providers:
            raise OpenRSIError('Remote funding is unavailable. Retry later, or use --local-only '
                               'to test without checking remote eligibility.')
        for local, remote in zip(models, remotes):
            pair = {k: local[k] for k in ('provider', 'name')}
            target = {k: remote[k] for k in ('provider', 'name')}
            if pair != target and not any(g.get('remote') == target and pair in g.get('local', [])
                                          for g in equivalences if isinstance(g, dict)):
                raise OpenRSIError(
                    f"The evaluator does not currently support {local['provider']}/{local['name']} "
                    f"as evidence for {remote['name']}. No local run started. "
                    'Check remote funding-policy or use --local-only for an independent experiment.')
            if policy.get('model_selection') == 'restricted' and target not in policy.get('models', []):
                raise OpenRSIError('The evaluator does not fund the selected model. No local run started.')
    except OpenRSIError:
        raise
    except (ValueError, KeyError, TypeError):
        raise OpenRSIError('Cannot validate the evaluator model policy. No local run started. '
                           'Retry, or use --local-only for an independent experiment.') from None
    return remotes
