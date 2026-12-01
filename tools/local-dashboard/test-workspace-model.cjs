// Model access None is an explicit offline selection, including its launch request.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
assert(!html.includes('Run token cap'));
assert(!html.includes('id="tokencap"'));
const nodes = new Map();
const $ = key => {
  if (!nodes.has(key)) nodes.set(key, {value:'', innerHTML:'', dataset:{}, validity:{valid:true}, checkValidity:()=>true});
  return nodes.get(key);
};
const requests = [];
const context = vm.createContext({
  $, esc:String, stateConnected:true, macLaunchPending:false,
  M:{configured:true, manual_submission:true, sealed_results:true, profiles:[{
    id:'return-42', harness:'/harness/return-42', offline:true,
    problem:'echo.42', release:'v1', max_cost_microusd:1000000, max_elapsed_ms:60000,
    model:{provider:'openai',name:'gpt-6-astra',reasoning_effort:'medium'},
    attestation_ready:true,
  }], problems:[{id:'echo.42',release:'v1',downloaded:true}],
  models:[{name:'gpt-6-astra',family:'OpenAI',efforts:['low','medium','high'],default_effort:'medium'}]},
  updateSuggestedRunName:()=>{}, updateMacLaunchActions:()=>{}, macBusy:()=>false,
  pendingRequests:new Map(), settleMacLaunch:()=>{}, renderActionErrors:()=>{}, lastLocalRunIds:new Set(), crypto:{randomUUID:()=>String(requests.length)},
  api:async (url, body)=>{requests.push({url,body});return {job:{state:'starting'}};},
  refreshAfterChange:async()=>{}, location:{hash:'workspace'},
});
vm.runInContext(
  html.slice(html.indexOf('function macProfileProblem('),html.indexOf('function harnessProblem('))+
  html.slice(html.indexOf('function macProfiles('),html.indexOf('function isAttestedRun('))+
  html.slice(html.indexOf('function macModelError('),html.indexOf('function updateMacLaunchActions('))+
  html.slice(html.indexOf('function attestedModelError('),html.indexOf('function attestedAttempts('))+
  html.slice(html.indexOf('async function launchMacProfile('),html.indexOf('function updateSuggestedRunName('))+
  html.slice(html.indexOf('function macModelChoices('),html.indexOf('function configureMacForm(')),context);
const run = code => vm.runInContext(code,context);
assert.equal(run('offlineStarterProfile()?.id'),'return-42');
context.M.problems[0].downloaded=false;
assert.equal(run('offlineStarterProfile()'),undefined);
context.M.problems[0].downloaded=true;
context.M.profiles[0].attested=true;
assert.equal(run('offlineStarterProfile()'),undefined);
context.M.profiles[0].attested=false;
$('#macprofile').value='return-42';
$('#runname').value='Quickstart';
$('#repeatcount').value='1';
run('macDefaults()');
assert.equal($('#macmodel').value,'none');
assert.equal($('#maceffort').value,'none');
assert.equal($('#maceffort').disabled,true);
assert.equal(Number($('#budget').value),0);
assert.equal($('#budget').disabled,false);
assert.equal(run('macLaunchBlocker(M.profiles[0],"local")'),null);

async function check() {
  context.message={dataset:{}};
  await run('launchMacProfile("return-42","attested",message)');
  assert.equal(requests.at(-1).body.model,null);
  assert.equal(context.location.hash,'attested');
  assert.equal(requests.at(-1).body.max_elapsed_ms,60000);
  assert.equal(requests.at(-1).body.max_cost_microusd,0);
  $('#macmodel').value='gpt-6-astra';
  run('syncMacModelEffort("high")');
  assert.equal($('#maceffort').value,'high');
  assert.equal($('#maceffort').disabled,false);
  assert.equal($('#budget').disabled,false);
  assert.equal(Number($('#budget').value),1);
  $('#budget').value='3.75';
  $('#minutes').value='90';
  await run('launchMacProfile("return-42","local",message)');
  assert.equal(requests.at(-1).url,'/api/workspace/launch');
  assert.equal(requests.at(-1).body.max_cost_microusd,3750000);
  assert.equal(requests.at(-1).body.max_elapsed_ms,5400000);
  await run('launchMacProfile("return-42","attested",message)');
  assert.equal(requests.at(-1).body.max_cost_microusd,3750000);
  assert.equal(requests.at(-1).body.max_elapsed_ms,5400000);
  assert.equal(requests.at(-1).body.model.name,'gpt-6-astra');
  assert.equal(requests.at(-1).body.model.reasoning_effort,'high');
  $('#macmodel').value='';
  assert.equal(run('macLaunchBlocker(M.profiles[0],"local").message'),'Choose a model.');
  $('#macmodel').value='gpt-6-astra';
  $('#maceffort').value='';
  assert.match(run('macLaunchBlocker(M.profiles[0],"local").message'),/Choose a reasoning effort/);
  context.M.models.push({name:'gpt-6.2-sol',family:'OpenAI',efforts:['high'],
    default_effort:'high',available:false,unavailable_reason:'Update the VM catalog first.'});
  $('#macmodel').value='gpt-6.2-sol';
  run('syncMacModelEffort("high")');
  assert.equal(run('macModelError(M.profiles[0])'),'Update the VM catalog first.');
  assert.equal(run('macLaunchBlocker(M.profiles[0],"local").message'),'Update the VM catalog first.');
  $('#macmodel').value='none';
  run('syncMacModelEffort()');
  assert.equal($('#maceffort').value,'none');
  assert.equal(Number($('#budget').value),0);
  assert.equal(context.M.profiles[0].model.reasoning_effort,'medium');
  context.M.configured=false;
  context.M.error='Mac app is not installed';
  context.macBusy=()=>true;
  await run('launchMacProfile("return-42","local",message)');
  assert.equal(requests.at(-1).url,'/api/workspace/launch');
  const localCount=requests.length;
  await run('launchMacProfile("return-42","attested",message)');
  assert.equal(requests.length,localCount,'Missing Mac app must still block attested runs');
  console.log('Workspace model checks passed: None defaults, zero cost, disabled effort, switching, and offline launch.');
}
require('node:test')('Workspace model access', {timeout: 10_000}, check);
