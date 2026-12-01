const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const html=fs.readFileSync(require('path').join(__dirname,'index.html'),'utf8');
const code=html.slice(html.indexOf('// Problem projects live'),html.indexOf('const problemStorageKey ='));
const escape=html.slice(html.indexOf('const usdFormat ='),html.indexOf('const entry ='));
const cost=html.slice(html.indexOf('function recordedModelCost('),html.indexOf('function runCompletion('));
const storage=new Map(),nodes=new Map(),items=[],calls=[];let copied='',blocked=false,sequence=0;
const $=key=>{if(!nodes.has(key))nodes.set(key,{value:'',textContent:'',innerHTML:'',open:false,hidden:false,dataset:{},focus(){this.focused=true},setAttribute(k,v){this[k]=v},removeAttribute(k){delete this[k]},showModal(){this.open=true},close(){this.open=false;this.onclose?.()},scrollIntoView(){}});return nodes.get(key)};
const ctx=vm.createContext({$,console,crypto:{randomUUID:()=>String(++sequence).padStart(32,'a')},
 location:{hash:'#problems',pathname:'/',search:'',origin:'http://127.0.0.1:8123'},
 L:{storage:{workspace:'/stable workspace'},problem_projects:{items,tools:'/tools'},registered_harnesses:{items:[]}},
 history:{replaceState(a,b,v){ctx.location.hash=v.split('#')[1]?'#'+v.split('#')[1]:''}},showPage(){},
 localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
 navigator:{clipboard:{async writeText(s){copied=s}}},
 async api(path,body){
   calls.push({path,body});
   if(blocked)throw Error('Manager unavailable');
   if(!body)return {items};
   if(path==='/api/problem-project-run')return {};
   assert.equal(path,'/api/problem-projects');
   let p=items.find(i=>i.id===body.project_id || body.request_id && i.request_id===body.request_id);
   if(!p){p={id:'b'.repeat(31)+String(items.length),request_id:body.request_id,checks:[],runs:[],revisions:[],status:'source_needed'};items.push(p)}
   if(body.brief)p.brief=body.brief;if('archived' in body)p.archived=body.archived;
   if(body.path){p.path=body.path;p.status='unchecked';}
   return {project_id:p.id,project:p};
 },async refreshAfterChange(){}});
vm.runInContext(escape+cost+code,ctx);
const run=s=>vm.runInContext(s,ctx),submit=()=>$('#problem-flow-form').onsubmit({preventDefault(){}});
require('node:test')('Problem authoring', {timeout: 10_000}, async()=>{
 $('#create-problem').onclick();run('openProblemFlow()');await submit();assert($('#problem-description').focused);
 $('#problem-description').value='https://yukon-dev.vercel.app/eigenlabs-consensus-fast-full';
 blocked=true;await submit();assert.equal(run('problemFlowStep'),1);assert.match($('#problem-flow-status').textContent,/Could not save/);
 blocked=false;await submit();assert.equal(run('problemFlowStep'),2);assert.equal(items.length,1);
 await $('#problem-copy-brief').onclick();assert.match(copied,/Participants submit harnesses/);assert.match(copied,/Do not infer an x86\/amd64 requirement/);
 assert.match(copied,/beta\/README.md/);assert.match(copied,/create-openrsi-problem\/SKILL.md/);
 assert.match(copied,/script\/problem.py register/);assert.match(copied,/--project-id b/);assert.match(copied,/http:\/\/127.0.0.1:8123/);
 assert.match(copied,/does not require a browser/);assert.match(copied,/Do not bypass an unsupported protected-stage/);
 assert.match(copied,/Do not push, open a PR/);assert.match(copied,/source changes make old checks outdated/);
 assert.match(copied,/git clone git@github.com:Layr-Labs\/openrsi-problems.git '\/stable workspace\/openrsi-problems'\n/);
 assert.match(copied,/register '\/stable workspace\/openrsi-problems\/beta\/new-problem'/);
 assert.equal($('#problem-agent-directory').textContent,'/stable workspace/openrsi-problems');
 assert.equal(run('problemWorkspaceRoot()'),'/stable workspace/openrsi-problems');
 ctx.L.problem_projects.tools='/different/checker';
 assert.equal(run('problemWorkspaceRoot()'),'/stable workspace/openrsi-problems','Changing checker checkout preserves development root');
 await $('#copy-problem-workspace').onclick();
 assert.equal(copied,'/stable workspace/openrsi-problems');
 await $('#problem-copy-brief').onclick();
 await submit();assert.equal(items.length,1);assert(!$('#new-problem').open);assert.equal(ctx.location.hash,'new-problems');
 items[0].brief.name='<img src=x onerror=alert(1)>';await run('refreshProblemProjects()');assert.match($('#problem-draft-list').innerHTML,/&lt;img/);
 assert(!$('#problem-draft-list').innerHTML.includes('<img'));assert(!$('#draft-test-start').disabled);
 assert.match($('#registered-problem-versions').innerHTML,/Not registered yet/);
 await $('#problem-drafts').onclick({target:{closest(){return {dataset:{draftRegister:items[0].id}}}}});
 assert.equal(ctx.location.hash,'problem-local-registration');
 assert($('#problem-registration-dialog').open);
 $('#problem-registration-close').onclick();
 assert(!$('#problem-registration-dialog').open);
 $('#draft-register-path').value='/problem/source';
 run('renderProblemRegistration()');
 assert.equal($('#draft-register-path').value,'/problem/source','Polling preserves a folder being entered');
 const beforeRegister=items.length;
 blocked=true;
 await $('#draft-register-form').onsubmit({preventDefault(){}});
 assert(!items[0].path);
 assert.equal($('#draft-register-path').value,'/problem/source');
 assert.match($('#draft-register-message').textContent,/Manager unavailable/);
 blocked=false;
 const callCount=calls.length;
 await $('#draft-register-form').onsubmit({preventDefault(){}});
 assert.equal(items.length,beforeRegister);
 assert.equal(items[0].path,'/problem/source');
 assert.deepEqual(calls.slice(callCount).map(c=>c.path),['/api/problem-projects']);
 assert.equal(calls.at(-1).body.project_id,items[0].id);
 assert.equal($('#draft-register-submit').disabled,true);
 assert.equal($('#draft-register-path').readOnly,true);
 assert.match($('#draft-register-message').textContent,/Tests and publication are separate/);
 assert.match($('#problem-draft-list').innerHTML,/Source folder/);
 assert.match($('#problem-draft-list').innerHTML,/data-step="1" aria-current="step"/);
 assert.match($('#problem-draft-list').innerHTML,/Not checked/);
 assert(!$('#problem-draft-list').innerHTML.includes('data-draft-register'));
 const event={target:{closest(){return {dataset:{archiveProblemDraft:items[0].id}}}}};
 await $('#problem-drafts').onclick(event);assert(items[0].archived);
 assert(!$('#problem-draft-list').innerHTML.includes(items[0].id));
 assert(!$('#archived-problem-drafts').hidden);
 assert.match($('#archived-problem-draft-list').innerHTML,/>Restore<\/button>/);
 await $('#problem-drafts').onclick(event);
 assert(!items[0].archived);
 assert($('#archived-problem-drafts').hidden);
 assert(!html.includes('id="draft-handoff"'));
 ctx.location.hash='#available-problems';run('showProblemView()');assert(!$('#available-problems').hidden);
 items.push({id:'f'.repeat(32),brief:{name:'Imported'},path:'/local/problem',checks:[],runs:[],status:'unchecked'});
 await run('refreshProblemProjects()');
 assert.match(copied,/--handoff/);
 assert.match(html,/aria-label="Import problem">Import<\/button>/);
 assert.match(copied,/docs\/importing.md/);
 assert.match(copied,/REUSE THE ECDSA FAIL PATTERN/);
 assert.match(copied,/Resume checks through the authoring CLI/);
 assert(!html.includes('data-draft-check'));
 $('#problem-use-example').onclick();assert.match($('#problem-description').value,/problems\/ecdsa.fail/);
 assert.match(html,/<section class="card" id="new-problems">/);
 assert(html.indexOf('id="available-problems"') < html.indexOf('id="new-problems"'));
 assert.match(html,/<h2>Import a problem<\/h2>/);
 assert.match(html,/<nav class="navigation"[^>]*>[\s\S]*?<a href="#problem-authoring" data-nav="problem-authoring">Create problem<\/a>[\s\S]*?<\/nav>/);
 assert.match(html,/<div id="problem-authoring" data-page="problem-authoring" hidden>/);
 assert.match(html,/<section class="card" id="problem-harness-test">/);
 assert(!html.includes('id="workspace-draft-test"'));
 assert.match(copied,/Create problem → Try a harness/);
 assert.match(copied,/does not need to repeat the import/);
 assert.match(copied,/normal permission request/);
 assert.match(copied,/a source checkout containing a button does not prove/);
 const failed=items[0];failed.archived=false;failed.path='/problem/source';failed.status='failed';
 failed.checks=[{id:'c'.repeat(32),directory:'/checks/last',report_path:'/checks/last/report.json',report:{error:'Docker info failed: permission denied while connecting to docker.sock',checks:[]}}];
 await run('refreshProblemProjects()');
 assert.match($('#problem-draft-list').innerHTML,/Check blocked · Docker unavailable/);
 assert.match($('#problem-draft-list').innerHTML,/Open Docker, then continue with your agent/);
 assert(!$('#problem-draft-list').innerHTML.match(/<h3>[^<]*permission denied/));
 await $('#problem-drafts').onclick({target:{closest(){return {dataset:{problemDraft:failed.id}}}}});
 assert($('#new-problem').open);
 assert.equal(run('problemFlowStep'),2);
 await $('#problem-copy-brief').onclick();
 assert.match(copied,/Latest check evidence directory: \/checks\/last/);
 assert.match(copied,/Report: \/checks\/last\/report.json/);
 assert.match(copied,/This draft already has source at \/problem\/source/);
 assert.match(copied,/register '\/problem\/source'/);
 assert.match($('#problem-draft-list').innerHTML,/<summary>Source folder<\/summary><code>\/problem\/source<\/code>/);
 assert.match(copied,/Do not restart the import or create another project/);
 assert.match(copied,/FINISH WITH A CLEAR HANDOFF/);
 assert(!copied.includes('Attach agent handoff'));
 assert.match(copied,/\/api\/problem-project-import/);
 assert.match(copied,/local_complete is true/);
 assert.match(copied,/Not complete: REASON. Next: ONE ACTION/);
 assert(!html.includes('Copy repair instructions'));
 assert(!html.includes('data-draft-repair'));
 failed.status='ready';failed.runnable=true;failed.local_complete=true;
 failed.checks[0].report={passed:true,checks:[{name:'reference-harness',passed:true,attempts:[{status:'evaluated',score:0},{status:'evaluated',score:0}]}],verification_gaps:['<publication review>']};
 await run('refreshProblemProjects()');
 assert.match($('#problem-draft-list').innerHTML,/Local checks passed/);
 assert.match($('#problem-draft-list').innerHTML,/Try a harness or prepare a pull request for review/);
 assert.match($('#problem-draft-list').innerHTML,/First score 0/);
 assert.match($('#problem-draft-list').innerHTML,/Try a harness/);
 for(const removed of ['Runtime compatibility','Mac attestation: untested','Remote review/publication','Publication review notes','Latest check report','<summary>Brief']) {
   assert(!$('#problem-draft-list').innerHTML.includes(removed),removed+' is removed from draft cards');
 }
 assert(!html.includes('Still needed before publication'));
 assert.match($('#problem-draft-list').innerHTML,/>Continue with your agent<\/button>/);
 failed.runs=[{id:'latest-run',state:'failed',directory:'/runs/latest',report_path:'/runs/latest/report.json',
   request:{harness_path:'/harness/experiment'},report:{result:{status:'invalid',reason:'missing_answer'},error:'Candidate failed'}}];
 await $('#problem-drafts').onclick({target:{closest(){return {dataset:{problemDraft:failed.id}}}}});
 await $('#problem-copy-brief').onclick();
 assert.match(copied,/Latest harness test: failed/);
 assert.match(copied,/Harness test report: \/runs\/latest\/report.json/);
 assert.match(copied,/Candidate failed/);
 blocked=true;
 await $('#problem-drafts').onclick({target:{closest(){return {dataset:{problemDraft:failed.id}}}}});
 assert.match($('#problem-copy-status').textContent,/last loaded records/);
 blocked=false;
 $('#new-problem').close();
 failed.local_complete=false;failed.outdated=true;
 await run('refreshProblemProjects()');
 assert(!$('#problem-draft-list').innerHTML.includes('Local checks passed'));
 assert.match($('#problem-draft-list').innerHTML,/Previous source:/);
 ctx.evidenceDraft={source_sha256:'current',checks:[],runs:[]};
 let evidence=run('draftEvidence(evidenceDraft)');
 assert.match(evidence,/Evaluator checks<\/dt><dd>Not run/);
 assert.match(evidence,/No reference attempts recorded/);
 ctx.evidenceDraft.checks=[{state:'queued'}];
 assert.match(run('draftEvidence(evidenceDraft)'),/Evaluator checks<\/dt><dd>In progress/);
 const report={source_sha256:'current',passed:true,publication_ready:true,
   runtime:{backend:'docker',os:'linux',architecture:'arm64',execution_mode:'emulated'},compatibility:{passed:true},
   checks:[
     {name:'valid-example',passed:true,attempts:[{status:'evaluated',score:0},{status:'evaluated',score:0}]},
     {name:'invalid-example',passed:true,attempts:[{status:'invalid',reason:'wrong_answer'}]},
     {name:'missing-candidate',passed:true,attempts:[{status:'invalid',reason:'candidate_missing'}]},
     {name:'reference-harness',passed:true,attempts:[{status:'evaluated',score:0},{status:'evaluated',score:0}]},
   ]};
 ctx.evidenceDraft.checks=[{id:'check',state:'passed',report}];
 ctx.evidenceDraft.runs=[
   {id:'new-run',state:'failed',request:{harness_path:'/harnesses/my-harness'},report:{
     source_sha256:'current',model:'none',started_at:100,finished_at:112,
     result:{status:'invalid',reason:'candidate_missing'},error:'Harness <failed>'}},
   {id:'old-run',state:'passed',report:{source_sha256:'old',result:{status:'evaluated',score:5}}},
 ];
 evidence=run('draftEvidence(evidenceDraft)');
 assert.match(evidence,/Current source: 3 of 3 passed/);
 assert.match(evidence,/Current source: 2 reference attempts · First score 0/);
 assert.match(evidence,/missing-candidate/);
 assert.match(evidence,/my-harness/);
 assert.match(evidence,/Harness &lt;failed&gt;/);
 assert.match(evidence,/\$0\.00 model cost/);
 assert.match(evidence,/12s total/);
 assert.match(evidence,/Cost not recorded/);
 assert.match(evidence,/Previous source · old-run<\/small>/);
 ctx.evidenceDraft.runs[1].report.usage={normalized_usd:0.125};
 assert.match(run('draftEvidence(evidenceDraft)'),/\$0\.125 model cost/);
 report.checks[0].passed=false;report.checks[0].name='<failed fixture>';
 assert.match(run('draftEvidence(evidenceDraft)'),/2 of 3 passed/);
 assert.match(run('draftEvidence(evidenceDraft)'),/&lt;failed fixture&gt;/);
 ctx.evidenceDraft.source_sha256='changed';ctx.evidenceDraft.outdated=true;
 evidence=run('draftEvidence(evidenceDraft)');
 assert.match(evidence,/Previous source: 2 of 3 passed/);
 assert(!evidence.includes('Current source'));
 ctx.evidenceDraft.source_error='Missing source';
 assert.equal(run("draftReportScope(evidenceDraft,{source_sha256:'changed'})"),'Source unavailable');
 assert.equal(run('draftReportScope({}, {})'),'Source not confirmed');
 assert.equal((run('problemMilestones({})').match(/class="done"/g)||[]).length,0,'A brief completes no milestone');
 assert.equal((run('problemMilestones({path:"/source",local_complete:false})').match(/class="done"/g)||[]).length,0,'Registering source stays within ongoing local development');
 assert.equal((run('problemMilestones({path:"/source",local_complete:true,publication_ready:true})').match(/class="done"/g)||[]).length,1,'Checks never establish remote publication');
 assert.match(run('problemMilestones({path:"/source",local_complete:true})'),/Review on GitHub/);
 for(const [draft,step,name] of [
   [{},1,'Develop locally'],
   [{path:'/source',status:'running'},1,'Develop locally'],
   [{path:'/source',status:'failed'},1,'Develop locally'],
   [{local_complete:true},1,'Develop locally'],
   [{path:'/source',local_complete:true},2,'Publish remotely'],
   [{path:'/source',local_complete:true,outdated:true},1,'Develop locally'],
   [{path:'/source',local_complete:true,source_error:'Missing folder'},1,'Develop locally'],
 ]) {
   ctx.milestoneDraft=draft;
   const milestones=run('problemMilestones(milestoneDraft)');
   assert.equal((milestones.match(/aria-current="step"/g)||[]).length,step===1?1:0,'Only the local stage reports live progress');
   assert(milestones.includes(`<strong>${name}</strong>`));
   assert(milestones.includes(step===1?'class="current" data-step="1" aria-current="step"':'class="done" data-step="1"'));
   const states=[...milestones.matchAll(/<li class="(done|current|pending)" data-step="(\d)"/g)];
   assert.deepEqual(states.map(m=>m[1]),[step===1?'current':'done','pending'],'Checkmarks only precede the current step');
   const annotations=[...milestones.matchAll(/class="milestone-status">([^<]+)</g)];
   assert.equal(annotations.length,1,'An external review has no inferred status');
   assert(milestones.includes('<strong>Publish remotely</strong>'),'All milestone titles use the same presentation');
 }
 assert(!run('problemMilestones({archived:true})').includes('You are here'));
 assert(!run('problemMilestones({archived:true})').includes('aria-current="step"'));
 $('#draft-register-project').value=failed.id;
 run('renderProblemRegistration()');
 const beforeCopy=calls.length;
 await $('#draft-register-copy').onclick();
 assert.equal(calls.length,beforeCopy,'Copying registration instructions does not mutate the manager or start tests');
 assert.match(copied,/POST \/api\/problem-projects with project_id and path/);
 assert(copied.includes("--project-id '"+failed.id+"'"));
 assert.match(copied,/register '\/problem\/source'/);
 assert.match(copied,/--project '\/different\/checker'/);
 assert.match(copied,/--manager 'http:\/\/127.0.0.1:8123'/);
 assert.match(copied,/registration does not mean tests passed/);
 assert.equal($('#draft-register-agent-prompt').textContent,copied);
 const writeClipboard=ctx.navigator.clipboard.writeText;
 ctx.navigator.clipboard.writeText=async()=>{throw Error('Clipboard unavailable')};
 await $('#draft-register-copy').onclick();
 assert($('#draft-register-agent-preview').open);
 assert.match($('#draft-register-copy-status').textContent,/Select and copy/);
 ctx.navigator.clipboard.writeText=writeClipboard;
 $('#draft-register-project').value='';
 run('renderProblemRegistration()');
 assert($('#draft-register-copy').disabled);
 assert.equal($('#draft-register-agent-prompt').textContent,'Choose a problem above.');
 assert.match(run('problemRegistrationPrompt({id:"new-draft",brief:{name:"New problem"}})'),/register "\$PROBLEM_SOURCE"/);
 assert.match(html,/<details id="draft-register-manual">/);
 assert(html.indexOf('id="draft-register-copy"')<html.indexOf('id="draft-register-manual"'));
 assert(!html.includes('<select id="draft-register-project"'),'Registered version list replaces the dropdown');
 const registrationDialog=html.match(/<dialog id="problem-registration-dialog"[\s\S]*?<\/dialog>/)?.[0];
 assert(registrationDialog);
 assert.match(registrationDialog,/<h2 id="problem-registration-title">How to register<\/h2>/);
 assert.match(registrationDialog,/id="draft-register-copy"/);
 assert.match(registrationDialog,/id="draft-register-manual"/);
 const registrationCard=html.match(/<section class="card" id="problem-local-registration">[\s\S]*?<\/section>/)?.[0];
 assert(!registrationCard.includes('id="problem-registration-help"'));
 failed.source_sha256='latest-source';
 failed.revisions=[
   {revision:1,source_sha256:'old-source',saved_at:100},
   {revision:2,source_sha256:'latest-source',saved_at:200},
 ];
 run('renderProblemRegistration()');
 let versions=$('#registered-problem-versions').innerHTML;
 assert.match(versions,/Version 1/);
 assert.match(versions,/Version 2/);
 assert(versions.indexOf('Version 2')<versions.indexOf('Version 1'),'Newest registration first');
 assert.match(versions,/Current source/);
 assert.match(versions,/&lt;img/);
 assert(!versions.includes('<img'));
 const beforeDialog=calls.length;
 await $('#registered-problem-versions').onclick({target:{closest(){return {dataset:{registrationProject:failed.id}}}}});
 assert($('#problem-registration-dialog').open);
 assert.equal(calls.length,beforeDialog,'Opening registration does not register or start tests');
 assert.equal($('#draft-register-project').value,failed.id);
 assert($('#draft-register-copy').focused);
 assert($('#draft-register-submit').disabled,'Unchanged source is already registered');
 failed.source_sha256='edited-source';
 run('renderProblemRegistration()');
 assert(!$('#draft-register-submit').disabled,'Edited source can be registered on the same project');
 assert.equal($('#draft-register-submit').textContent,'Register current version');
 assert.match($('#registered-problem-versions').innerHTML,/unregistered changes/);
 assert($('#draft-register-path').readOnly,'Existing source folder cannot be replaced');
 const beforeUpdate=calls.length;
 await $('#draft-register-form').onsubmit({preventDefault(){}});
 assert.deepEqual(calls.slice(beforeUpdate).map(c=>c.path),['/api/problem-projects']);
 assert.equal(calls.at(-1).body.project_id,failed.id);
 assert.equal(calls.at(-1).body.path,'/problem/source');
 assert.equal(failed.revisions.length,2,'Rendering never invents registered revisions');
 failed.archived=true;
 run('renderProblemRegistration()');
 assert(!$('#registered-problem-versions').innerHTML.includes('Version 1'),'Archived problems are hidden from registered versions');
 assert(!$('#registered-problem-versions').innerHTML.includes('Archived'));
 failed.archived=false;
 const pages=['problems','problem-authoring','workspace','welcome'].map(page=>({dataset:{page}}));
 const nav=pages.map(p=>({dataset:{nav:p.dataset.page},setAttribute(k,v){this[k]=v},removeAttribute(k){delete this[k]}}));
 const anchors=new Map(['problem-authoring','new-problems','local-drafts','problem-harness-test'].map(id=>[id,{
   closest:()=>pages[1],scrollIntoView(){this.scrolled=true},focus(){this.focused=true},
 }]));
 ctx.S=null;
 ctx.document={querySelectorAll:s=>s==='[data-page]'?pages:nav,getElementById:id=>anchors.get(id)};
 vm.runInContext(html.slice(html.indexOf('function showPage()'),html.indexOf("window.addEventListener('hashchange'")),ctx);
 for(const target of ['problem-authoring','new-problems','local-drafts','new-problem','problem-project-'+failed.id,'problem-local-registration','problem-harness-test','workspace-draft-test']) {
   ctx.location.hash='#'+target;run('showPage()');
   assert.deepEqual(pages.filter(p=>!p.hidden).map(p=>p.dataset.page),['problem-authoring'],target);
   assert.equal(nav[1]['aria-current'],'page');
   assert.equal($('#page-name').textContent,'Create problem');
 }
 assert.equal(ctx.location.hash,'#problem-harness-test');
 assert(anchors.get('problem-harness-test').scrolled);
 ctx.location.hash='#new-problem';run('showPage()');$('#problem-flow-close').onclick();
 assert.equal(ctx.location.hash,'#problem-authoring','Closing the import returns to the authoring tab');
 ctx.location.hash='#available-problems';run('showPage()');
 assert.deepEqual(pages.filter(p=>!p.hidden).map(p=>p.dataset.page),['problems']);
 failed.archived=false;failed.runnable=false;failed.outdated=false;
 failed.revisions=[{revision:2,source_sha256:'registered'}];failed.source_sha256='changed';
 failed.checks=[{state:'failed',report:{error:'Image export exceeded its deadline or 16 GiB staging limit.'}}];
 run(`renderDraftWorkspace('${failed.id}')`);
 assert.match($('#draft-test-project').innerHTML,/Version 2/);
 assert.match($('#draft-test-readiness').textContent,/Source changed.*Register the update/);
 assert(!$('#draft-test-start').disabled,'Blocked actions must explain the reason rather than being inert');
 const beforeBlocked=calls.length;await $('#draft-test-start').onclick();
 assert.equal(calls.length,beforeBlocked,'A blocked click must not launch a run');
 assert.match($('#draft-test-readiness').textContent,/Source changed.*Register the update/);
 $('#draft-test-continue').onclick();assert($('#new-problem').open);
 failed.runnable=true;failed.source_sha256='registered';
 $('#draft-test-project').value=failed.id;$('#draft-test-time').value='20';
 await $('#draft-test-start').onclick();
 assert.equal(calls.at(-1).path,'/api/problem-project-run');
 assert.equal(calls.at(-1).body.max_cost_microusd,0);
 assert.equal(calls.at(-1).body.max_elapsed_ms,1200000);
 assert.equal(calls.at(-1).body.access,'none');
 assert(!('model' in calls.at(-1).body));
 assert(html.includes('id="draft-test-access"'));
 ctx.L.problem_projects.local_access=[{id:'none',label:'None',provider:'none'},{id:'codex',label:'Codex',provider:'openai-chatgpt'}];
 ctx.L.problem_projects.local_models=[{name:'gpt-6.2-sol',label:'GPT-6.2 Sol',family:'OpenAI',efforts:['medium','high'],default_effort:'medium'}];
 $('#draft-test-access').value='codex';$('#draft-test-budget').value='3';run('renderDraftModels()');
 assert.equal($('#draft-test-model').value,'gpt-6.2-sol');assert(!$('#draft-test-budget').disabled);
 await $('#draft-test-start').onclick();assert.equal(calls.at(-1).body.access,'codex');assert.equal(calls.at(-1).body.max_cost_microusd,3000000);
 assert.equal(calls.at(-1).body.model.name,'gpt-6.2-sol');
 blocked=true;await $('#draft-test-start').onclick();const retry=calls.at(-1).body.request_id;
 blocked=false;await $('#draft-test-start').onclick();assert.equal(calls.at(-1).body.request_id,retry,'Uncertain retries reuse their request ID');
 assert(!html.includes('Choose a checked draft'));
 assert(!html.includes('Offline Docker test ·'));
 assert(html.includes('Docker runs and scores the harness locally. The Mac app enables verification.'));
 ctx.L.problem_projects.starter_harnesses=[
   {name:'Codex Stock',path:'/stock/codex/v1',family:'OpenAI'},
   {name:'Claude Code Stock',path:'/stock/claude/v1',family:'Anthropic'}];
 ctx.L.registered_harnesses.items=[{name:'Codex Stock',versions:[{path:'/stock/codex/v1',version:'v1'}]}];
 run('renderDraftWorkspace()');
 assert.match($('#draft-test-harness').innerHTML,/Stock harnesses/);
 assert.equal(($('#draft-test-harness').innerHTML.match(/value="\/stock\/codex\/v1"/g)||[]).length,1);
 $('#draft-test-harness').value='/stock/codex/v1';
 $('#draft-test-access').value='none';
 $('#draft-test-harness').onchange();
 assert.equal($('#draft-test-access').value,'codex');
 assert($('#draft-model-controls').open);
 run('renderDraftWorkspace()');
 assert.equal($('#draft-test-harness').value,'/stock/codex/v1','Polling preserves the selected starter');
 $('#draft-test-harness').value='/stock/claude/v1';
 $('#draft-test-harness').onchange();
 assert.equal($('#draft-test-access').value,'none');
 const beforeWrongAccess=calls.length;
 await $('#draft-test-start').onclick();
 assert.equal(calls.length,beforeWrongAccess);
 assert.match($('#draft-test-message').textContent,/Anthropic model access/);
 ctx.L.problem_projects.local_access.push({id:'claude',label:'Claude login',provider:'claude-subscription'});
 ctx.L.problem_projects.local_models.push({name:'claude-sonnet-5-5',label:'Sonnet',family:'Anthropic',efforts:['high'],default_effort:'high'});
 $('#draft-test-harness').onchange();
 assert.equal($('#draft-test-access').value,'claude');
 await $('#draft-test-start').onclick();
 assert.equal(calls.at(-1).body.harness_path,'/stock/claude/v1');
 assert.equal(calls.at(-1).body.access,'claude');
 assert.equal(calls.at(-1).body.model.name,'claude-sonnet-5-5');
 console.log('Persistent drafts, registration dialogs, visible registered versions and actionable run blockers passed.');
});
