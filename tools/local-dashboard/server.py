#!/usr/bin/env python3
"""OpenRSI dashboard: Mac host controls, local history and launch queue.

Run: python3 /path/to/server.py [--port 8765] (defaults to repo/local-data; binds 127.0.0.1 only)
Stdlib only. Launched runs are detached (own session), so stopping this server never stops a run.
"""
import argparse, datetime, fcntl, glob, html, json, math, os, re, secrets, shutil, signal, subprocess, sys, threading, time, uuid
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import jobs
from mac_backend import Mac
from harness_registry import HarnessRegistry
from problem_registry import ProblemRegistry
from mac_checks import check as check_mac
from runtime_download import RuntimeDownload
from runtime_updates import RuntimeUpdate
from runtime_setup import RuntimeSetup
from yukon_login import YukonLogin
from workspace_bootstrap import WorkspaceBootstrap
from workspace_local import LocalRuns
from model_choices import MODEL_CHOICES
from problem_guides import with_guides

# Workspace holding harness/, runlogs/ and the client state dirs (.openrsi, .openrsi-new).
DASH = Path(__file__).resolve().parent
WS = Path(os.environ.get("OPENRSI_WORKSPACE", DASH.parents[1] / "local-data")).expanduser().resolve()
YUKON_FONTS = ("PPTelegraf-Variable.woff2", "ABCReproVariable.woff2")
STATE = Path(os.environ.get("OPENRSI_DASH_STATE",
             WS / (".dashboard-state" if (WS / ".dashboard-state").exists() else "dashboard-state"))).expanduser()
QUEUE_FILE = STATE / "queue.json"
SETTINGS_FILE = STATE / "settings.json"
LOCAL = WS / ".openrsi/local"
# Runs of model-ensemble harnesses (evaluation.json schema v4) use a newer client with its own state dir.
NEW_STATE = WS / ".openrsi-new"
LOCALS = [LOCAL, NEW_STATE / "local"]
# Client used for multi-model / non-default launches (a venv install: bin/openrsi-space next to bin/python).
NEW_CLIENT = Path(os.environ.get("OPENRSI_NEW_CLIENT") or shutil.which("openrsi-space") or "openrsi-space")


def evaluation_metrics(event):
    """Preserve arbitrary numeric evaluator metrics, including older flat events."""
    reserved = {"schema_version", "run_id", "sequence", "source", "kind", "event_id",
                "request_id", "observed_at", "recorded_at", "timestamp", "operation",
                "status", "score", "best_score", "candidate_sha256", "source_sha256",
                "submissions_used", "submissions_limit", "submissions_remaining",
                "duration_ms", "usage", "cumulative_usage", "error", "message", "metrics"}
    values = event.get("metrics") if "metrics" in event else {
        key: value for key, value in event.items() if key not in reserved}
    if not isinstance(values, dict):
        return {}
    result = {}
    for key, value in values.items():
        if not isinstance(key, str) or not key or type(value) not in (int, float):
            continue
        try:
            if math.isfinite(value):
                result[key] = value
        except OverflowError:
            pass
    return result


def run_dir(rid):
    if not isinstance(rid, str) or not re.fullmatch(r"local-[A-Za-z0-9_-]+", rid):
        raise ValueError("Invalid local run ID.")
    for base in LOCALS:
        if (base / rid).exists():
            return base / rid
    return LOCAL / rid


def storage_paths():
    try:
        mac_runs = str(Path(mac.config()["state"]) / "runs")
    except (OSError, ValueError):
        mac_runs = None
    return {"workspace": str(WS), "drafts": str(WS / "drafts"),
            "development": str(WS / "harness-dev"),
            "incubator": str(WS / "harness-incubator"), "harnesses": str(WS / "harness"),
            "requests": str(mac.profiles_dir),
            "problems": str(Path(mac_runs).parent / "problems") if mac_runs else str(WS / "problems"),
            "local_runs": [str(path) for path in LOCALS], "mac_runs": mac_runs,
            "workspace_runs": str(STATE / "workspace-runs"),
            "manager": str(STATE)}


def pause_reserve(harness_name):
    """Pause allowance (seconds) declared by a pausable harness's pause.json; 0 if not pausable."""
    d = read_json(WS / "harness" / (harness_name or "") / "pause.json", None)
    try:
        return float(d.get("reserve_seconds", 0)) if isinstance(d, dict) else 0.0
    except (TypeError, ValueError):
        return 0.0


LAB_IN_CONTAINER = "/tmp/rj-lab"


def main_container(rid):
    """Docker name of the run's agent container (compose project = lowercased harbor trial dir)."""
    hits = glob.glob(str(run_dir(rid) / f"dungeness/runs/projects/catalyst/{rid}/harbor/*/task__*"))
    hits = [h for h in hits if os.path.isdir(h)]
    return (os.path.basename(max(hits, key=os.path.getmtime)).lower() + "__env-main-1") if hits else None


def pause_status(rid):
    return cached("pause:" + rid, 4, lambda: _pause_status(rid))


def _pause_status(rid):
    c = main_container(rid)
    if not c:
        return None
    try:
        out = subprocess.run(["docker", "exec", c, "cat", f"{LAB_IN_CONTAINER}/control/state.json",
                              f"{LAB_IN_CONTAINER}/control/deadline"],
                             capture_output=True, text=True, timeout=8).stdout
        state_line, _, rest = out.partition("}")
        st = json.loads(state_line + "}")
        st["deadline"] = float(rest.strip().split()[0]) if rest.strip() else None
        st["container"] = c
        return st
    except Exception:
        return None


def set_pause(rid, action):
    c = main_container(rid)
    if not c or action not in ("pause", "run"):
        return False, "no container for that run"
    r = subprocess.run(["docker", "exec", c, "sh", "-c",
                        f'mkdir -p {LAB_IN_CONTAINER}/control && printf "%s\\n" "$1" > {LAB_IN_CONTAINER}/control/pause',
                        "sh", action], capture_output=True, text=True, timeout=15)
    _ttl.pop("pause:" + rid, None)
    return r.returncode == 0, (r.stderr.strip() or "ok")


def staged_token_expiry(log):
    """Expiry of the access token a run was launched with (from its staged file; token never read out)."""
    for item in queue():
        if item.get("log") == log:
            d = read_json(SCRATCH / f"claude-access-dash-{item['id']}.json", None)
            try:
                return datetime.datetime.fromisoformat(d["claude-subscription"]["expires_at"]).timestamp()
            except Exception:
                return None
    return None


DEFAULT_MODEL = "claude-opus-5-5"
STAGING = WS / ".launch-staging"


def model_choices():
    return cached("models", 3600, _model_choices)


def _model_choices():
    """claude-subscription request models priced by the newer client (fallback: Opus 5.5 only)."""
    try:
        out = subprocess.run([str(NEW_CLIENT.parent / "python"), "-c",
                              "import json\nfrom openrsi_space.contracts.accounting import pricing_schedule\n"
                              "print(json.dumps([m for e in pricing_schedule()['entries'] "
                              "if e.get('provider')=='claude-subscription' for m in e['request_models']]))"],
                             capture_output=True, text=True, timeout=60).stdout
        names = json.loads(out)
        return names if names else [DEFAULT_MODEL]
    except Exception:
        return [DEFAULT_MODEL]


def harness_roles(harness_name):
    d = read_json(WS / "harness" / (harness_name or "") / "launch-options.json", None)
    roles = d.get("roles") if isinstance(d, dict) else None
    return [str(r) for r in roles] if isinstance(roles, list) and roles else ["model"]


def harness_defaults(harness_name):
    """Default model/effort per role: the harness's evaluation.json if present, else Opus 5.5 / high."""
    roles = harness_roles(harness_name)
    declared = ensemble_models(harness_name) or []
    e = read_json(WS / "harness" / (harness_name or "") / "evaluation.json", None)
    if not declared and isinstance(e, dict) and isinstance(e.get("model"), dict) and e["model"].get("name"):
        declared = [e["model"]]
    out = []
    for i, _ in enumerate(roles):
        m = declared[i] if i < len(declared) else (declared[0] if declared else {})
        out.append({"name": m.get("name") or DEFAULT_MODEL, "effort": m.get("reasoning_effort") or "high"})
    return out


def model_list(models):
    """Per-role choices -> declared model list (deduplicated by name; positional roles keep order)."""
    out = []
    for m in models:
        if out and m["name"] == out[-1]["name"] and len(out) == 1 and m is not models[0]:
            continue
        if any(x["name"] == m["name"] for x in out):
            continue
        out.append(m)
    return out


def stage_harness(item):
    """Per-launch copy of the harness with an evaluation.json holding the chosen models.
    evaluation.json is excluded from the harness version, so the harness identity is unchanged."""
    import shutil
    dest = STAGING / item["id"] / item["harness"]
    shutil.copytree(WS / "harness" / item["harness"], dest, ignore=shutil.ignore_patterns("__pycache__"))
    models = [{"provider": "claude-subscription", "name": m["name"], "reasoning_effort": m["effort"]}
              for m in model_list(item["models"])]
    ev = {"schema_version": 4 if len(models) > 1 else 3, "llm_access": {"grant_id": "grant_temporary_provider"},
          "model": models[0], "max_model_credits": float(item["budget"]),
          "limits": {"max_model_tokens": None, "max_seconds": int(item["max_seconds"])}}
    if len(models) > 1:
        ev["models"] = models
    (dest / "evaluation.json").write_text(json.dumps(ev, indent=2) + "\n")
    return dest


def ensemble_models(harness_name):
    """Declared model list if the harness ships an evaluation.json v4 ensemble, else None."""
    e = read_json(WS / "harness" / harness_name / "evaluation.json", None)
    if isinstance(e, dict) and e.get("schema_version") == 4 and isinstance(e.get("models"), list):
        return e["models"]
    return None
RUNLOGS = WS / "runlogs"
# Per-launch provider access files (mode 0600, inside a 0700 dir). Keep outside any synced/shared folder.
SCRATCH = Path(os.environ.get("OPENRSI_DASH_ACCESS_DIR", STATE / "access")).expanduser().resolve()
# macOS Keychain item holding the Claude Code subscription login. A non-default CLAUDE_CONFIG_DIR
# gets a suffixed item name ("Claude Code-credentials-<hash>"); set CLAUDE_KEYCHAIN_ITEM to match.
KEYCHAIN_ITEM = os.environ.get("CLAUDE_KEYCHAIN_ITEM", "Claude Code-credentials")
TOKEN_MIN_REQUIRED = 5
# A running gateway holds the access token it started with and refuses requests once it expires
# (provider_credentials_unavailable stops the run), so a run must start with a token that outlives it.
TOKEN_MARGIN_MIN = 10


def token_required(q=None):
    pending = [i for i in (q if q is not None else queue()) if i.get("state") == "queued"]
    return int(pending[0]["max_seconds"] / 60) + TOKEN_MARGIN_MIN if pending else TOKEN_MIN_REQUIRED
DOCKER_NETWORK_CEILING = 31
EFFORTS = ["low", "medium", "high"]
LOCAL_ENABLED = True

STATE.mkdir(parents=True, exist_ok=True)
SCRATCH.mkdir(parents=True, exist_ok=True)
os.chmod(SCRATCH, 0o700)
lock = threading.RLock()
_cache = {}          # path -> (size, mtime, parsed)
_runlog_map = {}     # log path -> (mtime, run id)
_ttl = {}            # name -> (expires, value)
mac = Mac(WS, STATE)
yukon_login = YukonLogin(STATE)
mac.yukon_login = yukon_login
registry = HarnessRegistry(STATE)
problem_registry = ProblemRegistry(STATE, WS)
bootstrap = WorkspaceBootstrap(WS, STATE, mac, registry)
workspace_runs = LocalRuns(WS, STATE, mac, bootstrap, problem_registry.tools)
checks_lock = threading.Lock()
runtime_download = RuntimeDownload(STATE, WS)
runtime_update = RuntimeUpdate(STATE, mac)
runtime_setup = RuntimeSetup(runtime_update, runtime_download)


def cached(name, seconds, fn):
    hit = _ttl.get(name)
    if hit and hit[0] > time.time():
        return hit[1]
    v = fn()
    _ttl[name] = (time.time() + seconds, v)
    return v


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def iso(ts):
    return datetime.datetime.fromisoformat(ts) if ts else None


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return default


def write_json(path, value):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(value, indent=1))
    tmp.replace(path)


def settings():
    s = read_json(SETTINGS_FILE, {})
    s.setdefault("max_concurrent", 2)
    s.setdefault("paused", False)
    return s


def queue():
    return read_json(QUEUE_FILE, [])


# ---------------------------------------------------------------- token / docker

def token_minutes():
    return cached("token", 20, _token_minutes)


def _token_minutes():
    try:
        raw = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_ITEM, "-w"],
                             capture_output=True, text=True, timeout=10).stdout
        o = json.loads(raw)["claudeAiOauth"]
        return int((o["expiresAt"] / 1000 - time.time()) / 60)
    except Exception:
        return None


def stage_token(path):
    raw = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_ITEM, "-w"],
                         capture_output=True, text=True, timeout=10).stdout
    o = json.loads(raw)["claudeAiOauth"]
    exp = datetime.datetime.fromtimestamp(o["expiresAt"] / 1000, tz=datetime.timezone.utc)
    old = os.umask(0o077)
    try:
        Path(path).write_text(json.dumps({"claude-subscription": {
            "access_token": o["accessToken"], "expires_at": exp.isoformat()}}))
    finally:
        os.umask(old)


def docker_networks():
    return cached("docker", 20, _docker_networks)


def _docker_networks():
    try:
        out = subprocess.run(["docker", "network", "ls", "-q"], capture_output=True, text=True, timeout=10).stdout
        return len(out.split())
    except Exception:
        return None


# ---------------------------------------------------------------- processes

def live_processes(fresh=False):
    if fresh:
        _ttl.pop("procs", None)
    return cached("procs", 5, _live_processes)


def _live_processes():
    """openrsi-space local run python processes -> {pid, log, run_id, started}."""
    out = subprocess.run(["ps", "-axo", "pid=,lstart=,command="], capture_output=True, text=True).stdout
    procs = []
    owned_logs = {str(Path(i["log"]).resolve()): i["log"] for i in queue() if i.get("log")}
    for line in out.splitlines():
        if not re.search(r"openrsi-space( --state \S+)? local run", line):
            continue
        parts = line.split()
        pid = int(parts[0])
        cmd = " ".join(parts[6:])
        if cmd.startswith("caffeinate"):
            continue
        log = None
        try:
            lo = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "1", "-Fn"],
                                capture_output=True, text=True, timeout=5).stdout
            for l in lo.splitlines():
                if l.startswith("n"):
                    log = l[1:]
        except Exception:
            pass
        # Process discovery must stay within this workspace's recorded log directory.
        log = owned_logs.get(log, log)
        if not log or not Path(log).absolute().is_relative_to(RUNLOGS.absolute()):
            continue
        m = re.search(r"(?:harness|\.launch-staging/[^/ ]+)/([\w.-]+)", cmd)
        procs.append({"pid": pid, "log": log, "run_id": run_id_from_log(log) if log else None,
                      "harness": m.group(1) if m else None, "cmd": cmd})
    return procs


def run_id_from_log(log):
    try:
        st = os.stat(log)
    except OSError:
        return None
    cached = _runlog_map.get(log)
    if cached and cached[0] == st.st_mtime and cached[1]:
        return cached[1]
    rid = None
    try:
        with open(log, errors="ignore") as f:
            m = re.search(r"local-[0-9a-f]{16}", f.read(20000))
            rid = m.group(0) if m else None
    except OSError:
        pass
    _runlog_map[log] = (st.st_mtime, rid)
    return rid


def group_map():
    return cached("groups", 15, _group_map)


def _group_map():
    """run id -> (group, log path) from runlogs/**.log."""
    out = {}
    for log in glob.glob(str(RUNLOGS / "**/*.log"), recursive=True):
        rel = os.path.relpath(log, RUNLOGS)
        if "orchestrator" in rel or rel.startswith("review") or "launchfail" in rel:
            continue
        rid = run_id_from_log(log)
        if not rid:
            continue
        grp = rel.split(os.sep)[0] if os.sep in rel else "misc"
        out[rid] = (grp, log)
    return out


# ---------------------------------------------------------------- run records

def parse_events(rid):
    path = run_dir(rid) / f"dungeness/runs/projects/catalyst/{rid}/usage/events.jsonl"
    try:
        st = path.stat()
    except OSError:
        return {"curve": [], "spend": 0.0, "evals": 0, "invalid": 0, "requests": 0}
    c = _cache.get(str(path))
    if c and c[0] == st.st_size and c[1] == st.st_mtime:
        return c[2]
    cum, curve, invalid, requests, t0 = 0.0, [], 0, 0, None
    with open(path, errors="ignore") as f:
        for line in f:
            try:
                e = json.loads(line)
            except Exception:
                continue
            ts = e.get("observed_at")
            if t0 is None and ts:
                t0 = iso(ts.replace("Z", "+00:00"))
            k = e.get("kind")
            if k == "model.accounting":
                cum += (e.get("data") or {}).get("normalized_usd") or 0
                requests += 1
            elif k == "evaluation.completed":
                d = e.get("data") or {}
                if d.get("status") == "ok" and isinstance(d.get("score"), (int, float)):
                    t = (iso(ts.replace("Z", "+00:00")) - t0).total_seconds() if ts and t0 else None
                    curve.append({"score": d["score"], "usd": round(cum, 4), "t": t,
                                  "metrics": evaluation_metrics(d)})
                else:
                    invalid += 1
    res = {"curve": curve, "spend": round(cum, 4), "evals": len(curve), "invalid": invalid, "requests": requests}
    _cache[str(path)] = (st.st_size, st.st_mtime, res)
    return res


def run_records():
    groups = group_map()
    live = {p["run_id"]: p for p in live_processes() if p["run_id"]}
    runs = []
    for rj in sorted(p for base in LOCALS for p in base.glob("local-*/run.json")):
        r = read_json(rj, None)
        if not r or r.get("status") == "prepared":  # prepare-only dry runs
            continue
        rid = r["id"]
        ev = parse_events(rid)
        e = r.get("evaluation") or {}
        model = e.get("model") or {}
        created, finished = iso(r.get("created_at")), iso(r.get("finished_at"))
        status = r.get("status")
        if status == "running" and rid not in live:
            status = "interrupted"
        dur = ((finished or now()) - created).total_seconds() if created else None
        best = min((p["score"] for p in ev["curve"]), default=None)
        fv = r.get("final_verification") or {}
        grp, log = groups.get(rid, ("unlabeled", None))
        if grp in ("misc", "unlabeled"):
            grp = "one-off: " + ((r.get("harness") or {}).get("id") or "?")
        runs.append({
            "id": rid, "group": grp, "log": log, "status": status, "live": rid in live,
            "pid": live[rid]["pid"] if rid in live else None,
            "harness": (r.get("harness") or {}).get("id"),
            "harness_version": ((r.get("harness") or {}).get("version") or "")[:12],
            "problem_id": (r.get("problem") or {}).get("id"),
            "problem_release": (r.get("problem_identity") or {}).get("release"),
            "runtime_name": "Dungeness",
            "runtime_version": r.get("dungeness_commit"),
            "model": "+".join(m.get("name", "?").replace("claude-", "") for m in e["models"]) if e.get("models") else model.get("name"),
            "effort": "/".join(str(m.get("reasoning_effort")) for m in e["models"]) if e.get("models") else model.get("reasoning_effort"),
            "budget": e.get("max_model_credits"), "max_seconds": (e.get("limits") or {}).get("max_seconds"),
            "created": r.get("created_at"), "finished": r.get("finished_at"), "duration_s": dur,
            "spend": ((r.get("usage") or {}).get("normalized_usd")) or ev["spend"],
            "requests": ev["requests"], "evals": ev["evals"], "invalid": ev["invalid"],
            "first": ev["curve"][0]["score"] if ev["curve"] else None, "best": best,
            "final": fv.get("score") if fv.get("status") == "valid" else None,
            "final_status": fv.get("status"), "curve": ev["curve"],
        })
        rec = runs[-1]
        # Pausability comes from the harness snapshot this run was built from, not today's source.
        snap = read_json(rj.parent / "inputs/harness/pause.json", None)
        try:
            reserve = float(snap.get("reserve_seconds", 0)) if isinstance(snap, dict) else 0.0
        except (TypeError, ValueError):
            reserve = 0.0
        rec["pausable"] = bool(reserve) and (rj.parent / "inputs/harness/pause.py").exists()
        if reserve and rec["max_seconds"] and rec["max_seconds"] > reserve:
            rec["active_limit"] = rec["max_seconds"] - reserve
        if reserve and rec["live"]:
            st = pause_status(rid)
            rec["pause"] = st
            if st and st.get("deadline"):
                at = st.get("since") or time.time()
                active_left = max(0.0, st["deadline"] - at)
                limits = []
                tok = staged_token_expiry(log)
                if tok:
                    limits.append(tok - active_left - 300)
                if created and rec["max_seconds"]:
                    limits.append(created.timestamp() + rec["max_seconds"] - active_left - 120)
                rec["resume_by"] = min(limits) if limits else None
                rec["active_left"] = active_left
    return runs


def harnesses():
    out = []
    for hj in sorted((WS / "harness").glob("*/harness.json")):
        h = read_json(hj, {})
        d = hj.parent
        test = (d / "stress.json").exists() or "stress" in d.name.lower() or "stress" in (h.get("title") or "").lower()
        ens = ensemble_models(d.name)
        out.append({"name": d.name, "title": h.get("title") or d.name, "test_variant": test,
                    "created_at": getattr(d.stat(), "st_birthtime", None),
                    "pause_reserve": pause_reserve(d.name),
                    "roles": harness_roles(d.name), "defaults": harness_defaults(d.name),
                    "ensemble": [f"{m.get('name')} ({m.get('reasoning_effort')})" for m in ens] if ens else None})
    return out


# ---------------------------------------------------------------- launching

def slug(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", s or "dashboard").strip("-")[:60] or "dashboard"


def next_log(group):
    d = RUNLOGS / group
    d.mkdir(parents=True, exist_ok=True)
    nums = [int(m.group(1)) for p in d.glob("run-*.log") if (m := re.match(r"run-(\d+)\.log$", p.name))]
    return d / f"run-{(max(nums) + 1) if nums else 1:02d}.log"


_launched = {}  # queue id -> (Popen, start time)


def launch(item):
    log = next_log(item["group"])
    # Pausable harnesses get a runtime limit of active time + pause allowance; they enforce the active
    # time themselves and extend it by paused time.
    runtime_s = int(item["max_seconds"] + pause_reserve(item["harness"]))
    acc = SCRATCH / f"claude-access-dash-{item['id']}.json"
    stage_token(acc)
    env = dict(os.environ)
    env["PATH"] = subprocess.run(["uv", "tool", "dir", "--bin"], capture_output=True, text=True).stdout.strip() + ":" + env["PATH"]
    models = item.get("models") or [{"name": DEFAULT_MODEL, "effort": item.get("effort", "high")}]
    legacy = (len(model_list(models)) == 1 and models[0]["name"] == DEFAULT_MODEL
              and not (WS / "harness" / item["harness"] / "evaluation.json").exists())
    if not legacy:
        # Chosen models go into a staged copy's evaluation.json; newer client (prices all subscription
        # models), --local-only because the public evaluator may not advertise every mapping yet.
        item["models"] = models
        package = stage_harness(item)
        cmd = ["caffeinate", "-dimsu", str(NEW_CLIENT), "--state", str(NEW_STATE), "local", "run",
               str(package), "--problem-release", "v1", "--local-only",
               "--budget", str(item["budget"]), "--no-token-limit",
               "--max-seconds", str(runtime_s), "--provider-access-file", str(acc)]
    else:
        cmd = ["caffeinate", "-dimsu", "openrsi-space", "local", "run", f"harness/{item['harness']}",
               "--problem-release", "v1", "--provider", "claude-subscription", "--model", "claude-opus-5-5",
               "--reasoning-effort", models[0]["effort"], "--budget", str(item["budget"]), "--no-token-limit",
               "--max-seconds", str(runtime_s), "--provider-access-file", str(acc)]
    directory = STATE / "jobs" / item["id"]
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    log.symlink_to((directory / "output.log").resolve())
    p = jobs.start(directory, cmd, WS, env={"PATH": env["PATH"]})
    _launched[item["id"]] = (p, time.time())
    item.update(state="launched", log=str(log), launched_at=now().isoformat(), pid=p.pid)


def scheduler_tick():
    with lock:
        q, s = queue(), settings()
        for item in q:
            if item.get("state") not in ("starting", "launched", "unknown"):
                continue
            directory = STATE / "jobs" / item["id"]
            outcome = jobs.read(directory / "outcome.json", {})
            tracked = _launched.get(item["id"])
            if tracked and tracked[0].poll() is not None:
                del _launched[item["id"]]
                tracked = None
            if outcome.get("state") in ("done", "failed"):
                item.pop("error", None)
                item.update({k: v for k, v in outcome.items() if k != "pid"})
            elif tracked or jobs.active(directory):
                item.pop("error", None)
                item["state"] = "launched"
            else:
                item.update(state="unknown", error="No saved outcome; inspect the retained run before retrying.")
            if item["state"] in ("failed", "unknown"):
                s.update(paused=True, pause_reason=f"{item['group']}: {item.get('error') or 'client failed; see its log'}")
        pending = [i for i in q if i.get("state") == "queued"]
        if LOCAL_ENABLED and pending and not s["paused"]:
            # Count workers as well as discovered clients (including their preparation phase).
            active = max(len(live_processes(fresh=True)), sum(i.get("state") == "launched" for i in q))
            tok = token_minutes()
            if active < s["max_concurrent"] and tok is not None and tok >= token_required(q):
                item = pending[0]
                item["state"] = "starting"
                # Commit before spawning: a crash here must not silently relaunch a job.
                write_json(QUEUE_FILE, q)
                try:
                    launch(item)
                except Exception as error:
                    item.update(state="failed", error=str(error), finished_at=now().isoformat())
                    s.update(paused=True, pause_reason=f"{item['group']}: launch failed; {error}")
        write_json(QUEUE_FILE, q)
        write_json(SETTINGS_FILE, s)


def scheduler():
    while True:
        try:
            with lock:
                try:
                    runtime_update.activate()
                    runtime_setup.check()
                except (OSError, ValueError) as error:
                    jobs.write(runtime_update.directory / "progress.json",
                               {"state": "failed", "error": str(error)})
            scheduler_tick()
        except Exception as ex:  # keep the scheduler alive
            print("scheduler error:", ex, flush=True)
        time.sleep(5)


def stop_run(pid):
    procs = {p["pid"]: p for p in live_processes(fresh=True)}
    if pid not in procs:
        return False, "no live openrsi-space run with that pid"
    process = procs[pid]
    rid = process.get("run_id")
    if not rid or not (run_dir(rid) / "run.json").is_file():
        return False, "no recorded run in this workspace for that pid"
    os.kill(pid, signal.SIGINT)  # client handles Ctrl-C and stops its containers (INT -> TERM -> KILL)
    return True, "stop signal sent; the run shuts down its containers over the next minute"


def tail(path, n=200):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 200_000))
            lines = f.read().decode(errors="replace").splitlines()
        return "\n".join(lines[-n:])
    except OSError as e:
        return f"(cannot read {path}: {e})"


def agent_log(rid):
    hits = glob.glob(str(run_dir(rid) / f"dungeness/runs/projects/catalyst/{rid}/harbor/*/task__*/agent/harness-output-*.txt"))
    return max(hits, key=os.path.getmtime) if hits else None


# ---------------------------------------------------------------- http

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' https://avatars.githubusercontent.com; "
                         "frame-ancestors 'none'; base-uri 'none'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host:
            self.send(403, {"error": "Use the dashboard's 127.0.0.1 URL."})
            return False
        origin = self.headers.get("Origin")
        if (origin is not None and origin != "http://" + host) or self.headers.get("Sec-Fetch-Site") == "cross-site":
            self.send(403, {"error": "Foreign browser origin rejected."})
            return False
        if self.path.startswith("/api/"):
            supplied = self.headers.get("Authorization", "")
            expected = "Bearer " + self.server.api_token
            if not secrets.compare_digest(supplied.encode(), expected.encode()):
                self.send(401, {"error": "Open the access link printed by the dashboard server."})
                return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        if self.path in ("/", "/index.html"):
            page = (DASH / "index.html").read_text().replace(
                "__DASHBOARD_TOKEN__", html.escape(self.server.api_token, quote=True), 1)
            for name in YUKON_FONTS:
                if (WS / "fonts" / name).is_file():
                    page = page.replace(f"/* {name} */", f'url("/fonts/{name}") format("woff2"),', 1)
            return self.send(200, page.encode(), "text/html; charset=utf-8")
        name = self.path.removeprefix("/fonts/")
        if self.path.startswith("/fonts/") and name in YUKON_FONTS:
            try:
                font = (WS / "fonts" / name).read_bytes()
            except OSError:
                return self.send(404, {"error": "Font unavailable."})
            return self.send(200, font, "font/woff2")
        if self.path == "/api/state":
            with lock:
                runs = run_records() if LOCAL_ENABLED else []
                return self.send(200, {"now": now().isoformat(), "runs": runs, "queue": queue(),
                                       "storage": storage_paths(),
                                       "yukon": yukon_login.status(),
                                       "bootstrap": bootstrap.status(),
                                       "local_enabled": LOCAL_ENABLED, "registered_harnesses": registry.snapshot(),
                                       "problem_projects": problem_registry.snapshot(),
                                       "settings": settings(), "harnesses": harnesses() if LOCAL_ENABLED else [],
                                       "token_minutes": token_minutes() if LOCAL_ENABLED else None,
                                       "token_required": token_required(), "models": model_choices() if LOCAL_ENABLED else [],
                                       "docker_networks": docker_networks() if LOCAL_ENABLED else None,
                                       "docker_network_ceiling": DOCKER_NETWORK_CEILING,
                                       "active": len(live_processes()) if LOCAL_ENABLED else 0, "efforts": EFFORTS})
        if self.path == "/api/mac/state":
            with lock:
                state = mac.state()
                if not state.get("configured"):
                    state.update(problems=bootstrap.problems(), profiles=mac.profiles(), jobs=[], runs=[])
                state["runs"] = state.get("runs", []) + workspace_runs.records()
                state["jobs"] = state.get("jobs", []) + workspace_runs.catalog_jobs()
                state["attested_models"] = state.get("models", [])
                state["models"] = MODEL_CHOICES
                state["local_ready"] = True
                catalog = jobs.read(bootstrap.target / "catalog-packages.json", {})
                if isinstance(catalog, dict) and "packages" in catalog:
                    from workspace_bootstrap import document
                    try:
                        state["problems"] = [
                            {**{k: value[k] for k in ("id", "release", "title", "description", "authoring")
                                if k in value}, "snapshot": snapshot, "compatible": True,
                             "downloaded": bootstrap.downloaded(envelope)}
                            for envelope in catalog["packages"] for snapshot, value in [document(envelope)]]
                    except (ValueError, KeyError, TypeError):
                        state["problem_error"] = "Problem catalog is invalid. Sync to reload it."
                        state["problems"] = []
                state["problems"] = with_guides(state.get("problems", []))
                return self.send(200, state)
        if self.path.startswith("/api/workspace/log?"):
            try:
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                return self.send(200, workspace_runs.log(query.get("id", [None])[0]))
            except (OSError, ValueError) as error:
                return self.send(400, {"error": str(error)})
        if self.path.startswith("/api/mac/submission?"):
            try:
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                with lock:
                    return self.send(200, mac.submission(query.get("id", [None])[0]))
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                return self.send(400, {"error": str(error)})
        if self.path == "/api/mac/checks":
            if not checks_lock.acquire(blocking=False):
                return self.send(429, {"error": "A Mac check is already running. Try again shortly."})
            try:
                return self.send(200, check_mac(mac))
            finally:
                checks_lock.release()
        if self.path == "/api/mac/runtime":
            return self.send(200, runtime_download.status())
        if self.path == "/api/mac/runtime-update":
            try:
                return self.send(200, {**runtime_update.status(), **runtime_setup.status()})
            except (ValueError, OSError) as error:
                return self.send(400, {"error": str(error)})
        if self.path == "/api/harnesses":
            with lock:
                catalog = registry.snapshot()
                return self.send(500 if catalog.get("error") else 200, catalog)
        if self.path == "/api/problem-projects":
            try:
                with lock:
                    return self.send(200, problem_registry.snapshot())
            except (OSError, ValueError) as error:
                return self.send(400, {"error": str(error)})
        if self.path.startswith("/api/problem-project-log?"):
            try:
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                with lock:
                    return self.send(200, problem_registry.detail(query.get("project_id", [None])[0],
                                                                  query.get("record_id", [None])[0]))
            except (OSError, ValueError) as error:
                return self.send(400, {"error": str(error)})
        m = re.match(r"^/api/log\?(run|queue)=([\w-]+)(?:&kind=(agent|client))?$", self.path)
        if m:
            kind = m.group(3) or "agent"
            path = None
            if m.group(1) == "run":
                rid = m.group(2)
                if kind == "agent":
                    path = agent_log(rid)
                if not path:
                    path = group_map().get(rid, (None, None))[1]
            else:
                path = next((i.get("log") for i in queue() if i["id"] == m.group(2)), None)
            return self.send(200, {"path": path, "text": tail(path) if path else "(no log yet)"})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        if not self.authorized():
            return
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            return self.send(415, {"error": "Content-Type must be application/json."})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= 64 * 1024 or self.headers.get("Transfer-Encoding"):
                return self.send(413, {"error": "Body must be at most 64 KiB."})
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError()
        except Exception:
            return self.send(400, {"error": "bad json"})
        try:
            self.post(body)
        except (ValueError, TypeError, OSError, subprocess.SubprocessError) as error:
            self.send(400, {"error": str(error)})

    def post(self, body):
        with lock:
            if self.path == "/api/problem-projects":
                project, created = problem_registry.register(body)
                return self.send(201 if created else 200, {"project_id": project["id"], "project": project,
                    "dashboard_url": f"http://127.0.0.1:{self.server.server_port}/#local-drafts"})
            if self.path == "/api/problem-project-import":
                return self.send(200, problem_registry.import_handoff(body))
            if self.path == "/api/problem-project-checks":
                return self.send(200, problem_registry.record_check(body))
            if self.path == "/api/problem-project-check":
                return self.send(202, problem_registry.start(body))
            if self.path == "/api/problem-project-run":
                return self.send(202, problem_registry.start(body, "run"))
            if self.path == "/api/workspace/folder":
                if set(body) - {"path"}:
                    raise ValueError("Show workspace accepts only an optional development folder path.")
                folder = WS
                if body:
                    folder = Path(body["path"]).resolve(strict=True)
                    folder.relative_to((WS / "harness-dev").resolve())
                    if not folder.is_dir():
                        raise ValueError("Select a harness development folder.")
                if sys.platform != "darwin":
                    raise ValueError("Finder is available on macOS. Use Copy folder path in your coding app.")
                if not WS.is_dir():
                    raise ValueError("The local workspace is not ready yet.")
                subprocess.run(["open", "-R", str(folder)], check=True, timeout=10)
                return self.send(200, {"ok": True})
            if self.path == "/api/harness-workspaces":
                from harness_registry import prepare_workspace
                return self.send(200, prepare_workspace(WS, body))
            if self.path in ("/api/yukon/login", "/api/yukon/disconnect"):
                if body:
                    raise ValueError("Yukon sign-in actions take an empty request.")
                if any(r["active"] or (r["state"] == "unknown" and not r["reviewed"]) for r in mac.job_records()):
                    raise ValueError("Wait for the current Mac operation before changing accounts.")
                return self.send(202 if self.path.endswith("/login") else 200,
                                 yukon_login.start() if self.path.endswith("/login") else yukon_login.disconnect())
            if self.path == "/api/bootstrap":
                if body:
                    raise ValueError("Starter setup takes an empty request.")
                return self.send(202, bootstrap.start())
            if self.path == "/api/mac/runtime-update":
                if set(body) - {"directory"}:
                    raise ValueError("Runtime update accepts only an optional downloaded directory.")
                if runtime_setup.status()["check"]["active"]:
                    raise ValueError("Wait for the update check to finish.")
                if runtime_download.status()["active"]:
                    raise ValueError("Wait for the component download to finish.")
                if runtime_setup.paths.status()["active"]:
                    raise ValueError("Wait for the location check to finish.")
                return self.send(202, runtime_update.start(body.get("directory")))
            if self.path == "/api/mac/components":
                update = runtime_update.status()
                if mac.config_file.exists() and (update["active"] or update["state"] == "ready"
                                                 or runtime_setup.status()["check"]["active"]):
                    raise ValueError("Wait for the runtime update or check to finish.")
                if mac.config_file.exists() and runtime_download.status()["active"]:
                    raise ValueError("Wait for the component download to finish.")
                runtime_setup.paths.start(body)
                return self.send(202, {**runtime_update.status(), **runtime_setup.status()})
            if self.path == "/api/mac/runtime-check":
                if body:
                    raise ValueError("Update checks take no options.")
                runtime_setup.check(force=True)
                return self.send(202, {**runtime_update.status(), **runtime_setup.status()})
            if self.path == "/api/mac/runtime-folder":
                if body:
                    raise ValueError("Open folder takes no options.")
                downloaded = runtime_download.status()
                folder = runtime_setup.status().get("assets") or downloaded.get("assets") or downloaded["directory"]
                if not Path(folder).is_dir():
                    raise ValueError("Download the runtime first.")
                subprocess.run(["open", folder], check=True, timeout=10)
                return self.send(200, {"ok": True})
            if self.path == "/api/mac/runtime":
                if body:
                    raise ValueError("Runtime download takes no options.")
                if runtime_setup.paths.status()["active"]:
                    raise ValueError("Wait for the location check to finish.")
                update = runtime_update.status()
                if update["active"] or update["state"] == "ready":
                    raise ValueError("Wait for the runtime update to finish.")
                return self.send(202, runtime_download.start())
            if self.path == "/api/harnesses":
                harness, created = registry.register(body)
                return self.send(201 if created else 200, {
                    "harness_id": harness["id"], "harness": harness, "created": created,
                    "registered_version": next(v for v in harness["versions"]
                                               if v["path"] == str(Path(body["path"]).resolve())),
                    "dashboard_url": f"http://127.0.0.1:{self.server.server_port}/#harness-{harness['id']}"})
            if self.path == "/api/workspace/launch":
                return self.send(202, workspace_runs.start(body))
            if self.path in ("/api/mac/sync", "/api/mac/pull"):
                return self.send(202, workspace_runs.start_catalog(self.path.rsplit("/", 1)[1], body))
            if self.path in ("/api/mac/launch", "/api/mac/submit"):
                if runtime_setup.paths.status()["active"]:
                    raise ValueError("Wait for the component locations to finish saving.")
                operation = self.path.rsplit("/", 1)[1]
                return self.send(202, mac.start("run" if operation == "launch" else operation, body))
            if self.path == "/api/mac/cancel":
                if workspace_runs.contains(body.get("id")):
                    workspace_runs.cancel(body["id"])
                else:
                    mac.cancel(body.get("id"))
                return self.send(200, {"ok": True, "message": "Cancellation requested."})
            if self.path == "/api/mac/review":
                mac.review(body.get("id"))
                return self.send(200, {"ok": True})
            if not LOCAL_ENABLED and self.path in ("/api/launch", "/api/pause", "/api/pause_all", "/api/stop"):
                return self.send(400, {"error": "Local Docker controls are disabled in Mac-only mode."})
            if self.path == "/api/launch":
                request_id = body.get("request_id")
                if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id):
                    return self.send(400, {"error": "Supply a stable request_id (1–80 letters, digits, underscores or hyphens)."})
                previous = [i for i in queue() if i.get("request_id") == request_id]
                if previous:
                    if previous[0].get("request_body") != body:
                        return self.send(409, {"error": "request_id already used for different settings."})
                    return self.send(200, {"ok": True, "queued": len(previous), "ids": [i["id"] for i in previous]})
                hs = {h["name"] for h in harnesses()}
                try:
                    h = body["harness"]; budget = float(body["budget"]); minutes = float(body["minutes"])
                    effort = body.get("effort", "high"); count = int(body.get("count", 1))
                except (KeyError, ValueError, TypeError):
                    return self.send(400, {"error": "harness, budget, minutes required"})
                if h not in hs or effort not in EFFORTS or not (0.5 <= budget <= 200) \
                        or not (5 <= minutes <= 24 * 60) or not (1 <= count <= 24):
                    return self.send(400, {"error": "out of range (budget 0.5-200, minutes 5-1440, count 1-24)"})
                roles = harness_roles(h)
                models = body.get("models")
                if not isinstance(models, list) or not models:
                    models = [{"name": d["name"], "effort": effort} for d in harness_defaults(h)]
                choices = model_choices()
                if len(models) != len(roles) or any(not isinstance(m, dict) or m.get("name") not in choices
                                                    or m.get("effort") not in EFFORTS for m in models):
                    return self.send(400, {"error": f"choose a priced model and an effort for each role ({', '.join(roles)})"})
                models = [{"name": m["name"], "effort": m["effort"]} for m in models]
                for i, m in enumerate(models):
                    for n in models[:i]:
                        if n["name"] == m["name"] and n["effort"] != m["effort"]:
                            return self.send(400, {"error": "the same model in two roles must use the same effort "
                                                            "(the platform fixes one effort per model)"})
                q = queue()
                grp = slug(body.get("group") or f"dash-{h}")
                items = []
                for _ in range(count):
                    items.append({"id": uuid.uuid4().hex[:10], "request_id": request_id, "request_body": body,
                              "harness": h, "budget": budget,
                              "max_seconds": int(minutes * 60), "group": grp, "models": models,
                              "effort": " · ".join(f"{m['name'].replace('claude-', '')}/{m['effort']}" for m in models),
                              "state": "queued", "queued_at": now().isoformat()})
                q = items + q if body.get("front") else q + items
                write_json(QUEUE_FILE, q)
                return self.send(200, {"ok": True, "queued": count, "ids": [i["id"] for i in items]})
            if self.path == "/api/cancel":
                q = queue()
                for i in q:
                    if i["id"] == body.get("id") and i.get("state") == "queued":
                        i["state"] = "cancelled"
                write_json(QUEUE_FILE, q)
                return self.send(200, {"ok": True})
            if self.path == "/api/move":
                q = queue()
                pending = [i for i in q if i.get("state") == "queued"]
                ids = [i["id"] for i in pending]
                qid, to = body.get("id"), body.get("to")
                if qid not in ids or not (to in ("up", "down", "top", "bottom") or (isinstance(to, int) and not isinstance(to, bool))):
                    return self.send(400, {"error": "unknown queued item or direction"})
                k = ids.index(qid)
                item = pending.pop(k)
                if isinstance(to, int):  # absolute position (0 = next to start), from drag-and-drop
                    k = max(0, min(len(pending), to))
                else:
                    k = {"up": max(0, k - 1), "down": min(len(pending), k + 1), "top": 0, "bottom": len(pending)}[to]
                pending.insert(k, item)
                others = [i for i in q if i.get("state") != "queued"]
                write_json(QUEUE_FILE, others + pending)  # non-queued history first, then queued in run order
                return self.send(200, {"ok": True})
            if self.path == "/api/clear_failures":
                q = queue()
                n = 0
                for i in q:
                    if i.get("state") in ("failed", "unknown"):
                        i["state"] += "-reviewed"  # preserve the outcome; allow explicit queue resumption
                        n += 1
                write_json(QUEUE_FILE, q)
                return self.send(200, {"ok": True, "cleared": n})
            if self.path == "/api/pause":
                ok, msg = set_pause(str(body.get("id", "")), body.get("action"))
                return self.send(200 if ok else 400, {"ok": ok, "message": msg})
            if self.path == "/api/pause_all":
                action = body.get("action")
                if action not in ("pause", "run"):
                    return self.send(400, {"error": "action must be pause or run"})
                done = []
                for r in run_records():
                    if r["live"] and r.get("pausable"):
                        ok, _ = set_pause(r["id"], action)
                        done.append({"id": r["id"], "ok": ok})
                s = settings()
                if action == "pause":
                    s["paused"] = True
                    s["pause_reason"] = "runs paused by operator (resume them to restart the queue)"
                elif s.get("pause_reason", "").startswith("runs paused by operator"):
                    s["paused"] = False
                    s.pop("pause_reason", None)
                write_json(SETTINGS_FILE, s)
                return self.send(200, {"ok": True, "runs": done})
            if self.path == "/api/stop":
                ok, msg = stop_run(int(body.get("pid", 0)))
                return self.send(200 if ok else 400, {"ok": ok, "message": msg})
            if self.path == "/api/settings":
                s = settings()
                if "max_concurrent" in body:
                    s["max_concurrent"] = max(1, min(4, int(body["max_concurrent"])))
                if "paused" in body:
                    if not isinstance(body["paused"], bool):
                        return self.send(400, {"error": "paused must be a JSON boolean."})
                    s["paused"] = body["paused"]
                    if not s["paused"]:
                        s.pop("pause_reason", None)
                write_json(SETTINGS_FILE, s)
                return self.send(200, {"ok": True, "settings": s})
        self.send(404, {"error": "not found"})


def main():
    global LOCAL_ENABLED
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--mac-only", action="store_true", help="Disable Docker/Claude controls and Keychain access.")
    ap.add_argument("--open", action="store_true", help="Open the authenticated dashboard in your browser.")
    ap.add_argument("--background", action="store_true",
                    help="Keep the manager running after the terminal closes; save output in dashboard-state/server.log.")
    ap.add_argument("--problem-tools", type=Path,
                    help="openrsi-problems checkout providing script/problem.py for local draft checks.")
    ap.add_argument("--no-runtime-setup", action="store_true",
                    help="Skip automatic first-launch VM preparation.")
    a = ap.parse_args()
    if a.problem_tools:
        problem_registry.tools = a.problem_tools.expanduser().resolve(strict=True)
        workspace_runs.tools = problem_registry.tools
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        ap.error("Runtime signature verification requires openrsi-space[mac]. "
                 "From the repository, run: uv run --extra mac python tools/local-dashboard/server.py")
    LOCAL_ENABLED = not a.mac_only
    WS.mkdir(parents=True, exist_ok=True)
    if a.background:
        STATE.mkdir(parents=True, exist_ok=True)
        log_path = STATE / "server.log"
        arguments = [v for v in sys.argv[1:] if v != "--background"]
        with open(log_path, "ab", opener=lambda p, flags: os.open(p, flags, 0o600)) as log:
            child = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), *arguments],
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            info = jobs.read(STATE / "server-info.json", {})
            if info.get("pid") == child.pid and child.poll() is None:
                print(f"Local dashboard: {info['url']}\nLog: {log_path}", flush=True)
                return
            if child.poll() is not None:
                raise SystemExit(f"Manager did not start. Read {log_path}; another manager may already own this workspace or port.")
            time.sleep(.1)
        raise SystemExit(f"Manager startup is still pending. Inspect {log_path} before retrying.")
    # One owner per workspace/state even when different ports are requested.
    with open(WS / ".dashboard.lock", "w") as workspace_lease, open(STATE / "server.lock", "w") as state_lease:
        try:
            for lease in (workspace_lease, state_lease):
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("A dashboard already manages this workspace or state.")
        os.environ["OPENRSI_DASH_ACCESS_DIR"] = str(SCRATCH)
        with ThreadingHTTPServer(("127.0.0.1", a.port), H) as server:
            token_path = STATE / "api-token"
            token = secrets.token_urlsafe(32)
            with open(token_path, "w", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
                os.chmod(token_path, 0o600)
                stream.write(token)
            server.api_token = token
            url = f"http://127.0.0.1:{server.server_port}/"
            jobs.write(STATE / "server-info.json", {"pid": os.getpid(), "url": url, "started_at": time.time(),
                                                   "checkout": str(DASH.parents[1])})
            bootstrap.start()
            if not a.no_runtime_setup and mac.config_file.exists():
                runtime_download.prepare_default(mac)
            threading.Thread(target=scheduler, daemon=True).start()
            print(f"Local dashboard: {url}", flush=True)
            if a.open:
                import webbrowser
                webbrowser.open(url)
            server.serve_forever()


if __name__ == "__main__":
    main()
