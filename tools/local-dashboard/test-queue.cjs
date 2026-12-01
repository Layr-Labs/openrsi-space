// A launched run leaves the waiting list; errors remain accessible in history.
const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname,'index.html'),'utf8');
const nodes = new Map();
const $ = key => {
  if (!nodes.has(key)) nodes.set(key,{innerHTML:'',hidden:false});
  return nodes.get(key);
};
const context = vm.createContext({
  $,isMac:()=>true,esc:String,fmtB:String,fmtUsd:String,fmtDur:String,
  runRuntimeMetadata:()=>'',dragId:null,M:{jobs:[]},S:{runs:[],queue:[],now:'2026-11-17T00:00:00Z'},
});
vm.runInContext(
  html.slice(html.indexOf('const esc ='),html.indexOf('const entry ='))+
  html.slice(html.indexOf('function runPhaseLabel('),html.indexOf('function runRuntimeMetadata('))+
  html.slice(html.indexOf('function runTitle('),html.indexOf('function runOutcome('))+
  html.slice(html.indexOf('function renderLive()'),html.indexOf('function renderOffline('))+
  html.slice(html.indexOf('function renderQueue()'),html.indexOf('const chartProblemKey')),context);
const render = () => vm.runInContext('renderQueue();renderLive()',context);
const job = {id:'job',operation:'run',state:'queued',active:false,body:{run_name:'My experiment'}};
context.M.jobs=[job];
render();
assert.match($('#queue').innerHTML,/My experiment/);
assert.match($('#queue').innerHTML,/Waiting/);
assert.equal($('#live').innerHTML,'');

job.state='starting';job.active=true;
render();
assert.doesNotMatch($('#queue').innerHTML,/My experiment/);
assert.match($('#live').innerHTML,/Starting run/);
job.attested=true;
render();
assert.doesNotMatch($('#live').innerHTML,/Starting run/);
assert.equal($('#live').innerHTML,'');
job.attested=false;

job.state='running';job.run_id='run';
context.S.runs=[{id:'run',live:true,group:'My experiment',created:context.S.now,status:'running'}];
render();
assert.doesNotMatch($('#queue').innerHTML,/My experiment/);
assert.match($('#live').innerHTML,/My experiment/);
assert.match($('#live').innerHTML,/Spend pending/);
assert.doesNotMatch($('#live').innerHTML,/Spend .* of /);
context.S.runs.push({id:'attested',live:true,attested:true,group:'Attested experiment',created:context.S.now,status:'running'});
render();
assert.match($('#live').innerHTML,/My experiment/);
assert.doesNotMatch($('#live').innerHTML,/Attested experiment/);
context.S.runs.pop();
// Even a stale queue record cannot duplicate an execution that already exists.
job.state='queued';job.active=false;
render();
assert.doesNotMatch($('#queue').innerHTML,/My experiment/);

job.state='done';context.S.runs[0].live=false;
render();
assert.doesNotMatch($('#queue').innerHTML,/My experiment/);
assert.equal($('#live').innerHTML,'');
assert.equal($('#launchissues').hidden,true);

job.state='failed';job.error='Could not start the runner';context.S.runs=[];
render();
assert.doesNotMatch($('#queue').innerHTML,/My experiment/);
assert.equal($('#launchissues').hidden,false);
assert.match($('#launchissuesbody').innerHTML,/Could not start the runner/);
job.state='unknown';
render();
assert.match($('#launchissuesbody').innerHTML,/Acknowledge/);
job.reviewed=true;
render();
assert.equal($('#launchissues').hidden,true);
assert.equal($('#launchissuesbody').innerHTML,'');
job.state='queued';job.attested=true;
render();
assert.doesNotMatch($('#queue').innerHTML,/My experiment/);
assert.equal($('#launchissues').hidden,true);
context.S.runs=[{id:'attested',live:true,attested:true,group:'Attested experiment',created:context.S.now,status:'running'}];
render();
assert.equal($('#live').innerHTML,'');
assert.equal(context.S.runs.length,1,'The filter does not remove attested runs from chart/history data');
context.isMac=()=>false;
context.S.runs=[];
const legacyJob={id:'queued',group:'Legacy experiment',state:'queued',harness:'Legacy harness'};
context.S.queue=[legacyJob];
render();
assert.match($('#queue').innerHTML,/Legacy experiment/);
assert.equal($('#live').innerHTML,'');
legacyJob.state='launched';
render();
assert.match($('#live').innerHTML,/Legacy experiment.*Starting/);
console.log('Queue checks passed: waiting, starting, running, completed, stale jobs and retained launch errors.');

test('saved Docker failures show recovery in unlocked run details', async () => {
  Object.assign(context, {
    isAttestedRun: () => false, releaseLabel: () => 'Echo 42', runOutcome: () => 'Failed',
    runScoreLabel: () => 'Unknown', syncMarkup: (node, content) => { node.innerHTML = content; },
    logTarget: { kind: 'run', id: 'docker' },
    docker: { id: 'docker', backend: 'docker', status: 'failed', failure_code: 'docker_unavailable',
      error: 'Cannot connect to unix:///private/docker.sock' },
  });
  vm.runInContext(
    html.slice(html.indexOf('function macRun('),html.indexOf('// Problem projects live in the manager'))+
    html.slice(html.indexOf('async function loadLog('),html.indexOf('function openLog(')),context);
  for (const locked of [false, true]) {
    context.docker.result_locked = locked;
    await vm.runInContext('S.runs = [macRun(docker)]; loadLog()',context);
    const details = $('#run-detail').innerHTML;
    const recovery = /Select a running local Docker engine and try again\./;
    if (locked) assert.doesNotMatch(details,recovery);
    else assert.match(details,recovery);
    assert.doesNotMatch(details,/docker_unavailable|unix:\/\//);
  }
});
