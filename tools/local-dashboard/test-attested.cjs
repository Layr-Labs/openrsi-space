// Run with: node tools/local-dashboard/test-attested.cjs
// Exercise launch intent, retained attempts, and proof labels without starting a run.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
const nodes = new Map();
const $ = selector => {
  if (!nodes.has(selector)) nodes.set(selector, {value:'', innerHTML:'', textContent:'', dataset:{},
    validity:{valid:true}, checkValidity:()=>true, selectedOptions:[{text:''}],
    showModal(){this.open=true}, close(){this.open=false}});
  return nodes.get(selector);
};
const requests = [];
let responseError;
let sequence = 0;
const context = vm.createContext({
  $, L:null, stateConnected:true, macLaunchPending:false, M:{configured:true, manual_submission:true, sealed_results:true, profiles:[
    {id:'local', harness:'/harness/local', harness_name:'Local harness', attested:false},
    {id:'proof', harness:'/harness/proof', harness_name:'Proof harness', attested:true, attestation_ready:true, offline:true},
  ], problems:[{id:'echo.42',release:'v1',downloaded:true}], jobs:[], runs:[]},
  location:{hash:'runs'}, document:{querySelectorAll:()=>[]},
  yukonState:{state:'signed_in'}, yukonStarting:false, canManageYukonAccount:()=>true,
  pendingRequests:new Map(), lastLocalRunIds:new Set(), crypto:{randomUUID:()=>`request-${++sequence}`},
  harnessProblem:p=>p.problem || 'Echo 42', problemTitle:p=>p.title || p.id,
  fmtB:v=>v==null?'—':String(v), fmtUsd:v=>v==null?'—':`$${v}`,
  fmtDur:v=>v==null?'—':`${v}s`, refreshAfterChange:async()=>true,
  api:async (url,body)=>{
    requests.push({url,body});
    if (responseError) throw responseError;
    if (url.startsWith('/api/mac/submission?')) return {
      id:'ready', run_id:'remote-id', review_sha256:'b'.repeat(64), report_sha256:'c'.repeat(64),
      endpoint:'https://verifier.example', source:{path:'/saved/harness.zip',bytes:100,sha256:'a'.repeat(64)}};
    return {job:{state:'starting', run_ids:url==='/api/workspace/launch' ? ['local-run'] : []}};
  },
});
const source = html.slice(html.indexOf('const esc ='), html.indexOf('const entry =')) +
  html.slice(html.indexOf('const unconfirmedMacLaunches'), html.indexOf("window.addEventListener('unhandledrejection'")) +
  html.slice(html.indexOf('function macRun('), html.indexOf('const problemStorageKey')) +
  html.slice(html.indexOf('function macProfiles('), html.indexOf('function macDefaults()')) +
  html.slice(html.indexOf('const recordedMetric'), html.indexOf('let chartScope')) +
  html.slice(html.indexOf('const observedScoreFormat'), html.indexOf('function renderChart()')) +
  html.slice(html.indexOf('function releaseLabel('), html.indexOf('function renderWorkspaceContext('));
vm.runInContext(source,context);
const run = code => vm.runInContext(code,context);
$('#macprofile').value = 'proof';
$('#macmodel').value = 'none';
$('#macproblem').value = '["echo.42","v1"]';
$('#runname').value = 'Echo check';
$('#repeatcount').value = '1';
$('#minutes').value = '2';

async function check() {
  assert.equal(run('macProfiles(false).map(p=>p.id).join()'),'local');
  assert.equal(run('macProfiles(true).map(p=>p.id).join()'),'proof');
  const before = JSON.stringify(context.M.profiles);
  context.message={textContent:'',dataset:{}};
  const proof = context.M.profiles[1];
  context.M.sealed_results = false;
  proof.attestation_ready = false;
  context.yukonState.state = 'signed_out';
  run('updateMacLaunchActions()');
  const setupMessage = $('#attested-launch-blocker').textContent;
  assert.match(setupMessage,/Update the Mac app and VM/);
  assert.equal($('#attested-launch-setup').hidden,false);
  assert.equal($('#makeattestedrun').disabled,true);
  await run('launchMacProfile("proof","attested",message)');
  assert.equal(context.message.textContent,setupMessage);
  assert.equal(requests.length,0);

  context.M.sealed_results = true;
  run('updateMacLaunchActions()');
  assert.match($('#attested-launch-blocker').textContent,/Sign in to Yukon/);
  assert.equal($('#attested-launch-setup').hidden,true);
  context.yukonState.state = 'signed_in';
  proof.attestation_ready = true;
  $('#runname').value = '';
  run('updateMacLaunchActions()');
  assert.match($('#attested-launch-blocker').textContent,/Close this dialog. Enter a run name/);
  assert.equal($('#makeattestedrun').disabled,true);
  $('#runname').value = 'Echo check';
  run('updateMacLaunchActions()');
  assert.equal($('#makeattestedrun').disabled,false);

  await run('launchMacProfile("local","attested",message)');
  assert.equal(requests.length,0,'Attestation requires verifier configuration');
  assert.match(context.message.textContent,/Check the verification settings for this harness/);
  context.yukonState.state='pending';
  await run('launchMacProfile("local","attested",message)');
  assert.equal(requests.length,0);
  assert.match(context.message.textContent,/finish signing in to Yukon/);
  context.yukonState.state='signed_in';

  await run('launchMacProfile("proof","attested",message)');
  assert.equal(context.location.hash,'attested');
  assert.equal(context.message.textContent,'','Successful attested runs continue in Mac verification');
  assert.equal(requests[0].url,'/api/mac/launch');
  assert.equal(requests[0].body.run_mode,'attested');
  assert.equal(requests[0].body.profile,'proof');
  assert.equal(JSON.stringify(context.M.profiles),before,'Saved profiles remain unchanged');
  context.location.hash='runs';
  await run('launchMacProfile("local","local",message)');
  assert.equal(context.location.hash,'runs');
  assert.equal(requests.at(-1).url,'/api/workspace/launch');
  assert.equal(requests.at(-1).body.run_mode,'local');
  assert.deepEqual([...context.lastLocalRunIds], ['local-run']);

  context.attestedMessage = {textContent:'',dataset:{}};
  $('#attested-launch').open = true;
  $('#actionerror').hidden = true;
  responseError = Error('Response lost');
  await run('launchMacProfile("proof","attested",attestedMessage)');
  const uncertainId=requests.at(-1).body.request_id;
  const warning = $('#unconfirmed-mac-launch-message');
  const actionError = $('#action-error-message');
  assert.match(warning.textContent,/Check Mac verification before retrying/,
    'An uncertain launch must remain visible after the dialog closes');
  assert.match(context.attestedMessage.textContent,/Check Mac verification before retrying/);
  $('#attested-launch').open = false;
  assert.deepEqual([...context.lastLocalRunIds], ['local-run']);
  responseError = null;
  run('showActionError("Unable to stop the run.")');
  assert.equal(actionError.textContent,'Unable to stop the run.');
  assert.equal(warning.hidden,false,'An unrelated error must coexist with the launch warning');
  $('#minutes').value='3';
  await run('launchMacProfile("proof","attested",attestedMessage)');
  assert.notEqual(requests.at(-1).body.request_id,uncertainId);
  assert.equal($('#actionerror').hidden,false,'A different launch leaves the earlier warning visible');
  $('#minutes').value='2';
  await run('launchMacProfile("proof","attested",attestedMessage)');
  assert.equal(requests.at(-1).body.request_id,uncertainId,'Retry keeps the original request identity');
  assert.equal(warning.hidden,true,'Confirmation dismisses its earlier launch warning');
  assert.equal(actionError.textContent,'Unable to stop the run.');
  assert.equal($('#actionerror').hidden,false,'Confirming a launch must leave an unrelated error visible');
  run('dismissActionErrors()');
  assert.equal($('#actionerror').hidden,true);
  assert.deepEqual([...context.lastLocalRunIds], ['local-run']);
  assert.equal(context.pendingRequests.size,0);

  responseError = Object.assign(Error('Component locations are still saving.'),{status:400});
  await run('launchMacProfile("proof","attested",attestedMessage)');
  assert.equal(actionError.textContent,responseError.message);
  assert.equal(context.attestedMessage.textContent,responseError.message);
  responseError = null;
  await run('launchMacProfile("proof","attested",attestedMessage)');
  assert.equal($('#actionerror').hidden,true,'A retry clears the rejection for that request');

  responseError = Object.assign(Error('Component locations are still saving.'),{status:400});
  await run('launchMacProfile("proof","attested",attestedMessage)');
  run('showActionError("Unable to stop the run.")');
  responseError = null;
  await run('launchMacProfile("proof","attested",attestedMessage)');
  assert.equal(actionError.textContent,'Unable to stop the run.');
  run('dismissActionErrors()');

  responseError = Object.assign(Error('Component locations are still saving.'),{status:400});
  await run('launchMacProfile("proof","attested",attestedMessage)');
  const retriedId = requests.at(-1).body.request_id;
  responseError = Error('Response lost');
  await run('launchMacProfile("proof","attested",attestedMessage)');
  assert.equal(requests.at(-1).body.request_id,retriedId);
  assert.equal(warning.hidden,false);
  context.M.jobs = [{request_id:retriedId}];
  run('reconcileMacLaunches(M.jobs)');
  assert.equal($('#actionerror').hidden,true,'A recorded job clears its warning and stale rejection');
  context.M.jobs = [];
  await run('launchMacProfile("proof","attested",attestedMessage)');
  run('showActionError("Unable to stop the run.")');
  context.M.jobs = [{request_id:retriedId}];
  run('reconcileMacLaunches(M.jobs)');
  assert.equal(actionError.textContent,'Unable to stop the run.');
  assert.equal(warning.hidden,true);
  context.M.jobs = [];
  await run('launchMacProfile("proof","attested",attestedMessage)');
  assert.equal(warning.hidden,false);
  run('dismissActionErrors(); showActionError("Unable to stop the run.")');
  assert.equal(actionError.textContent,'Unable to stop the run.');
  assert.equal(warning.hidden,true);
  responseError = null;
  context.M.jobs = [];

  // Older hosts remain serialized; capable hosts allow independent run jobs.
  const sent=requests.length;
  context.M.runs=[{id:'local-active',status:'running'}];
  await run('launchMacProfile("proof","attested",message)');
  assert.equal(requests.length,sent);
  context.M.concurrent_runs=true;
  context.M.jobs=[{operation:'run',active:true}];
  await run('launchMacProfile("proof","attested",message)');
  assert.equal(requests.length,sent+1,'An active VM must not disable another independent run');
  context.M.jobs=[{operation:'sync',active:true}];
  assert.equal(run('macBusy()'),true,'Catalog changes remain serialized');
  context.M.jobs=[];
  context.M.runs=[];
  context.M.jobs=[{state:'unknown',reviewed:false}];
  assert.equal(run('macBusy()'),true);
  context.M.jobs[0].reviewed=true;
  assert.equal(run('macBusy()'),false);

  context.M.runs=[
    {id:'accepted',attested:true,status:'completed',official:true,verification:'execution_verified',
      created_at:10,finished_at:20,score:42,evaluation:{status:'evaluated',score:{score:42}}},
    {id:'unconfirmed',status:'completed',verification:'not_confirmed',created_at:9},
    {id:'ready',attested:true,status:'completed',verification:'ready_to_submit',result_locked:true,submission_available:true,created_at:8.5},
    {id:'failed',attested:true,status:'failed',error:'<script>error</script>',created_at:8},
    {id:'ordinary',status:'completed',created_at:7},
    {id:'not-accepted',attested:true,status:'completed',official:false,verification:'execution_verified',created_at:6},
  ];
  context.M.jobs=[
    {id:'joined',operation:'run',attested:true,run_id:'accepted',state:'done'},
    {id:'startup-failed',operation:'run',attested:true,state:'failed',created_at:5},
    {id:'outcome-unknown',operation:'run',attested:true,state:'unknown',active:false,created_at:4},
    {id:'sync',operation:'sync',state:'done'},
  ];
  assert.equal(run('attestedAttempts().map(a=>a.record.id).join()'),
    'accepted,unconfirmed,ready,failed,not-accepted,startup-failed,outcome-unknown');
  context.document.querySelectorAll=()=>[{dataset:{attestedRecord:'run:accepted'}}];
  run('renderAttested()');
  const history=$('#attestedhistory').innerHTML;
  assert.equal((history.match(/>Accepted<\/strong>/g)||[]).length,1,'Only confirmed official attestation is accepted');
  assert(history.includes('Not confirmed'));
  assert(history.includes('Ready to submit'));
  assert.match(history,/<dl class="workspace-metrics">\s*<div><dt>Score<\/dt><dd>Locked<\/dd><\/div>\s*<div><dt>Spend<\/dt><dd>Locked<\/dd><\/div>/);
  assert(history.includes('data-submit-review="ready"'));
  assert(history.includes('No confirmed evidence'));
  assert(history.includes('Mark inspected'));
  assert(history.includes('data-attested-record="run:accepted" open'));
  assert(!history.includes('<script>'));
  assert(history.includes('&lt;script&gt;'));
  assert(!history.includes('ordinary') && !history.includes('joined'));

  const failedAccepted = {id:'harness-broken',attested:true,status:'completed',official:true,
    verification:'execution_verified',harness_exit:2,
    harness_error:{code:'model_token_reservation_rejected'},evaluation:{status:'invalid'}};
  context.M.runs.push(failedAccepted);
  run('renderAttested()');
  const failureMarkup = $('#attestedhistory').innerHTML;
  assert(failureMarkup.includes('Invalid solution'));
  assert(failureMarkup.includes('Harness exited with code 2.'));
  assert(failureMarkup.includes('Harness-reported error: model_token_reservation_rejected'));
  assert(failureMarkup.includes('separate from the dollar cap'));
  assert(!failureMarkup.includes('Solution evaluation:'));
  assert(failureMarkup.includes('>Verification</span>'));
  assert.equal(run('macRun(M.runs.at(-1)).accepted'),true);
  assert.equal(run('macRun(M.runs.at(-1)).attested'),true);
  assert.equal(run('macRun({status:"running"}).attested'),false);
  assert.equal(run('macRun(M.runs.at(-1)).status'),'invalid solution');
  assert.equal(run('macRun(M.runs.at(-1)).lifecycle_status'),'completed');
  assert.equal(run('macRun({status:"completed",evaluation:{status:"invalid"}}).status'),'invalid solution');
  for (const patch of [
    {result_locked:true},
    {official:false},
    {verification:'not_confirmed'},
    {status:'running'},
    {status:'cancelled'},
    {harness_exit:0},
  ]) {
    context.M.runs[context.M.runs.length-1]={...failedAccepted,...patch};
    const normalized=run('macRun(M.runs.at(-1))');
    assert(!normalized.harness_failed);
    assert(!normalized.error.includes('model_token_reservation_rejected'));
  }
  context.M.runs.pop();

  const budgetStop = {id:'budget-stop',status:'completed',harness_exit:2,
    harness_error:{code:'model_budget_exhausted'},inputs:{max_cost_microusd:2000000},
    usage:{model_accounting_state:'settled',budget_usd:2.078602,model_requests:14,model_tokens:178971},
    evaluation:{status:'evaluated',score:{score:37632301056}}};
  for (const attestation of [{attested:false},
    {attested:true,official:true,verification:'execution_verified'}]) {
    context.budgetStop={...budgetStop,...attestation};
    const stopped=run('macRun(budgetStop)');
    assert.equal(stopped.status,'complete');
    assert.equal(stopped.execution_label,'Stopped: budget reached');
    assert.equal(stopped.harness_failed,false);
    assert.equal(stopped.harness_exit,2);
    assert.equal(stopped.best,37632301056);
    assert.equal(stopped.spend,2.078602);
    assert.equal(stopped.error,'');
    assert(stopped.stop_message.includes('stopped further model calls'));
  }
  context.M.runs.push(context.budgetStop);
  run('renderAttested()');
  assert($('#attestedhistory').innerHTML.includes('budget reached'));
  assert($('#attestedhistory').innerHTML.includes('<p>The gateway stopped further model calls'));
  context.M.runs.pop();
  for (const patch of [
    {usage:{model_accounting_state:'settled',budget_usd:0.15}},
    {usage:{model_accounting_state:'incomplete',budget_usd:2.1}},
    {usage:{model_accounting_state:'settled',budget_usd:null}},
    {harness_error:{code:'model_token_reservation_rejected'}},
    {inputs:{}},
    {status:'failed'},
  ]) {
    context.budgetStop={...budgetStop,...patch};
    const failed=run('macRun(budgetStop)');
    assert.equal(failed.status,'complete','An unrelated harness failure must not invalidate a valid evaluation');
    assert.equal(failed.harness_failed,true,'Keep unrelated failures visible separately');
    assert.equal(failed.execution_label,'Harness error (exit 2)');
    assert.equal(failed.stop_message,'');
  }
  for (const patch of [{result_locked:true},{verification:'not_confirmed'},{official:false}]) {
    context.budgetStop={...budgetStop,attested:true,official:true,verification:'execution_verified',...patch};
    assert.equal(run('macRun(budgetStop).stop_message'),'','No budget stop disclosure before acceptance');
    assert.equal(run('macRun(budgetStop).result_valid'),false,'No valid-result disclosure before acceptance');
  }
  context.budgetStop={...budgetStop,evaluation:{status:'invalid'}};
  assert.equal(run('macRun(budgetStop).status'),'invalid solution','Budget stops must not hide invalid solutions');
  context.budgetStop={...budgetStop,evaluation:{status:'invalid'},research_evaluation:{best_score:123}};
  assert.equal(run('macRun(budgetStop).status'),'complete','A valid earlier evaluation survives an invalid final candidate');
  const beforeCompletionTests=context.M.runs, beforeCompletionJobs=context.M.jobs;
  context.M.jobs=[];
  for (const [spend,style] of [[1.799999,'status-warn'],[1.8,'status-ok']]) {
    context.M.runs=[{...context.budgetStop,attested:true,official:true,verification:'execution_verified',
      usage:{model_accounting_state:'settled',budget_usd:spend}}];
    run('renderAttested()');
    assert.match($('#attestedhistory').innerHTML,new RegExp(`class="${style}">Complete</span>`));
    assert.equal($('#attestedattention').hidden,true,'A valid circuit makes the run successful despite a later error or invalid final candidate');
  }
  context.M.runs=beforeCompletionTests;
  context.M.jobs=beforeCompletionJobs;

  const locked = run('macRun({result_locked:true,status:"completed",evaluation:{status:"evaluated",score:{score:777}},usage:{budget_usd:1},research_evaluation:{best_score:888}})');
  assert.equal(locked.best,null);
  assert.equal(locked.spend,null);
  const submits = () => requests.filter(r=>r.url==='/api/mac/submit');
  await run('reviewSubmission("ready")');
  assert.equal(submits().length,0,'Review never submits');
  assert($('#submission-details').innerHTML.includes('harness.zip'));
  assert($('#submission-details').innerHTML.includes('harness source, prompts, tools, and build files'));
  assert($('#submission-details').innerHTML.includes('Harness source and workspace files stay private on the board. OpenRSI can review them.'));
  assert($('#submission-details').innerHTML.includes('public username'));
  assert(!$('#submission-details').innerHTML.includes('execution order'));
  $('#submission-dialog').close();
  assert.equal(submits().length,0,'Keeping local never submits');
  await run('reviewSubmission("ready")');
  responseError = Error('Response lost');
  await run('submitReviewed()');
  const submissionId=submits().at(-1).body.request_id;
  responseError = null;
  await run('submitReviewed()');
  assert.equal(submits().at(-1).body.request_id,submissionId);
  assert.equal(submits().at(-1).body.review_sha256,'b'.repeat(64));
  assert.equal($('#submission-dialog').open,false);

  const originalApi=context.api;
  const reviews=new Map();
  context.api=url=>new Promise(resolve=>reviews.set(url.split('=')[1],resolve));
  const previous=run('reviewSubmission("previous")');
  $('#submission-dialog').close();
  const current=run('reviewSubmission("current")');
  const review=id=>({id, endpoint:'https://'+id+'.example',
    source:{bytes:100,path:'/saved/harness.zip'}});
  reviews.get('current')(review('current'));
  await current;
  reviews.get('previous')(review('previous'));
  await previous;
  assert.match($('#submission-details').innerHTML,/current\.example/);
  assert.doesNotMatch($('#submission-details').innerHTML,/previous\.example/);
  $('#submission-dialog').close();
  context.api=originalApi;

  context.M.runs.push({id:'active',attested:true,status:'running',created_at:30});
  context.M.jobs.push({id:'worker',operation:'run',attested:true,active:true,created_at:29});
  run('renderAttested()');
  assert($('#attestedactive').innerHTML.includes('data-maccancel="active"'));
  assert(!$('#attestedactive').innerHTML.includes('worker'),'Live job and run are not duplicated');
  assert($('#attestedactive').innerHTML.includes('Waiting for proof'));
  console.log('Attested UI checks passed: launch modes, retry identity, host lock, durable history, proof acceptance, escaping, and live progress.');
}
require('node:test')('Attested runs', {timeout: 10_000}, check);
