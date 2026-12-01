// Run with: node tools/local-dashboard/test-harnesses.cjs
// Exercise listing and selecting real UI configurations without launching work.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
new vm.Script(html.split('<script>')[1].split('</script>')[0]);
const source = html.slice(html.indexOf('const harnessExpansion ='), html.indexOf('function macDefaults()'));
const escapeSource = html.slice(html.indexOf('const esc ='), html.indexOf('const entry ='));
const nodes = new Map();
const node = selector => {
  if (!nodes.has(selector)) nodes.set(selector, {
    value:'', innerHTML:'', textContent:'', dataset:{}, options:[],
    add(option) { this.options.push(option); },
    focus() { this.focused=true; },
    showModal() { this.open=true; },
    close() { this.open=false; },
  });
  return nodes.get(selector);
};
const legacyGuides = JSON.parse(fs.readFileSync(path.join(__dirname, 'problem-guides.json'))).packages;
const context = vm.createContext({
  M:{configured:true, profiles:[
    {id:'research', harness:'/agents/codex.zip', harness_name:'Codex', snapshot:'ecdsa-snapshot',
      model:{name:'research-model'}, max_elapsed_ms:120000, max_cost_microusd:2000000},
    {id:'echo-smoke', harness:'/agents/codex.zip', harness_name:'Codex',
      problem:'echo.42', release:'v1', offline:true},
    {id:'different-agent', harness:'/agents/other', harness_name:'Other', attested:true},
  ], problems:[
    {id:'ecdsa.fail', release:'v3', snapshot:'ecdsa-snapshot', title:'ECDSA', authoring:legacyGuides.find(p=>p.id==='ecdsa.fail').authoring},
    {id:'echo.42', release:'v1', title:'Echo 42'},
  ]},
  L:{local_enabled:false, harnesses:[{name:'local-agent', title:'Docker agent'}]},
  $:node, problemTitle:p=>p.title, fmtDur:seconds=>`${seconds}s`, fmtUsd:usd=>`$${usd}`,
  mode:null, hidden:new Set(), selected:null, logTarget:null, macFormKey:null, modelsFor:null,
  location:{hash:'harnesses'}, Option:function(text,value) { this.text=text; this.value=value; },
  refresh:async()=>true,
  showProblemView:()=>{},
  macDefaults:()=>{ context.selectedProfile=node('#macprofile').value; },
  syncEnsemble:()=>{ context.selectedDocker=node('#harness').value; },
  api:()=>{ throw Error('Selecting a harness must not launch work'); },
  crypto:{randomUUID:()=> 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'},
});
vm.runInContext(escapeSource + source, context);
vm.runInContext(html.slice(html.indexOf('function getProblemGuide('), html.indexOf('const problemExpansion =')), context);
vm.runInContext(html.slice(html.indexOf('function harnessGuide('), html.indexOf('let runtimeInfo=')), context);
const run = code => vm.runInContext(code, context);
const render = () => { run('renderHarnesses()'); return node('#harnesslist').innerHTML; };
const cards = markup => (markup.match(/class="harnesscard"/g) || []).length;

async function check() {
  assert(html.includes('href="#harnesses" data-nav="harnesses"'));
  assert(html.includes('data-page="harnesses" hidden'));
  context.L.storage = {workspace:"/Users/Researcher's Mac/local-data",
    development:'/custom/development',harnesses:'/custom/ready',
    requests:'/custom/profiles',manager:'/custom/manager-state'};
  context.location.origin='http://127.0.0.1:9876';
  const working="/custom/development/researcher's-agent";
  run(`harnessWorkspace=${JSON.stringify({name:'',path:working,ready_path:'/custom/ready/my-harness/v1'})}`);
  run('renderHarnessGuide()');
  assert.equal(node('#harness-agent-root').textContent,working);
  assert(html.includes('id="harness-agent-root"'));
  assert.equal(node('#harness-ready-path').textContent,'/custom/ready/my-harness/v1');
  assert.equal(node('#harness-start-command').textContent,`cd -- '/custom/development/researcher'"'"'s-agent'`);
  const instructions=node('#register-harness-instructions').textContent;
  assert(instructions.includes('http://127.0.0.1:9876/api/harnesses'));
  assert(instructions.includes('/custom/manager-state/api-token'));
  assert(instructions.includes('/custom/profiles'));
  assert(instructions.includes('Research has no public internet access.'));
  assert(instructions.includes('Route every model call through the provided gateway'));
  assert(instructions.includes('Dashboard runs have no total-token cap: budget.max_tokens is null'));
  assert(instructions.includes('never replace null or an omitted token limit with a hidden default'));
  assert(instructions.includes('model_token_reservation_rejected'));
  assert(instructions.includes('omitted/explicit output limits'));
  assert(instructions.includes('no discarded signed/encrypted history'));
  assert(!html.includes('id="harness-policy"'));
  assert(!instructions.includes('docs/harness-policy.md'));
  assert(instructions.includes('selected problem version’s published rules'));
  assert(!instructions.includes('general-purpose research harness')); // No problem selected yet.
  assert(instructions.includes('"problem": "echo.42"') && instructions.includes('"offline": true'));
  let copied;
  context.navigator={clipboard:{writeText:async value=>{copied=value;}}};
  await node('#copy-harness-instructions').onclick();
  assert.equal(copied,instructions);
  await node('#copy-harness-folder').onclick();
  assert.equal(copied,working);
  assert.equal(node('#harness-folder-status').textContent,'Path copied.');
  assert(instructions.includes('Do not ask me to run setup commands'));
  context.navigator.clipboard.writeText=async()=>{throw Error('Clipboard unavailable');};
  await node('#copy-harness-instructions').onclick();
  assert.equal(node('#harness-agent-details').open,true);
  assert(node('#harness-copy-status').textContent.includes('Select and copy'));
  await node('#copy-harness-folder').onclick();
  assert(node('#harness-folder-status').textContent.includes('Select and copy'));
  const originalApi=context.api;
  let revealCalls=0, resolveReveal;
  context.api=(route,body)=>{
    assert.equal(route,'/api/workspace/folder');
    assert.equal(body.path,working);
    revealCalls++;
    return new Promise(resolve=>{resolveReveal=resolve;});
  };
  const reveal=node('#show-harness-folder').onclick();
  run('renderHarnessGuide()');
  assert.equal(node('#show-harness-folder').disabled,true);
  await node('#show-harness-folder').onclick();
  assert.equal(revealCalls,1);
  resolveReveal({ok:true});
  await reveal;
  assert(node('#harness-folder-status').textContent.includes('Shown in Finder.'));
  context.api=async()=>{throw Error('Finder unavailable');};
  await node('#show-harness-folder').onclick();
  assert.equal(node('#harness-folder-status').textContent,'Finder unavailable');
  assert.equal(node('#show-harness-folder').disabled,false);
  context.api=originalApi;

  // The creation flow prepares a tailored handoff, without launching work or
  // claiming that a harness exists before the agent has registered its files.
  run('openHarnessFlow()');
  assert.equal(node('#new-harness').open,true);
  assert.equal(node('#harness-brief').hidden,false);
  assert.equal(node('#harness-build').hidden,true);
  node('#harness-name').value='Research <Agent> "A"';
  node('#harness-idea').value='Compare approaches.\nKeep useful notes.';
  node('#harness-problem').value=JSON.stringify(['ecdsa.fail','v3']);
  context.api=async(route,body)=>{
    assert.equal(route,'/api/harness-workspaces');
    assert.equal(body.name,node('#harness-name').value);
    return {path:'/custom/development/research-agent-a',ready_path:'/custom/ready/research-agent-a/v1'};
  };
  await node('#harness-brief').onsubmit({preventDefault(){}});
  context.api=originalApi;
  assert.equal(node('#harness-brief').hidden,true);
  assert.equal(node('#harness-build').hidden,false);
  assert(node('#harness-flow-step').textContent.includes('2 of 2 · Build'));
  assert(node('#harness-author-guidance').textContent.includes('general-purpose research harness'));
  assert(node('#harness-agent-root').textContent.endsWith('/research-agent-a'));
  const tailored=node('#register-harness-instructions').textContent;
  assert(tailored.includes(JSON.stringify(node('#harness-name').value)));
  assert(tailored.includes(JSON.stringify(node('#harness-idea').value)));
  assert(tailored.includes('"id":"ecdsa.fail","release":"v3","snapshot":"ecdsa-snapshot"'));
  assert(tailored.includes('Do not bundle ECDSA-specific solutions'));
  assert(tailored.includes('/custom/ready/research-agent-a/v1'));
  assert(tailored.includes('do not create another nested harness workspace'));
  assert(tailored.includes('urllib.request.Request'));
  assert(tailored.includes('registered_version'));
  assert(tailored.includes('same harness_id for every later registration'));
  assert(tailored.includes('Check the working directory before editing'));
  assert(node('#harness-registration-status').textContent.includes('Waiting for registration'));
  context.L.registered_harnesses={items:[{
    id:'d'.repeat(32),name:node('#harness-name').value,path:'/custom/ready/research-agent-a/v1',
    workspace_path:'/custom/development/research-agent-a',
    versions:[{version:'v1',path:'/custom/ready/research-agent-a/v1'}],
  }]};
  run('renderHarnessGuide()');
  assert(node('#harness-registration-status').textContent.includes('Registered '));
  assert.equal(node('#harness-flow-done').dataset.harnessId,'d'.repeat(32));
  await run(`iterateHarness("${'d'.repeat(32)}")`);
  assert.equal(node('#harness-agent-root').textContent,'/custom/development/research-agent-a');
  assert.equal(node('#harness-ready-path').textContent,'/custom/ready/research-agent-a/v2');
  assert(node('#register-harness-instructions').textContent.includes('Stable harness ID: '+'d'.repeat(32)));
  assert(node('#register-harness-instructions').textContent.includes('v2'));
  delete context.L.registered_harnesses;
  node('#harness-flow-back').onclick();
  assert.equal(node('#harness-name').value,'Research <Agent> "A"');
  assert.equal(node('#harness-brief').hidden,false);
  node('#harness-problem').value=JSON.stringify(['echo.42','v1']);
  node('#harness-problem').onchange();
  assert.equal(node('#harness-author-guidance').hidden,true);
  assert(!node('#register-harness-instructions').textContent.includes('Requirement for harness authors:'));
  node('#harness-name').value='   ';
  await node('#harness-brief').onsubmit({preventDefault(){}});
  assert.equal(node('#harness-brief').hidden,false,'Whitespace is not a harness name');
  node('#harness-name').value='';
  node('#harness-idea').value='';
  node('#harness-problem').value='';
  run('closeHarnessFlow()');
  assert.equal(node('#new-harness').open,false);

  // Deep links reveal the Harnesses page and retain its selected navigation tab.
  const pages = ['workspace','welcome','problems','harnesses','info','attested','system','quickstart'].map(page=>({dataset:{page}}));
  const nav = ['workspace','welcome','problems','harnesses','attested','system','quickstart','info'].map(name=>({
    dataset:{nav:name}, setAttribute(key,value) { this[key]=value; }, removeAttribute(key) { delete this[key]; },
  }));
  context.document = {querySelectorAll:selector=>selector==='[data-page]'?pages:nav};
  context.S = null;
  vm.runInContext(html.slice(html.indexOf('function showPage()'),html.indexOf("window.addEventListener('hashchange'")),context);
  node('#launch').scrollIntoView=()=>{};
  node('#setup').scrollIntoView=()=>{};
  const attestedLaunch = node('#attested-launch');
  attestedLaunch.tagName='DIALOG';
  attestedLaunch.open=false;
  const macHistory = node('#attested');
  macHistory.closest=()=>pages.find(p=>p.dataset.page==='attested');
  macHistory.scrollIntoView=()=>{};
  context.document.getElementById=id=>id==='attested-launch'?attestedLaunch:id==='attested'?macHistory:null;
  context.location.hash='#attested-launch';
  run('showPage()');
  assert.deepEqual(pages.filter(p=>!p.hidden).map(p=>p.dataset.page),['workspace']);
  assert.equal(attestedLaunch.open,true);
  const launch = html.match(/<form class="launch" id="launch">[\s\S]*?<\/form>/)?.[0] || '';
  const consent = html.match(/<dialog id="attested-launch"[\s\S]*?<\/dialog>/)?.[0] || '';
  assert.match(launch,/<div class="launchactions">\s*<button[^>]*type="submit"[^>]*>Run locally<\/button>\s*<button[^>]*type="button"[^>]*aria-haspopup="dialog"[^>]*>Attested Mac run<\/button>/);
  assert.doesNotMatch(launch,/id="makeattestedrun"/);
  assert.match(consent,/Starts a new run on this Mac\. OpenRSI checks its proof\./);
  assert.match(consent,/Encrypted results and workspace files, proof of execution, and the exact harness source\./);
  assert.match(consent,/Score, model spend, and workspace files\./);
  assert.match(consent,/Source and workspace files stay private and available for OpenRSI review\./);
  assert.match(consent,/aria-describedby="attested-launch-notice attested-launch-blocker" disabled>Run and send to OpenRSI/);
  assert.match(consent,/<a href="#verification-guide">How Mac verification works<\/a>/);
  context.location.hash='#attested';
  run('showPage()');
  assert.equal(attestedLaunch.open,false);
  assert.equal(macHistory.focused,true);
  assert.deepEqual(pages.filter(p=>!p.hidden).map(p=>p.dataset.page),['attested']);
  assert.equal(nav.find(n=>n.dataset.nav==='attested')['aria-current'],'page');
  assert.equal(node('#page-name').textContent,'Mac verification');
  assert.match(html,/<h2>Mac verification <span class="small muted">Experimental<\/span><\/h2>/);
  const redirects = [];
  Object.assign(context.location,{pathname:'/',search:'?view=results'});
  context.history={replaceState:(_state,_title,path)=>redirects.push(path)};
  for (const oldHash of ['attested-verification','attested-mac-verification']) {
    context.location.hash='#'+oldHash;
    run('showPage()');
    assert.deepEqual(pages.filter(p=>!p.hidden).map(p=>p.dataset.page),['attested']);
  }
  assert.deepEqual(redirects,['/?view=results#attested','/?view=results#attested']);
  const resultLinks = html.slice(html.indexOf('class="workspace-links small"'),html.indexOf('class="card workspacequeue"'));
  const moreLinks = html.slice(html.indexOf('id="more-routes"'), html.indexOf('</nav>'));
  assert.doesNotMatch(resultLinks,/Public rerun guide/);
  assert.match(moreLinks,/<a href="https:\/\/github\.com\/Layr-Labs\/openrsi-space\/blob\/main\/docs\/solver-guide\.md#3-submit-for-remote-verification" target="_blank" rel="noopener noreferrer">Public rerun guide ↗<\/a>/);
  const scrolled = [];
  for (const target of ['harnesses','new-harness','harness-help','sandbox-framework']) {
    context.location.hash = '#'+target;
    run('showPage()');
    assert.deepEqual(pages.filter(p=>!p.hidden).map(p=>p.dataset.page),['harnesses']);
    assert.equal(nav.find(n=>n.dataset.nav==='harnesses')['aria-current'],'page');
    assert.equal(node('#new-harness').open,target!=='harnesses');
    if (target!=='harnesses') assert.equal(node('#harness-build').hidden,target==='new-harness');
  }
  assert.equal(node('#harness-help').open,true);
  const registeredId = 'a'.repeat(32);
  context.location.hash='#harness-'+registeredId;
  run('showPage()');
  assert.deepEqual(pages.filter(p=>!p.hidden).map(p=>p.dataset.page),['harnesses']);
  assert.equal(node('#harnesssearch').value,registeredId);
  node('#harnesssearch').value='';
  for (const target of ['','welcome']) {
    context.location.hash = target ? '#'+target : '';
    run('showPage()');
    const page = target || 'workspace';
    assert.deepEqual(pages.filter(p=>!p.hidden).map(p=>p.dataset.page),[page]);
    assert.equal(nav.find(n=>n.dataset.nav===page)['aria-current'],'page');
  }
  node('#first-time-setup').scrollIntoView=()=>{};
  for (const target of ['system','setup','prerequisites','mac-security','mac-setup']) {
    context.location.hash='#'+target;
    run('showPage()');
    assert.deepEqual(pages.filter(p=>!p.hidden).map(p=>p.dataset.page),['system']);
    assert.equal(nav.find(n=>n.dataset.nav==='system')['aria-current'],'page');
  }
  assert(html.includes('id="quickstart"'));
  assert(html.includes('href="#first-time-setup">Set up your system</a>'));
  const navLinks=[...html.matchAll(/href="#([^"]+)" data-nav="([^"]+)"/g)];
  assert(navLinks.every(([,href,page])=>href===page));
  assert.deepEqual(navLinks.map(match=>match[2]),[
    'workspace','problems','harnesses','problem-authoring','attested','system','quickstart','info','welcome',
  ]);
  assert.match(html,/<div class="utilitynav">[\s\S]*?data-nav="attested">Mac verification \(experimental\) <span id="attestedattention"/);
  node('#first-time-setup').scrollIntoView=()=>{};
  node('#first-time-setup').hidden=true;
  context.location.hash='#first-time-setup';
  run('showPage()');
  assert.deepEqual(pages.filter(p=>!p.hidden).map(p=>p.dataset.page),['system']);
  assert.equal(node('#first-time-setup').hidden,false);
  assert(html.includes('data-nav="quickstart"'),'Quickstart has its own tab');
  const infoSections=['verification-guide','server-verification','mac-attestation','openrsi-mac-app','linux-vm',
    'dungeness-sandbox','model-connection-security'];
  context.document.getElementById=id=>infoSections.includes(id)?node('#'+id):null;
  for (const id of infoSections) {
    node('#'+id).closest=()=>({dataset:{page:'info'}});
    node('#'+id).scrollIntoView=()=>scrolled.push(id);
  }
  for (const target of ['info','proof','proofpage',...infoSections]) {
    context.location.hash='#'+target;
    run('showPage()');
    assert.deepEqual(pages.filter(p=>!p.hidden).map(p=>p.dataset.page),['info']);
    assert.equal(nav.find(n=>n.dataset.nav==='info')['aria-current'],'page');
    const expectedAnchor = target==='info' ? 'verification-guide' : infoSections.includes(target) ? target : 'openrsi-mac-app';
    assert.equal(scrolled.at(-1),expectedAnchor);
  }
  const quickstart = html.slice(html.indexOf('id="quickstart"'),html.indexOf('class="systempage"'));
  for (const label of ['Echo 42', 'Return 42', 'model access to None',
    '$0', 'Attested Mac run', 'How Mac verification works']) assert(quickstart.includes(label));
  assert(!quickstart.includes('echo42-attested-request'));
  // Download discovery must work both on first load and after the state has loaded.
  for (const loaded of [false,true]) {
    let rendered = false;
    context.S = loaded ? {} : null;
    context.renderProblems = ()=>{ rendered=true; };
    node('#downloadedonly').checked=true;
    context.location.hash='#echo42';
    run('showPage()');
    assert.deepEqual(pages.filter(p=>!p.hidden).map(p=>p.dataset.page),['problems']);
    assert.equal(node('#problemsearch').value,'echo.42');
    assert.equal(node('#downloadedonly').checked,false);
    assert.equal(rendered,loaded);
  }
  context.S = null;

  // The same harness with two problem configurations appears once.
  let markup = render();
  assert.equal(cards(markup), 2);
  assert(markup.includes('data-use-mac-harness="research"'));
  assert(markup.includes('data-use-mac-harness="echo-smoke"'));
  assert(markup.includes('ECDSA · Version 3') && markup.includes('Echo 42 · Version 1'));
  for (const fact of ['<dt>Model</dt><dd>research-model','<dt>Time limit</dt><dd>120s','<dt>Cost cap</dt><dd>$2','<dt>Run mode</dt><dd>Local evaluation']) assert(markup.includes(fact));
  assert(markup.includes('<dt>Run mode</dt><dd>Attested Mac run'));
  assert(markup.includes('data-use-mac-harness="different-agent">Prepare attested run'));
  assert(!markup.includes('data-use-docker-harness'));
  context.L.registered_harnesses = {items:[
    {id:registeredId,name:'Registered Codex',path:'/agents/codex.zip'},
    {id:'b'.repeat(32),name:'New agent',path:'/agents/new'},
  ]};
  markup=render();
  assert.equal(cards(markup),3,'Registration and matching run profiles share a card');
  assert(markup.includes('Registered Codex') && markup.includes('No saved run settings.'));
  context.L.registered_harnesses.items[0].versions=[
    {version:'v1',path:'/agents/codex.zip'},{version:'v2',path:'/agents/codex-v2'}];
  context.L.registered_harnesses.items[0].path='/agents/codex-v2';
  context.M.profiles.push({id:'research-v2',harness:'/agents/codex-v2',offline:true});
  markup=render();
  assert.equal(cards(markup),3,'Two versions and their profiles share a single harness card');
  assert(markup.includes('Version 2 · Latest') && markup.includes('>Version 1</summary>'));
  assert(markup.includes('data-use-mac-harness="research-v2"'));
  assert(markup.includes('data-iterate-harness="'+registeredId+'"'));
  context.M.profiles.pop();
  node('#harnesssearch').value=registeredId;
  markup=render();
  assert.equal(cards(markup),1);
  assert(markup.includes('data-use-mac-harness="research"'));
  node('#harnesssearch').value='b'.repeat(32);
  markup=render();
  assert.equal(cards(markup),1);
  assert(!markup.includes('data-use-mac-harness'),'Registration alone cannot launch work');
  node('#harnesssearch').value='';
  delete context.L.registered_harnesses;
  context.L.local_enabled = true;
  assert.equal(cards(render()), 3);

  node('#harnesssearch').value = 'research-model';
  markup = render();
  assert.equal(cards(markup), 1);
  assert(markup.includes(' open>'));
  node('#harnesssearch').value = 'no matching harness';
  assert(render().includes('No matching harnesses'));
  node('#harnesssearch').value = '';
  run('harnessExpansion.set("mac:/agents/codex.zip",true)');
  assert(render().includes('data-harness-key="mac:/agents/codex.zip" open>'));

  // Selecting a profile changes the form and route, never the run state.
  const profilesBefore = JSON.stringify(context.M.profiles);
  await run('useHarness("mac","echo-smoke")');
  assert.equal(context.mode, 'mac');
  assert.equal(context.selectedProfile, 'echo-smoke');
  assert.equal(context.location.hash, 'workspace');
  assert.equal(JSON.stringify(context.M.profiles), profilesBefore);
  await run('useHarness("mac","different-agent")');
  assert.equal(node('#macprofile').value,'different-agent');
  assert.equal(context.location.hash,'attested-launch');
  await run('useHarness("docker","local-agent")');
  assert.equal(context.mode, 'local');
  assert.equal(context.selectedDocker, 'local-agent');
  assert.equal(node('#harness').options[0].value, 'local-agent');

  // Failed refreshes and profiles removed during refresh cannot select a stale run.
  context.location.hash = 'harnesses';
  context.refresh = async()=>false;
  await run('useHarness("mac","research")');
  assert.equal(context.location.hash, 'harnesses');
  context.refresh = async()=>{ context.M.profiles=[]; return true; };
  await run('useHarness("mac","research")');
  assert.equal(context.location.hash, 'harnesses');
  context.L.local_enabled = false;
  assert(render().includes('No harnesses yet.'));
  context.M = {configured:false, error:'Host unavailable'};
  render();
  assert.equal(node('#harnessstatus').hidden, false);
  assert.equal(node('#harnessstatus').textContent, 'Mac run settings are unavailable.');

  context.M = {configured:true, profiles:[
    {id:'"><img src=x>', harness:'/agents/<script>', harness_name:'<script>bad()</script>'},
  ]};
  markup = render();
  assert(!markup.includes('<script>') && !markup.includes('<img'));
  assert(markup.includes('&lt;script&gt;'));
  console.log('Harness UI checks passed: navigation, grouping, search, selection without launch, stale profiles, errors, and escaping.');
}
require('node:test')('Harnesses', {timeout: 10_000}, check);
