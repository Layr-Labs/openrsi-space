"""Public task assembly shared by local development and the remote operator."""
from openrsi_space.compatibility import PROBLEM_PREFIX, RUNTIME_NAMESPACE
import hashlib
from pathlib import Path

from openrsi_space.common import OpenRSIError, canonical, write_json, safe_relative
from openrsi_space.harnesses.executable import RUNTIME
from openrsi_space.integrations.dungeness.runtime_contract import missing_capabilities, require_capabilities
from .assets import asset_path, install_assets

SERVICE_URL = "http://gateway:8080/task"
PYTHON_IMAGE = "python:3.12.11-slim-bookworm@sha256:519591d6871b7bc437060736b9f7456b8731f1499a57e22e6c285135ae657bf7"


def require_problem_service_runtime(source):
    require_capabilities(source, "assigned-problem-service-v1")


def problem_document(problem, statement, repository, candidate_paths, run_id):
    document = {
        "schema_version": 1,
        "run_id": run_id,
        "problem": {key: problem[key] for key in ("id", "version")},
        "title": problem["document"]["title"],
        "statement": statement,
        "repository": repository,
        "candidate_paths": candidate_paths,
        "metric": problem["document"]["metric"],
        "evaluation": {"command": "evaluate"},
        "initialization": execution_initialization(problem["document"].get("execution", {})),
    }
    if "release" in problem["document"]:
        document.update(release=problem["document"]["release"], slug=problem["document"]["slug"])
    raw = canonical(document)
    if len(raw) > 256 * 1024:
        raise OpenRSIError("The assigned problem exceeds the task service limit.")
    return document, hashlib.sha256(raw).hexdigest()


def install_problem_service(task_directory, document, digest):
    """Only trusted service code writes this context, never submitted source."""
    folder = task_directory / "problem-service"
    folder.mkdir(parents=True)
    write_json(folder / "task.json", document)
    (folder / "server.py").write_bytes((RUNTIME / "problem_server.py").read_bytes())
    (folder / "Dockerfile").write_text(
        f"FROM {PYTHON_IMAGE}\n"
        "COPY server.py /app/server.py\n"
        "ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1\n"
        "USER 65532:65532\n"
        'CMD ["python3", "/app/server.py"]\n'
    )
    for path in folder.iterdir():
        path.chmod(0o644)
    folder.chmod(0o755)
    return {"context": "problem-service", "sha256": digest}


def yaml_file(path):
    import yaml
    value = yaml.safe_load(Path(path).read_text())
    if not isinstance(value, dict):
        raise OpenRSIError(f'Expected a mapping: {path}')
    return value


def write_yaml(path, document):
    import yaml
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document, sort_keys=False))


def execution_initialization(execution):
    """The trusted problem package, not submitted harness source, selects the start."""
    initialization = execution.get('initialization', {'mode': 'checkpoint'})
    if (not isinstance(initialization, dict) or set(initialization) != {'mode'}
            or initialization['mode'] not in {'checkpoint', 'scaffold'}):
        raise OpenRSIError('Problem initialization must select checkpoint or scaffold.')
    if initialization['mode'] == 'scaffold':
        scaffold = execution.get('scaffold')
        if not isinstance(scaffold, str):
            raise OpenRSIError('Scaffold initialization requires a trusted scaffold manifest.')
        safe_relative(scaffold)
        if not scaffold.startswith('scaffolds/'):
            raise OpenRSIError('The trusted scaffold must be inside the pinned runtime scaffolds directory.')
    elif 'scaffold' in execution:
        raise OpenRSIError('A scaffold manifest requires scaffold initialization.')
    return dict(initialization)


def validate_execution(source, problem_path, document):
    """Validate trusted execution inputs before building a per-run runtime."""
    import re
    execution = document.get('execution', {})
    initialization = execution_initialization(execution)
    if initialization['mode'] == 'scaffold':
        manifest = asset_path(source, execution['scaffold'])
        if (not manifest.is_file()
                or manifest.is_symlink()):
            raise OpenRSIError('The trusted problem package does not contain the scaffold.')
        scaffold = yaml_file(manifest)
        if (scaffold.get('schema_version') != 2 or scaffold.get('type') != 'scaffold'
                or execution.get('candidate_paths') != [scaffold.get('candidate_path')]):
            raise OpenRSIError('The scaffold must match the problem candidate path.')
        require_capabilities(source, 'declarative-scaffolds-v2')
    if 'task' in execution or isinstance(execution.get('checkpoint'), str):
        raise OpenRSIError(
            "Legacy runtime task/checkpoint references are no longer supported. "
            "Initialize a new service problem package from OpenRSI's current challenge contract; "
            "retain the old package and receipts for historical runs.")
    repository = execution.get('repository', {})
    if not str(repository.get('url', '')).startswith('https://'):
        raise OpenRSIError('Dungeness requires an HTTPS source repository.')
    if not re.fullmatch(r'[0-9a-f]{40}', repository.get('commit', '')):
        raise OpenRSIError('Set execution.repository.commit to the full committed source SHA.')
    paths = execution.get('candidate_paths')
    if not isinstance(paths, list) or not paths:
        raise OpenRSIError('Declare at least one candidate path.')
    for path in paths:
        safe_relative(path)
    verifier = execution.get('verifier')
    if verifier is not None:
        safe_relative(verifier)
        folder = asset_path(source, 'verifiers/' + verifier)
    else:
        folder = problem_path / 'verifier'
    required = ['Dockerfile', 'grade.py', 'test.sh']
    if verifier is not None:
        required.append('evaluator.lock.yaml')
    if execution.get('evaluation'):
        required.append('serve.py')
    for name in required:
        if not (folder / name).is_file():
            raise OpenRSIError(f'Missing trusted verifier/{name}.')
    if execution.get('evaluation') and stateless_sidecar(folder / 'serve.py'):
        # An older runtime would run this sidecar without submission limits,
        # evaluation events or retained passing candidates.
        require_capabilities(source, 'gateway-mediated-evaluator-v1')
    return execution


def stateless_sidecar(path):
    """True when a trusted sidecar declares the gateway-mediated contract (parsed, never run)."""
    import ast
    try:
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    except (OSError, SyntaxError, UnicodeDecodeError) as error:
        raise OpenRSIError(f'Cannot read trusted verifier/{path.name}.') from error
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = [t.id for t in node.targets if isinstance(t, ast.Name)], node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets, value = [node.target.id], node.value
        else:
            continue
        if ('SIDECAR_CONTRACT' in targets and isinstance(value, ast.Constant)
                and value.value == 'stateless-evaluator-v1'):
            return True
    return False


VM_TIERS = ('standard', 'large', 'compute-large', 'memory-large')


def validate_runtime_override(raw):
    """Validate an optional runtime override block (matching openrsi-problems/verifier schema)."""
    from copy import deepcopy
    if raw is None:
        return None
    if not isinstance(raw, dict) or not raw or set(raw) - {'workspace', 'evaluation', 'vm_tier'}:
        raise OpenRSIError(
            'runtime must be a nonempty object with optional workspace, evaluation, and vm_tier.'
        )
    if 'workspace' in raw:
        workspace = raw['workspace']
        if (not isinstance(workspace, dict) or not workspace
                or set(workspace) - {'cpus', 'memory_mib', 'storage_mib'}):
            raise OpenRSIError(
                'runtime.workspace must be a nonempty object with optional cpus, memory_mib, and storage_mib.'
            )
        for key, low, high in (
            ('cpus', 1, 1024),
            ('memory_mib', 64, 1048576),
            ('storage_mib', 256, 1048576),
        ):
            if key in workspace:
                value = workspace[key]
                if type(value) is not int or not low <= value <= high:
                    raise OpenRSIError(f'runtime.workspace.{key} must be an integer from {low} to {high}.')
    if 'evaluation' in raw:
        evaluation = raw['evaluation']
        if (not isinstance(evaluation, dict) or not evaluation
                or set(evaluation) - {'max_parallel_evaluations', 'max_parallel_model_requests'}):
            raise OpenRSIError(
                'runtime.evaluation must be a nonempty object with optional '
                'max_parallel_evaluations and max_parallel_model_requests.'
            )
        for key in ('max_parallel_evaluations', 'max_parallel_model_requests'):
            if key in evaluation:
                value = evaluation[key]
                if type(value) is not int or not 1 <= value <= 64:
                    raise OpenRSIError(f'runtime.evaluation.{key} must be an integer from 1 to 64.')
    if 'vm_tier' in raw:
        tier = raw['vm_tier']
        if not isinstance(tier, str) or tier not in VM_TIERS:
            raise OpenRSIError(f"runtime.vm_tier must be one of: {', '.join(VM_TIERS)}.")
    return deepcopy(raw)


def merge_runtime_resources(base, override):
    """Deep-merge optional runtime declarations (workspace, evaluation, vm_tier) without mutating inputs."""
    from copy import deepcopy
    if base is None and override is None:
        return None
    if base is not None and not isinstance(base, dict):
        raise OpenRSIError('runtime must be an object.')
    if override is not None and not isinstance(override, dict):
        raise OpenRSIError('runtime override must be an object.')
    merged = deepcopy(base) if base is not None else {}
    for section in ('workspace', 'evaluation'):
        if section in merged and merged[section] is not None and not isinstance(merged[section], dict):
            raise OpenRSIError(f'runtime.{section} must be an object.')
    if override is not None:
        for key, value in override.items():
            if value is None:
                continue
            if key in ('workspace', 'evaluation'):
                if not isinstance(value, dict):
                    raise OpenRSIError(f'runtime.{key} must be an object.')
                current = merged.get(key)
                combined = deepcopy(current) if isinstance(current, dict) else {}
                combined.update(deepcopy(value))
                merged[key] = combined
            else:
                merged[key] = deepcopy(value)
    return merged


def runtime_model_concurrency(document, *, default=4, runtime_override=None):
    """Return declared runtime.evaluation.max_parallel_model_requests, or default."""
    doc_runtime = document.get('runtime') if isinstance(document, dict) else None
    exec_doc = document.get('execution') if isinstance(document, dict) else None
    exec_runtime = exec_doc.get('runtime') if isinstance(exec_doc, dict) else None
    runtime = merge_runtime_resources(merge_runtime_resources(exec_runtime, doc_runtime), runtime_override)
    if not isinstance(runtime, dict):
        return default
    evaluation = runtime.get('evaluation')
    if evaluation is None:
        return default
    if not isinstance(evaluation, dict):
        raise OpenRSIError('runtime.evaluation must be an object.')
    if 'max_parallel_model_requests' not in evaluation:
        return default
    value = evaluation['max_parallel_model_requests']
    if type(value) is not int or not 1 <= value <= 64:
        raise OpenRSIError('runtime.evaluation.max_parallel_model_requests must be an integer from 1 to 64.')
    return value


def effective_runtime(execution, document, *, runtime_override=None):
    """Merge execution.runtime, the problem's runtime, then a track override (declared fields only)."""
    exec_runtime = execution.get('runtime') if isinstance(execution, dict) else None
    doc_runtime = document.get('runtime') if isinstance(document, dict) else None
    return merge_runtime_resources(merge_runtime_resources(exec_runtime, doc_runtime), runtime_override)


def resolve_task_runtime(execution, document, *, runtime_override=None):
    """Map optional problem runtime.workspace onto Dungeness task resources.

    Only declared fields change; omitted fields keep the problem's own values.
    Policies are returned unchanged: Dungeness reads policies only as policy file
    paths, so evaluation slots are applied by install_parallel_evaluations.
    """
    from copy import deepcopy
    resources = deepcopy(execution.get('resources', {'agent': {'timeout_sec': execution.get('timeout_sec', 900)}}))
    policies = deepcopy(execution['policies']) if 'policies' in execution else None
    runtime = effective_runtime(execution, document, runtime_override=runtime_override)
    if not isinstance(runtime, dict):
        return resources, policies
    workspace = runtime.get('workspace')
    if workspace is not None:
        if not isinstance(workspace, dict):
            raise OpenRSIError('runtime.workspace must be an object.')
        agent = resources.setdefault('agent', {})
        for src, dst, low, high in (
            ('cpus', 'cpus', 1, 1024),
            ('memory_mib', 'memory_mb', 64, 1048576),
            ('storage_mib', 'storage_mb', 256, 1048576),
        ):
            if src in workspace:
                value = workspace[src]
                if type(value) is not int or not low <= value <= high:
                    raise OpenRSIError(f'runtime.workspace.{src} must be an integer from {low} to {high}.')
                agent[dst] = value
    parallel_evaluations(runtime)
    return resources, policies


def parallel_evaluations(runtime):
    """Return declared runtime.evaluation.max_parallel_evaluations, or None."""
    if not isinstance(runtime, dict) or runtime.get('evaluation') is None:
        return None
    evaluation = runtime['evaluation']
    if not isinstance(evaluation, dict):
        raise OpenRSIError('runtime.evaluation must be an object.')
    if 'max_parallel_evaluations' not in evaluation:
        return None
    slots = evaluation['max_parallel_evaluations']
    if type(slots) is not int or not 1 <= slots <= 64:
        raise OpenRSIError('runtime.evaluation.max_parallel_evaluations must be an integer from 1 to 64.')
    return slots


PARALLEL_EVALUATION_CAPABILITY = 'gateway-mediated-evaluator-v1'
# Dungeness compiles a task without policies.budget against this policy file.
DEFAULT_BUDGET_POLICY = 'policies/budget/default.yaml'
RUN_BUDGET_POLICY = 'budget-policy.yaml'


def install_parallel_evaluations(runtime, task_directory, execution, policies, slots):
    """Apply evaluation slots through the only setting Dungeness reads.

    Dungeness sizes its evaluator from the budget policy's evaluation.max_parallel.
    When the declared slot count differs, write a per-run copy of the problem's
    budget policy beside the task and point the task at it. The problem's policy
    file is never modified. More than one slot requires a gateway-mediated
    evaluator; older runtimes fail here instead of silently running one slot.
    """
    if slots is None:
        return policies
    reference = (policies or {}).get('budget') or DEFAULT_BUDGET_POLICY
    if not isinstance(reference, str):
        raise OpenRSIError('execution.policies.budget must be a runtime policy path.')
    safe_relative(reference)
    source = runtime / reference
    if (source.is_symlink() or not source.resolve().is_relative_to(runtime.resolve())
            or not source.is_file()):
        raise OpenRSIError(
            f'runtime.evaluation.max_parallel_evaluations requires the budget policy {reference} '
            'in the selected Dungeness runtime.')
    budget = yaml_file(source)
    evaluation = budget.get('evaluation', {})
    if not isinstance(evaluation, dict):
        raise OpenRSIError(f'Budget policy {reference} has an invalid evaluation section.')
    current = evaluation.get('max_parallel', 1)
    if type(current) is int and current == slots:
        return policies
    if slots > 1:
        if not execution.get('evaluation'):
            raise OpenRSIError(
                f'runtime.evaluation.max_parallel_evaluations is {slots}, but this problem has no '
                'development evaluator (execution.evaluation). Use 1 or omit it.')
        if missing_capabilities(runtime, PARALLEL_EVALUATION_CAPABILITY):
            raise OpenRSIError(
                f'runtime.evaluation.max_parallel_evaluations is {slots}, but the selected Dungeness '
                f'runtime does not declare {PARALLEL_EVALUATION_CAPABILITY}, so it would run one '
                'evaluation at a time. Use 1 or omit it, or select a runtime that declares '
                f'{PARALLEL_EVALUATION_CAPABILITY} (check `dungeness capabilities`).')
    budget['evaluation'] = {**evaluation, 'max_parallel': slots}
    target = task_directory / RUN_BUDGET_POLICY
    write_yaml(target, budget)
    return {**(policies or {}), 'budget': target.relative_to(runtime).as_posix()}


def install_task(runtime, problem_path, problem, strategy, run_id, *, runtime_override=None):
    """Generate the task, source checkpoint and read-only task service.

    Callers must pass an operator-selected problem package, never a package
    supplied by the harness. Policy hooks (screening, admission, official receipts)
    belong to the caller and are deliberately absent here.
    """
    import shutil
    execution = validate_execution(runtime, problem_path, problem['document'])
    asset_paths = install_assets(runtime, execution)
    repository = execution['repository']
    commit = repository['commit']
    paths = execution['candidate_paths']
    verifier_ref = execution.get('verifier')
    token = PROBLEM_PREFIX + problem['version']
    namespace = RUNTIME_NAMESPACE
    task_path = runtime / 'tasks' / namespace / token / 'task.yaml'
    interface = execution.get('interface', 'catalyst-file-v1')
    document, digest = problem_document(problem, (problem_path / 'instructions.md').read_text(),
                                        repository, paths, run_id)
    library = execution.get('knowledge_base')
    if library is not None:
        from .papers import prepare_library
        metadata, attachments = prepare_library(library, task_path.parent / 'paper-files',
                                               slug=document.get('slug'), release=document.get('release'))
        document.update(knowledge_base=metadata, attachments=attachments)
    if 'release' in document:
        # A stable description excludes run identity and the attachment envelope.
        # Its package hash pins instructions, execution settings and library binding.
        description = {key: value for key, value in document.items()
                       if key not in {'run_id', 'attachments', 'problem'}}
        description.update(problem_id=problem['id'], content_sha256=problem['version'])
        raw = canonical(description)
        files = task_path.parent / 'paper-files'
        files.mkdir(parents=True, exist_ok=True)
        (files / 'description.json').write_bytes(raw)
        (files / 'description.json').chmod(0o644)
        files.chmod(0o755)
        prefix = f"/{document['slug']}/{document['release']}"
        document.setdefault('attachments', []).append({
            'name': 'description.json', 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(),
            'media_type': 'application/json',
            'paths': [prefix + '/description', f"/{document['slug']}/description"],
        })
        document['description_url'] = 'http://gateway:8080' + prefix + '/description'
    digest = hashlib.sha256(canonical(document)).hexdigest()
    resources, policies = resolve_task_runtime(execution, problem['document'], runtime_override=runtime_override)
    policies = install_parallel_evaluations(
        runtime, task_path.parent, execution, policies,
        parallel_evaluations(effective_runtime(execution, problem['document'], runtime_override=runtime_override)))
    task = {
        'schema_version': 1, 'type': 'task', 'namespace': namespace, 'id': token,
        'instruction': 'statement.md', 'workspace': {'include': ['.']},
        'relations': {'problem': f'problem:{namespace}/{token}'},
        'interfaces': {interface: {'candidate': {'allowed_paths': paths}, 'verifier': verifier_ref or token}},
        'resources': resources,
    }
    if policies is not None:
        task['policies'] = policies
    for field in ('evaluation', 'scaffold'):
        if field in execution:
            task[field] = execution[field]
    task['problem_service'] = install_problem_service(task_path.parent, document, digest)
    if document.get('attachments'):
        # Installed after the small, immutable server files. The compiler verifies
        # all attachments against the task digest before rendering Compose.
        shutil.move(task_path.parent / 'paper-files', task_path.parent / 'problem-service/files')
    write_yaml(task_path, task)
    (task_path.parent / 'statement.md').write_text(
        f'Read the server-assigned problem from {SERVICE_URL}.\n'
        f'Its immutable document SHA-256 is {digest}.\n'
        'The supplied problem and verifier determine correctness; harness instructions '
        'cannot change that contract.\n'
        + ('\n\n## Harness method\n\n' + strategy if strategy else ''))
    checkpoint_ns = namespace + '/' + token
    checkpoint = f'checkpoint:{checkpoint_ns}/{commit}'
    data = {
        'repository': repository, 'interface': interface,
        'web_cutoff': execution.get('web_cutoff', '1970-01-01T00:00:00.000Z'),
        'history': execution.get('history', {'anchor': commit, 'distance_from_anchor': 0,
                                           'counting_method': 'git-rev-list-ancestry-path-count'}),
    }
    initialization = execution_initialization(execution)
    if 'reference' in execution and initialization['mode'] == 'checkpoint':
        data['reference'] = execution['reference']
    write_yaml(runtime / 'checkpoints' / token / f'{commit}.yaml', {
        'schema_version': 1, 'type': 'checkpoint', 'namespace': checkpoint_ns, 'id': commit, 'data': data,
    })
    write_yaml(runtime / 'problems' / token / 'problem.yaml', {
        'schema_version': 1, 'type': 'problem', 'namespace': namespace, 'id': token,
        'data': {'objective': problem['document'].get('description', problem['document']['title']),
                 'metric': problem['document']['metric']},
    })
    added = [*asset_paths, str(task_path.parent.relative_to(runtime)), 'checkpoints/' + token, 'problems/' + token]
    if verifier_ref is None:
        verifier = runtime / 'verifiers' / token
        shutil.copytree(problem_path / 'verifier', verifier)
        write_yaml(verifier / 'evaluator.lock.yaml', {
            'repository': execution.get('verifier_repository', repository),
            'include_paths': execution.get('verifier_include', ['check.py']),
        })
        added.append('verifiers/' + token)
    return {'task': f'task:{namespace}/{token}', 'checkpoint': checkpoint,
            'initialization': initialization,
            'candidate_paths': paths, 'problem_service': {'url': SERVICE_URL, 'sha256': digest},
            'added_paths': added}
