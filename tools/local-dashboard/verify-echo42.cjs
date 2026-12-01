const assert = require("node:assert/strict");
const { execFile, spawn } = require("node:child_process");
const { createHash } = require("node:crypto");
const { once } = require("node:events");
const { closeSync, constants, createReadStream, openSync } = require("node:fs");
const { copyFile, mkdir, mkdtemp, readFile, readdir, realpath, rm, stat, writeFile } = require("node:fs/promises");
const { homedir } = require("node:os");
const { join, resolve, sep } = require("node:path");
const { test } = require("node:test");
const { setTimeout: pause } = require("node:timers/promises");
const { promisify } = require("node:util");
const { launchBrowser, withGuardedPage } = require("./verify-browser.cjs");

const run = promisify(execFile);
const repo = resolve(__dirname, "../..");
const launch = "/api/workspace/launch";
const macState = "/api/mac/state";
const terminal = ["completed", "failed", "cancelled"];
const acceptLaunch = "The manager must accept the launch before waiting for runs";
const interrupted = new AbortController();
const stateDir = workspace => join(workspace, "dashboard-state");
const runDir = workspace => join(stateDir(workspace), "workspace-runs");
const ids = runs => runs.map(run => run.id).sort();

async function readJson(path) {
  return JSON.parse(await readFile(path, "utf8").catch(error => {
    if (error.code === "ENOENT") return "null";
    throw error;
  }));
}

async function until(description, read, timeout = 180_000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    interrupted.signal.throwIfAborted();
    const result = await read();
    if (result) return result;
    await pause(300, undefined, { signal: interrupted.signal });
  }
  throw new Error(`Timed out waiting for ${description}`);
}

async function seedProblems(cache, workspace) {
  const { packages } = await readJson(join(__dirname, "starter-problems.json"));
  // Settle both copies before removing the workspace on failure.
  const results = await Promise.allSettled(packages.map(async envelope => {
    const raw = Buffer.from(envelope.document, "base64");
    const snapshot = createHash("sha256").update(raw).digest("hex");
    const { title, archive } = JSON.parse(raw);
    try {
      const source = join(cache, snapshot);
      assert.deepEqual(await readJson(join(source, "download.json")), envelope, "signed metadata differs");
      const destination = join(workspace, "problems", snapshot);
      await mkdir(destination, { recursive: true });
      const packageFile = join(destination, "package.tar");
      await copyFile(join(source, "package.tar"), packageFile, constants.COPYFILE_FICLONE);
      assert.equal((await stat(packageFile)).size, archive.bytes, "archive size differs");
      const digest = createHash("sha256");
      for await (const chunk of createReadStream(packageFile)) digest.update(chunk);
      assert.equal(digest.digest("hex"), archive.sha256, "archive digest differs");
      await writeFile(join(destination, "download.json"), JSON.stringify(envelope));
    } catch (error) {
      throw new Error(`Invalid ${title} starter cache: ${error.message}`, { cause: error });
    }
  }));
  const failure = results.find(result => result.status === "rejected");
  if (failure) throw failure.reason;
}

async function stop(child, grace = 5000) {
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  const exited = once(child, "exit").then(() => true);
  child.kill("SIGTERM");
  if (await Promise.race([exited, pause(grace, false, { ref: false })])) return;
  child.kill("SIGKILL");
  assert.ok(await Promise.race([exited, pause(grace, false, { ref: false })]), "Disposable manager did not exit after SIGKILL");
}

async function waitForWorkers(state, python) {
  // A submitted worker can take time to acquire its lock. Require its outcome too.
  await run(python, ["-B", "-c", `
import re, sys, time
from pathlib import Path
import jobs

state = Path(sys.argv[1])
runs = [folder for folder in (state / "workspace-runs").glob("*/") if re.fullmatch(r"[a-f0-9]{32}", folder.name)]
checks = [state / "runtime-updates/check-job", *(folder / "job" for folder in runs)]
terminal = set(sys.argv[2:])

def pending(job):
    return jobs.active(job) or ((job / "job.json").is_file()
        and jobs.read(job / "outcome.json", {}).get("state") not in {"done", "failed"})

def incomplete(folder):
    return ((folder / "job/job.json").is_file()
            and jobs.read(folder / "run.json", {}).get("status") not in terminal)

deadline = time.monotonic() + 40
while any(pending(job) for job in checks) or any(incomplete(folder) for folder in runs):
    if time.monotonic() >= deadline:
        sys.exit("Timed out waiting for disposable run and runtime release workers.")
    time.sleep(.3)
`, state, ...terminal], { cwd: __dirname, timeout: 45_000 });
}

async function withSession(browser, { workspace, env, python, tools }, use) {
  const state = stateDir(workspace);
  const args = ["-B", "-u", join(__dirname, "server.py"), "--mac-only", "--no-runtime-setup", "--port", "0"];
  if (tools) args.push("--problem-tools", tools);
  let child, api, result;
  const failures = [];
  try {
    const log = openSync(join(workspace, "manager.log"), "a", 0o600);
    try {
      child = spawn(python, args, { cwd: repo, detached: true, stdio: ["ignore", log, log], env: {
        ...env, OPENRSI_WORKSPACE: workspace, OPENRSI_DASH_STATE: state, PYTHONPATH: join(repo, "src"),
        OPENRSI_MAC_CONFIG: join(state, "unused-mac-config.json"),
        OPENRSI_MAC_REQUESTS: join(workspace, "mac-requests"),
        OPENRSI_DASH_ACCESS_DIR: join(state, "access"),
      } });
      await once(child, "spawn");
    } finally {
      closeSync(log);
    }
    const info = await until("the disposable dashboard", async () => {
      if (child.exitCode !== null || child.signalCode !== null) throw new Error("Disposable manager exited. Read manager.log.");
      const info = await readJson(join(state, "server-info.json"));
      return info?.pid === child.pid && info;
    }, 20_000);
    const url = new URL(info.url);
    assert.equal(url.origin, `http://127.0.0.1:${url.port}`);
    assert.equal(resolve(info.checkout), repo);
    const token = (await readFile(join(state, "api-token"), "utf8")).trim();
    api = async (path, body) => {
      const response = await fetch(new URL(path, url), {
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
        method: body ? "POST" : "GET", body: JSON.stringify(body),
        redirect: "error", signal: AbortSignal.timeout(5000),
      });
      assert.ok(response.ok, `${path} returned ${response.status}`);
      return response.json();
    };
    await until("starter setup", async () => {
      const { bootstrap } = await api("/api/state");
      if (["failed", "skipped"].includes(bootstrap.state)) throw new Error(bootstrap.error || bootstrap.message);
      return bootstrap.state === "ready";
    }, 20_000);

    const writes = [];
    let dropNext = false, droppedStatus;
    function handle(route, request, path) {
      if (request.method() !== "POST" || path !== launch) return;
      const body = request.postDataJSON();
      if (body.run_mode !== "local" || body.profile !== "return-42" || body.problem !== "echo.42" ||
          body.release !== "v1" || body.model !== null || body.max_cost_microusd !== 0) return;
      writes.push(body);
      if (!dropNext) return route.continue();
      dropNext = false;
      return route.fetch({ maxRedirects: 0, maxRetries: 0 }).then(response => {
        droppedStatus = response.status();
        return route.abort();
      });
    }
    result = await withGuardedPage(browser, {
      url: new URL("#workspace", url).href, viewport: { width: 390, height: 844 }, handle,
    }, page => use({ page, api, writes, dropReply: () => {
      droppedStatus = undefined;
      dropNext = true;
      return until("the dropped launch response", () => droppedStatus, 5000);
    } }));
  } catch (error) {
    failures.push(error);
    if (api) {
      try {
        const { runs } = await api(macState);
        const cancellations = await Promise.allSettled(runs.filter(run => !terminal.includes(run.status))
          .map(({ id }) => api("/api/mac/cancel", { id })));
        failures.push(...cancellations.filter(item => item.status === "rejected").map(item => item.reason));
      } catch (cancelError) {
        failures.push(cancelError);
      }
    }
  } finally {
    // Stop the producer before checking for detached jobs, even when cancellation failed.
    await stop(child).catch(error => failures.push(error));
    await waitForWorkers(state, python).catch(error => failures.push(error));
  }
  if (failures.length > 1) throw new AggregateError(failures, "Docker verification and cleanup failed");
  if (failures.length) throw failures[0];
  return result;
}

async function clickLaunch(page, button) {
  const [response] = await Promise.all([
    page.waitForResponse(response =>
      new URL(response.url()).pathname === launch && response.request().method() === "POST"),
    button.click(),
  ]);
  assert.equal(response.status(), 202, acceptLaunch);
  const message = page.locator('#launchmsg[data-feedback="true"]');
  await message.waitFor({ state: "attached" });
  return { receipt: await response.json(), text: await message.innerText() };
}

function assertLaunch({ receipt, text }, repeat, state) {
  const job = receipt?.job;
  assert.ok(receipt?.ok === true && job?.state === state &&
    Array.isArray(job.run_ids) && job.run_ids.length === repeat &&
    job.run_ids.every(id => typeof id === "string" && /^[a-f0-9]{32}$/.test(id)) &&
    new Set(job.run_ids).size === repeat, "The launch receipt must include its state and distinct run IDs");
  const summary = repeat === 1 ? "Run status · " : `${repeat} runs · `;
  assert.ok(text === `Local run ${state}.` || text.startsWith(summary),
    "An accepted launch must show its run status");
  return job.run_ids.sort();
}

async function launchOffline({ page, api, writes, dropReply }, name, { repeat = 1, loseReply = false } = {}) {
  const before = writes.length;
  await page.locator("#offline-starter").click();
  assert.equal(writes.length, before, "Preparing the starter must leave the run idle");
  assert.equal(await page.locator("#macprofile").inputValue(), "return-42");
  assert.equal(await page.locator("#macproblem").inputValue(), JSON.stringify(["echo.42", "v1"]));
  assert.equal(await page.locator("#macmodel").inputValue(), "none");
  assert.equal(Number(await page.locator("#budget").inputValue()), 0);

  const advanced = page.locator("#launchoptions summary");
  await advanced.click();
  await page.locator("#runname").fill(name);
  if (repeat > 1) {
    await page.locator("#repeatcount").fill(String(repeat));
    await page.locator("#repeatgroup").fill(name);
  }
  await advanced.click();
  const start = page.getByRole("button", { name: "Run locally", exact: true });
  let observed;
  if (loseReply) {
    const [status] = await Promise.all([dropReply(), start.click()]);
    assert.equal(status, 202, acceptLaunch);
  } else {
    observed = await clickLaunch(page, start);
  }
  const readRuns = async () => (await api(macState)).runs.filter(run => run.run_name === name);
  const runs = await until(name, async () => {
    const runs = await readRuns();
    assert.ok(runs.length <= repeat, "Retry created unexpected attempts");
    return runs.length === repeat && runs.every(run => terminal.includes(run.status)) && runs;
  });
  if (loseReply) {
    observed = await clickLaunch(page, start);
    assert.ok(writes[before].request_id);
    assert.deepEqual(writes[before], writes[before + 1]);
  }
  // Keep the first receipt and message, then let the accepted work finish before asserting.
  const accepted = assertLaunch(observed, repeat, loseReply ? "saved" : "preparing");
  assert.deepEqual(accepted, ids(runs), "The launch receipt must identify the attempts that were saved");
  assert.equal(writes.length - before, loseReply ? 2 : 1);
  await page.reload();
  const saved = await readRuns();
  assert.deepEqual(ids(saved), ids(runs));
  for (const run of saved) {
    assert.equal(run.cleanup_error, undefined, "Saved runs must have no Docker cleanup error");
  }
  return saved;
}

function assertScore(run) {
  assert.equal(run.status, "completed", run.error || run.evaluation?.error || "Echo 42 must complete");
  assert.equal(run.research_evaluation?.best_score, 1, "The saved best score must be 1");
  assert.equal(run.evaluation?.score?.score, 1, "The signed Echo 42 evaluator must finish with score 1");
  assert.equal(run.score, run.evaluation.score.score, "The saved score must match the evaluation score");
  assert.equal(run.usage?.normalized_usd, 0);
  assert.equal(run.usage?.model_requests, 0);
  assert.equal(run.verification, "local");
  assert.equal(run.official, false);
}

async function details(page, run) {
  await page.locator(`#hist [data-row="${run.id}"] button[data-log]`).click();
  return page.locator("#run-detail").innerText();
}

async function dockerEndpoint(env) {
  env = { ...env };
  const hostOverride = env.DOCKER_CONTEXT ? undefined : env.DOCKER_HOST;
  delete env.DOCKER_HOST;
  const endpoint = hostOverride || JSON.parse((await run("docker", [
    "context", "inspect", "--format", "{{json .Endpoints.docker.Host}}",
  ], { env, timeout: 5000 })).stdout);
  assert.match(endpoint, /^unix:\/\/\//, "Use a local Unix-socket Docker engine");
  return endpoint;
}

async function dockerEnvironment() {
  const env = { ...process.env };
  const endpoint = await dockerEndpoint(env);
  delete env.DOCKER_CONTEXT;
  env.DOCKER_HOST = endpoint;
  const { stdout } = await run("docker", ["info", "--format", "{{.ServerVersion}}"], { env, timeout: 5000 });
  return { env, version: stdout.trim() };
}

async function assertDockerCleanup(workspace, env, { passed }) {
  const docker = async (...args) => (await run("docker", args, { env, timeout: 5000 })).stdout.trim();
  const containers = [];
  for (const row of (await docker("ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}}")).split("\n")) {
    if (!row) continue;
    const [id, name] = row.split(" ");
    if (["yukon-commons-beta", "yukon-commons-beta-mail"].includes(name)) continue;
    const mounts = await docker("inspect", "--type", "container", "--format", "{{json .Mounts}}", id)
      .then(JSON.parse).catch(error => {
        if (error.stderr?.includes("No such container")) return [];
        throw error;
      });
    for (const { Type, Source } of mounts ?? []) {
      if (Type !== "bind") continue;
      const source = await realpath(Source).catch(error => {
        if (["ENOENT", "ENOTDIR", "EACCES", "ELOOP"].includes(error.code)) return resolve(Source);
        throw error;
      });
      if (source === workspace || source.startsWith(workspace + sep)) {
        containers.push(id);
        break;
      }
    }
  }

  const files = await readdir(runDir(workspace), { recursive: true }).catch(error => {
    if (error.code === "ENOENT") return [];
    throw error;
  });
  const tags = new Set();
  const tagCounts = [];
  for (const file of files) {
    if (!/^[a-f0-9]{32}\/evidence\/logs\/\d+-harness-build\.log$/.test(file)) continue;
    const log = await readFile(join(runDir(workspace), file), "utf8");
    const matches = [...log.matchAll(/^(?:Successfully tagged |#\d+ naming to docker\.io\/library\/)(openrsi-local-[0-9a-f]{32}:latest)(?: [0-9.]+s)?(?: done)?$/gm)];
    tagCounts.push(new Set(matches.map(([, tag]) => tag)).size);
    for (const [line, tag] of matches) {
      tags.add(tag);
      console.log(`Parsed harness image tag: ${line}`);
    }
  }
  const images = (await docker("image", "ls", "--format", "{{.Repository}}:{{.Tag}}"))
    .split("\n").filter(tag => tags.has(tag));
  try {
    if (passed) {
      assert.notEqual(tagCounts.length, 0, "No harness build log was found after a passing run");
      for (const count of tagCounts) {
        assert.equal(count, 1, count === 0 ? "Harness build log named no image tag" : "Harness build log named multiple image tags");
      }
    }
    assert.equal(containers.length, 0, "The Docker leg leaked containers");
    assert.equal(images.length, 0, "The Docker leg leaked harness images");
  } finally {
    if (!process.env.OPENRSI_VERIFY_OWNS_WORKSPACE) {
      if (containers.length) await docker("rm", "-f", ...containers).catch(error => console.error(error.message));
      if (images.length) await docker("image", "rm", ...images).catch(error => console.error(error.message));
    }
  }
}

async function toolsUsed(workspace, runId) {
  const { tools, tools_cache } = await readJson(join(runDir(workspace), runId, "request.json"));
  try {
    await stat(join(tools, "script/problem.py"));
    return tools;
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }
  const [checkout] = (await readdir(tools_cache)).filter(name => /^[a-f\d]{40}$/.test(name));
  return join(tools_cache, checkout);
}

const cache = process.env.OPENRSI_VERIFY_PROBLEM_CACHE;
if (process.argv[2] === "--docker-endpoint") {
  dockerEndpoint(process.env).then(endpoint => console.log(endpoint), error => {
    console.error(error.message);
    process.exitCode = 1;
  });
} else if (!cache) {
  console.error("Set OPENRSI_VERIFY_PROBLEM_CACHE to the local signed starter package cache.");
  process.exitCode = 1;
} else {
  test("offline Echo 42 Docker workbench", async t => {
    const stopOnSignal = () => interrupted.abort(new Error("Docker verification interrupted"));
    const signals = ["SIGINT", "SIGTERM", "SIGHUP"];
    for (const signal of signals) process.on(signal, stopOnSignal);
    t.after(() => { for (const signal of signals) process.off(signal, stopOnSignal); });
    // Resolve the interpreter so the manager PID belongs to Python.
    const [{ env, version }, python, source] = await Promise.all([
      dockerEnvironment(),
      process.env.OPENRSI_VERIFY_PYTHON || run("uv", [
        "run", "--locked", "--extra", "mac", "python", "-c", "import sys; print(sys.executable)",
      ], { cwd: repo, timeout: 60_000 }).then(({ stdout }) => stdout.trim()),
      realpath(cache),
    ]);
    const tools = process.env.OPENRSI_VERIFY_PROBLEM_TOOLS;
    const parent = process.env.OPENRSI_VERIFY_WORKSPACE_ROOT || join(homedir(), ".cache", "openrsi-workbench-verify");
    await mkdir(parent, { recursive: true, mode: 0o700 });
    const workspace = await mkdtemp(join(await realpath(parent), "echo42-"));
    try {
      await seedProblems(source, workspace);
    } catch (error) {
      await rm(workspace, { recursive: true }).catch(cleanupError => {
        throw new AggregateError([error, cleanupError], `Could not remove failed cache seed at ${workspace}`);
      });
      throw error;
    }
    let failure, provenance;
    try {
      interrupted.signal.throwIfAborted();
      const browser = await launchBrowser({ handleSignals: false });
      t.after(() => browser.close());
      const options = { workspace, env, python, tools };
      const first = await withSession(browser, options, async session => {
        const [first] = await launchOffline(session, "Offline starter verification");
        assertScore(first);
        const saved = await details(session.page, first);
        assert.match(saved, /Echo 42/);
        assert.match(saved, /^Score\s+1[ \t]*$/m, "The run details must show the exact score of 1");
        assert.match(saved, /Spend\s+\$0.00/);
        console.log("PASS F01 first browser launch and reload. Score 1, $0 model spend, zero model calls.");

        const name = "Offline repeat verification";
        const repeats = await launchOffline(session, name, { repeat: 2, loseReply: true });
        repeats.forEach(assertScore);
        assert.ok(repeats.every(run => run.group_label === name));
        console.log("PASS F04/F05 two named repeats, same-page lost-response retry, and reload. Two saved attempts.");
        return first;
      });
      const socketDir = await mkdtemp("/tmp/openrsi-docker-");
      t.after(() => rm(socketDir, { recursive: true }));
      const socket = join(socketDir, "docker.sock");
      const broken = { ...env, DOCKER_HOST: `unix://${socket}` };
      await withSession(browser, { ...options, env: broken }, async session => {
        const { page, api } = session;
        assertScore((await api(macState)).runs.find(run => run.id === first.id));
        const [failed] = await launchOffline(session, "Docker unavailable verification");
        assert.equal(failed.status, "failed");
        assert.ok(failed.error?.startsWith("Docker info --format failed:") &&
          failed.error.includes(socket) &&
          /cannot connect to the Docker daemon|no such file or directory|connection refused/i.test(failed.error),
        "The saved Docker failure must come from a probe of the unavailable daemon");
        assert.doesNotMatch(failed.error, /socket path.*too long|failed to initialize/i);
        assert.equal(failed.usage?.model_requests, 0);
        const saved = await details(page, failed);
        assert.match(saved, /Docker[^\n]*(?:running|start|open)|(?:start|open).+Docker/i,
          "Saved failure should name the affected runtime and next action");
        assert.doesNotMatch(saved, /docker\.sock|unix:\/\//);
        const evidence = process.env.OPENRSI_VERIFY_EVIDENCE_DIR;
        if (evidence) {
          await mkdir(evidence, { recursive: true });
          await page.locator("#logcard").screenshot({ path: join(evidence, "echo42-docker-recovery.png") });
        }
        console.log("PASS F05/F09 saved Docker failure names the engine and next action after manager restart.");
      });
      const { stdout } = await run("git", ["rev-parse", "HEAD"], { cwd: repo, timeout: 5000 });
      provenance = {
        checkout: repo, revision: stdout.trim(), packageSource: source,
        tools: await toolsUsed(workspace, first.id), dockerVersion: version,
      };
    } catch (error) {
      failure = error;
    } finally {
      await assertDockerCleanup(workspace, env, { passed: !failure }).catch(error => {
        failure = failure ? new AggregateError([failure, error], "Docker verification and cleanup failed") : error;
      });
    }
    if (failure) {
      console.error(`Retained disposable evidence at ${workspace}`);
      throw failure;
    }
    if (!process.env.OPENRSI_VERIFY_OWNS_WORKSPACE) await rm(workspace, { recursive: true });
    console.log("PASS provenance " + JSON.stringify(provenance));
    console.log("PASS cleanup of disposable managers and workers");
  });
}
