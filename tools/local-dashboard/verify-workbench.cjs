const assert = require('node:assert/strict');
const { readFile } = require('node:fs/promises');
const { join } = require('node:path');
const { after, before, test } = require('node:test');
const { launchBrowser, withGuardedPage } = require('./verify-browser.cjs');

const origin = 'http://127.0.0.1:55100';
const problem = 'echo.42';
const releaseKey = release => JSON.stringify([problem, release]);
const comparison = '#workspace-best-evaluated-score-vs-spend-lower-is-better-log-scale';
const harnessId = 'a'.repeat(32);
const draftId = 'b'.repeat(32);
const profiles = ['return-42', 'return-42-v2'].map((id, index) => ({
  id, harness: `/fixture/${id}`, harness_name: 'Return 42', problem,
  release: `v${index + 1}`, offline: true, max_elapsed_ms: (index + 1) * 60_000,
}));
const releases = ['v1', 'v2', 'v3'].map(release => ({
  id: problem, release, title: 'Echo 42', downloaded: release !== 'v3',
}));
const source = 'current-source';
const checks = ['Valid candidate', 'reference-harness'].map((name, index) => ({
  name, passed: true, attempts: Array(index + 1).fill({ status: 'evaluated', score: 0 }),
}));
const draft = {
  id: draftId, brief: { name: 'Draft Echo' }, path: '/fixture/draft-echo',
  status: 'ready', source_sha256: source, revisions: [{ revision: 2, source_sha256: source }],
  local_complete: true, runnable: true,
  checks: [{ report: { source_sha256: source, passed: true, checks } }],
};
const state = {
  local_enabled: false, yukon: { state: 'signed_out' }, bootstrap: { state: 'ready' },
  storage: { workspace: '/fixture' }, harnesses: [],
  registered_harnesses: { items: [{ id: harnessId, name: 'Return 42',
    versions: profiles.map(p => ({ version: p.release, path: p.harness })) }] },
  problem_projects: { items: [draft], tools_available: true },
};
const savedRun = (id, runName, score, overrides = {}) => ({
  id: 'run-' + id, run_name: runName, harness_name: 'Return 42', status: 'completed',
  backend: 'docker', problem_id: problem, problem_release: 'v1',
  created_at: 1795491000 + id * 60, finished_at: 1795491010 + id * 60,
  evaluation: { status: 'evaluated', score: { score } }, ...overrides,
});
const reference = { group_label: 'Reference batch', comparison: { batch: 'reference', attempts: 2, source: 'a'.repeat(64) } };
const offline = { model: null };
const runs = [
  savedRun(1, 'Baseline first attempt', 1, { ...reference, inputs: offline }),
  savedRun(2, 'Baseline second attempt', 1, reference),
  savedRun(3, 'Changed attempt', 1, { comparison: { source: 'b'.repeat(64) }, inputs: offline }),
  savedRun(4, 'Locked Mac attempt', 98765, {
    backend: 'mac', attested: true, result_locked: true, usage: { normalized_usd: 4321 },
  }),
  savedRun(5, 'Version two only', 2, { problem_release: 'v2', inputs: offline }),
];

let browser;
let html;
before(async () => {
  html = await readFile(process.env.OPENRSI_DASHBOARD_HTML || join(__dirname, 'index.html'), 'utf8');
  browser = await launchBrowser();
});
after(async () => { await browser?.close(); });

function fixture({ hash = '#workspace', width = 1280, savedRuns = [], localLaunch = false }, use) {
  const posts = [];
  const reads = {
    '/': { contentType: 'text/html; charset=utf-8', body: html },
    '/api/state': { json: state },
    '/api/mac/state': { json: {
      configured: false, sealed_results: false, local_ready: true, attested_models: [],
      problems: releases, profiles, runs: savedRuns, jobs: [], models: [],
    } },
    '/api/mac/runtime': { json: { state: 'idle' } },
    '/api/mac/runtime-update': { json: { state: 'idle' } },
    '/api/problem-projects': { json: state.problem_projects },
  };
  function handle(route, request, path) {
    if (!localLaunch || request.method() !== 'POST' || path !== '/api/workspace/launch') return;
    posts.push(request.postDataJSON());
    return route.fulfill({ status: 202, json: { ok: true, job: { state: 'preparing', run_ids: ['repeat-1', 'repeat-2'] } } });
  }
  return withGuardedPage(browser, { url: origin + '/' + hash, viewport: { width, height: 900 }, reads, handle }, async page => {
    await page.waitForFunction(() => document.querySelector('#macprofile').options.length > 1);
    return use({ page, posts });
  });
}

async function reflow(page, width) {
  assert.deepEqual(await page.evaluate(() => ({
    viewport: innerWidth,
    document: document.documentElement.scrollWidth,
  })), { viewport: width, document: width });
}

test('catalog and harness cards prepare the exact problem release and both harness versions', () => fixture({ width: 390 }, async ({ page }) => {
  await page.getByRole('link', { name: 'Problems', exact: true }).click();
  const versions = page.locator('#macproblems details[data-problem]');
  await versions.locator('summary').click();
  assert.equal(await versions.getByText('Version 3', { exact: true }).count(), 0);
  await page.getByRole('checkbox', { name: 'Downloaded only' }).uncheck();
  const undownloaded = versions.locator('[data-version="v3"]');
  assert.equal(await undownloaded.getByRole('button', { name: 'Download', exact: true }).isVisible(), true);
  const v2 = versions.locator('[data-version="v2"]');
  await v2.getByRole('button', { name: 'Use in Workspace' }).click();
  await page.waitForURL('**/#workspace-run-your-harness');
  const workspace = page.locator('#launch');
  assert.equal(await workspace.locator('#macproblem').inputValue(), releaseKey('v2'));
  assert.equal(await workspace.getByRole('button', { name: 'Run locally' }).isDisabled(), true);

  for (const [index, profile] of profiles.entries()) {
    await page.getByRole('link', { name: 'Harnesses', exact: true }).click();
    const harness = page.locator('#harnesslist details.harnesscard').filter({ hasText: 'Return 42' });
    if (await harness.getAttribute('open') === null) await harness.locator(':scope > summary').click();
    const version = harness.locator('details.harnessversion').filter({ has: page.locator('summary', { hasText: 'Version ' + (index + 1) }) });
    if (await version.getAttribute('open') === null) await version.locator(':scope > summary').click();
    await version.getByRole('button', { name: 'Use in Workspace' }).click();
    await page.waitForURL('**/#workspace');
    assert.equal(await workspace.locator('#macprofile').inputValue(), profile.id);
    assert.equal(await workspace.locator('#macproblem').inputValue(), releaseKey(profile.release));
    assert.equal(await workspace.getByLabel('Model access').inputValue(), 'none');
    assert.equal(await workspace.getByLabel('Time limit (min)').inputValue(), String(index + 1));
  }
  await reflow(page, 390);
}));

test('comparison keeps tied scores, unknown spend, locked results, and exact releases distinct', () => fixture({ hash: comparison, width: 390, savedRuns: runs }, async ({ page }) => {
  const release = page.locator('#chartproblem');
  const baseline = page.locator('#compare-baseline');
  const changed = page.locator('#compare-variant');
  await release.selectOption(releaseKey('v1'));
  await baseline.selectOption({ label: 'Return 42 · Reference batch · 2 attempts' });
  await changed.selectOption({ label: 'Return 42 · Changed attempt' });
  const table = page.getByRole('table', { name: 'Harness results' });
  const rowCells = name => table.getByRole('row', { name }).getByRole('cell').allInnerTexts();
  assert.deepEqual(await rowCells(/^Baseline/), ['2 of 2', '1', 'Unknown (1 of 2)']);
  assert.deepEqual(await rowCells(/^Changed/), ['1 of 1', '1', '$0.00']);
  assert.equal(await page.getByRole('button', { name: /Open Baseline .* attempt · 1/ }).count(), 2);
  await page.getByText('Compare settings', { exact: true }).click();
  const settings = await page.locator('#compare-settings').innerText();
  assert.match(settings, /Harness source\s+Different recorded sources/);
  assert.doesNotMatch(settings, /[a-f\d]{64}/, 'Show the source difference without raw digests');

  await changed.selectOption({ label: 'Return 42 · Locked Mac attempt' });
  assert.deepEqual(await rowCells(/^Changed/), ['0 of 1', '–', 'Unknown (0 of 1)']);
  assert.equal(await page.getByRole('button', { name: 'Open Locked Mac attempt · Locked' }).isVisible(), true);
  await reflow(page, 390);

  await release.selectOption(releaseKey('v2'));
  assert.deepEqual(await baseline.locator('option').allTextContents(), [
    'Choose saved results', 'Return 42 · Version two only',
  ]);
  assert.equal(await changed.inputValue(), '');
  assert.equal(await table.isVisible(), false);
}));

test('repeat validation gates the local launch and sends the exact offline request', () => fixture({ localLaunch: true }, async ({ page, posts }) => {
  const form = page.locator('#launch');
  const submit = form.getByRole('button', { name: 'Run locally' });
  await form.locator('#macprofile').selectOption(profiles[1].id);
  await form.getByText('Advanced settings', { exact: true }).click();
  await form.getByLabel('Run name').fill('Repeat Echo');
  await form.getByLabel('Run count').fill('2');
  assert.equal(await submit.isDisabled(), true, 'A repeat launch must stay blocked until it has a label');
  assert.match(await form.locator('#launchmsg').innerText(), /Enter a repeat label/);
  assert.deepEqual(posts, []);
  await form.getByLabel('Repeat label').fill('Baseline pair');
  const receipt = page.waitForResponse(response => response.url().endsWith('/api/workspace/launch'));
  await submit.click();
  const response = await receipt;
  assert.equal(response.status(), 202);
  assert.deepEqual(await response.json(), { ok: true, job: { state: 'preparing', run_ids: ['repeat-1', 'repeat-2'] } });
  await page.getByText('2 runs · 2 preparing', { exact: true }).waitFor();
  assert.equal(posts.length, 1);
  const { request_id, ...launch } = posts[0];
  assert.match(request_id, /^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/);
  assert.deepEqual(launch, {
    profile: profiles[1].id, run_mode: 'local', run_name: 'Repeat Echo', problem, release: 'v2',
    repeat: 2, group: 'Baseline pair', max_cost_microusd: 0, max_elapsed_ms: 120000, model: null,
  });
}));

test('existing draft permalink shows current check evidence and prepares its registered version', () => fixture({ hash: '#problem-project-' + draftId }, async ({ page }) => {
  const draftCard = page.locator('#local-drafts').getByRole('article').filter({ has: page.getByRole('heading', { name: 'Draft Echo' }) });
  assert.match(await draftCard.innerText(), /Local checks passed/);
  assert.match(await draftCard.innerText(), /Current source: 1 of 1 passed/);
  assert.match(await draftCard.innerText(), /2 reference attempts · First score 0/);
  await draftCard.getByText('Check results', { exact: true }).click();
  assert.match(await draftCard.getByRole('row', { name: /Valid candidate/ }).innerText(), /Passed.*evaluated · score 0/s);
  await draftCard.getByRole('button', { name: 'Try a harness' }).click();
  await page.waitForURL('**/#problem-harness-test');
  const selected = page.locator('#draft-test-project');
  assert.equal(await selected.inputValue(), draftId);
  assert.equal(await selected.locator('option:checked').innerText(), 'Draft Echo · Version 2');
  assert.equal(await page.locator('#draft-test-harness').locator('option:checked').innerText(), 'Problem’s reference harness');
}));

test('Mac consent preserves local settings after closing', () => fixture({}, async ({ page }) => {
  const form = page.locator('#launch');
  const local = form.getByRole('button', { name: 'Run locally' });
  await form.getByRole('button', { name: /Fill offline settings/ }).click();
  const previousProfile = await form.locator('#macprofile').inputValue();
  const previousRelease = await form.locator('#macproblem').inputValue();
  assert.equal(await local.isEnabled(), true);
  const review = form.getByRole('button', { name: 'Attested Mac run' });
  await review.click();
  const consent = page.getByRole('dialog', { name: 'Attested Mac run' });
  await consent.waitFor();
  assert.match(await consent.innerText(), /Encrypted results.*exact harness source/s);
  assert.match(await consent.innerText(), /Unlocks after acceptance/);
  assert.match(await consent.innerText(), /Set up the Mac app in System/);
  assert.equal(await consent.getByRole('button', { name: 'Run and send to OpenRSI' }).isDisabled(), true);
  await consent.getByRole('button', { name: 'Close', exact: true }).click();
  await page.waitForURL('**/#workspace');
  assert.equal(await consent.isVisible(), false);
  assert.equal(await review.evaluate(node => node === document.activeElement), true);
  assert.equal(await form.locator('#macprofile').inputValue(), previousProfile);
  assert.equal(await form.locator('#macproblem').inputValue(), previousRelease);
  assert.equal(await local.isEnabled(), true);
}));

test('setup aliases redirect and the public guide opens separately', () => fixture({}, async ({ page }) => {
  for (const [alias, target, title] of [
    ['quickstartpage', 'quickstart', /Quickstart/], ['runtimeupdates', 'system-updates', /System/],
  ]) {
    await page.goto(`${origin}/#${alias}`);
    await page.waitForURL(`**/#${target}`);
    assert.match(await page.title(), title);
  }
  assert.equal(await page.locator('#system-updates').isVisible(), true);

  await page.getByRole('button', { name: 'More', exact: true }).click();
  const guide = page.getByRole('link', { name: 'Public rerun guide ↗' });
  assert.equal(await guide.isVisible(), true);
  assert.equal(await guide.getAttribute('href'),
    'https://github.com/Layr-Labs/openrsi-space/blob/main/docs/solver-guide.md#3-submit-for-remote-verification');
  assert.equal(await guide.getAttribute('target'), '_blank');
  assert.equal(await guide.getAttribute('rel'), 'noopener noreferrer');
}));
