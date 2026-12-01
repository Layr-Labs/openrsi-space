// Different problem versions must never share chart series or legend counts.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname,'index.html'),'utf8');
const nodes = new Map();
const $ = key => {
  if (!nodes.has(key)) nodes.set(key,{
    value:'',innerHTML:'',textContent:'',style:{},clientWidth:900,clientHeight:280,open:false,hidden:false,
    setAttribute(name,value){this[name]=value;},addEventListener(){},
    getBoundingClientRect:()=>({left:0,top:0,width:900}),
  });
  return nodes.get(key);
};
const context = vm.createContext({
  $,esc:String,fmtUsd:String,fmtDur:String,
  isMac:()=>true,isAttestedRun:r=>r.attested,sortKey:'created',sortDir:-1,
  problemTitle:p=>p.title || p.id,
  M:{problems:[{id:'echo.42',release:'v1',title:'Echo 42'},
    {id:'ecdsa.fail',release:'v2',title:'ECDSA Fail'},
    {id:'ecdsa.fail',release:'v3',title:'ECDSA Fail'},
    {id:'ecdsa.fail',release:'v4',title:'ECDSA Fail'}]},
  S:{runs:[]},hidden:new Set(),selected:null,
});
vm.runInContext(
  html.slice(html.indexOf('const fmtB ='),html.indexOf('const usdFormat ='))+
  html.slice(html.indexOf('const esc ='),html.indexOf('const entry ='))+
  html.slice(html.indexOf('function macRun('),html.indexOf('// Problem projects live in the manager'))+
  html.slice(html.indexOf('function groupColors('),html.indexOf('function refresh()'))+
  html.slice(html.indexOf('const chartProblemKey ='),html.indexOf('async function loadLog('))+
  html.slice(html.indexOf('const legendGroups ='),html.indexOf("$('#logclose').onclick")),context);
const run = code => vm.runInContext(code,context,{timeout:1000});
const fixture = (id,problem_id,problem_release,group,score) => ({
  id,problem_id,problem_release,group,best:score,created:'2026-11-17',spend:2,duration_s:30,
  curve:[{score,usd:2,t:30}],
});
const key = (id,release) => JSON.stringify([id,release]);
// Equal offline scores need a separate mark per attempt, even with chart filters closed.
context.S.runs = Array.from({length:8}, (_, i)=>({
  ...fixture(`echo-${i+1}`,'echo.42','v1','Return 42',1),
  created:`2026-11-24T10:00:0${i}Z`,spend:0,curve:[{score:1,usd:0,t:30}],
  ...(i===0 || i===2 ? {best:null,curve:[]} : {}),
})).reverse();
$('#macproblem').value=key('echo.42','v1');
$('#chartaxis').value='run';
run('renderChart()');
const offlinePoints = [...$('#chart').innerHTML.matchAll(/<circle cx="([^"]+)" cy="([^"]+)"/g)];
assert.equal(offlinePoints.length,6);
assert.equal(new Set(offlinePoints.map(point=>point[1])).size,6,'Each scored run has a separate horizontal position');
assert.equal(new Set(offlinePoints.map(point=>point[2])).size,1,'Equal scores stay aligned');
assert.match($('#chartcount').textContent,/6 of 8 runs scored/);
assert.equal($('#chart-details').hidden,true);
$('#chart').onclick({clientX:Number(offlinePoints[0][1]),clientY:Number(offlinePoints[0][2])});
assert.equal(context.selected,'echo-2','Runs use start order, with gaps for missing scores');
assert.match($('#hist tbody').innerHTML,/data-row="echo-2" class="sel"[\s\S]*?class="run-number">#2</);
assert.match($('#hist tbody').innerHTML,/data-row="echo-3"[\s\S]*?class="run-number">#3<[\s\S]*?>No score</);
context.S.runs[1].created=context.S.runs[0].created;
run('renderChart();renderTable()');
assert.ok($('#hist tbody').innerHTML.indexOf('data-row="echo-8"')<$('#hist tbody').innerHTML.indexOf('data-row="echo-7"'),
  'Runs with the same start time use the chart order in history');
context.selected=null;
const withoutSpend = run(`macRun({id:'raw-run-id',run_name:'/private/generated-name',
  harness_name:'Experiment',status:'completed',problem_id:'ecdsa.fail',problem_release:'v3',
  created_at:10,finished_at:10,evaluation:{status:'evaluated',score:{score:0}}})`);
assert.equal(withoutSpend.best,0);
assert.equal(withoutSpend.curve.length,1);
assert.equal(withoutSpend.curve[0].usd,null);
assert.equal(withoutSpend.curve[0].t,0);
const withoutTime = run(`macRun({id:'no-time',status:'completed',problem_id:'ecdsa.fail',
  problem_release:'v3',created_at:10,harness_name:'Experiment',
  evaluation:{status:'evaluated',score:{score:10}},usage:{normalized_usd:0}})`);
assert.equal(withoutTime.curve.length,1);
assert.equal(withoutTime.curve[0].usd,0);
assert.equal(withoutTime.curve[0].t,null);
const comparisonCost = (input, usage, extra={}) => run(`macRun(${JSON.stringify({
  backend:'docker',status:'completed',inputs:{model:input},usage,...extra,
})})`);
const pendingCost = comparisonCost({name:'Model'},{normalized_usd:0,budget_usd:2,model_accounting_state:'pending'});
assert.equal(pendingCost.spend,null);
assert.equal(pendingCost.spend_reference,false);
assert.equal(comparisonCost({name:'Model'},{model_usd:0,normalized_usd:0}).spend,null);
assert.equal(comparisonCost({name:'Model'},{model_usd:2,model_accounting_state:'settled'}).spend_reference,false);
assert.equal(comparisonCost({name:'Model'},{normalized_usd:1,budget_usd:2,model_accounting_state:'settled'}).spend,1);
assert.equal(comparisonCost(null,{normalized_usd:0}).spend,0);
assert.equal(comparisonCost({provider:'none',name:'none',reasoning_effort:'none'},{model_usd:0,normalized_usd:0,model_requests:0}).spend_reference,true);
assert.equal(comparisonCost(null,{normalized_usd:0},{result_locked:true}).spend,null);
assert.equal(run('recordedModelCost({normalized_usd:0.125},false).amount'),0.125);
context.S.runs=[
  fixture('echo','echo.42','v1','Shared harness',0),
  fixture('old','ecdsa.fail','v2','Shared harness',100),
  fixture('new','ecdsa.fail','v3','Shared harness',200),
  fixture('new2','ecdsa.fail','v3','Shared harness',300),
  fixture('unlabeled',undefined,undefined,'Unknown problem',1),
];
Object.assign(context.S.runs[3],{attested:true,accepted:true,verification:'Accepted'});
const sealed = run(`macRun({id:'sealed',attested:true,verification:'ready_to_submit',result_locked:true,status:'completed',
  problem_id:'ecdsa.fail',problem_release:'v3',harness_name:'Sealed harness',
  evaluation:{status:'evaluated',score:{score:999}},usage:{normalized_usd:1}})`);
assert.equal(sealed.problem_id,'ecdsa.fail');
assert.equal(sealed.problem_release,'v3');
assert.equal(sealed.best,null);
assert.equal(sealed.spend,null);
assert.equal(sealed.curve.length,0);
context.S.runs.push(sealed);
$('#macproblem').value=key('ecdsa.fail','v3');
$('#yrange').value='all';
$('#chart').clientWidth=0;
const lastVisiblePlot = $('#chart').innerHTML;
run('renderChart()');
assert.equal($('#chart').innerHTML,lastVisiblePlot);
$('#chart').clientWidth=720;
run('renderChart();renderTable()');
assert.match($('#chartcount').textContent,/2 of 3 runs scored/);
assert.match($('#chart').innerHTML,/x2="704"/);
assert.match($('#hist tbody').innerHTML,/Sealed harness[\s\S]*?>Locked</);
const scopedHistoryMarkup = $('#hist tbody').innerHTML;
assert.match(scopedHistoryMarkup.match(/<tr data-row="new"[^>]*>.*?<\/tr>/)?.[0] || '',/<div class="small muted">Local<\/div>/);
assert.match(scopedHistoryMarkup.match(/<tr data-row="new2"[^>]*>.*?<\/tr>/)?.[0] || '',/<div class="small muted">Mac verification · Accepted<\/div>/);
assert.match(scopedHistoryMarkup.match(/<tr data-row="sealed"[^>]*>.*?<\/tr>/)?.[0] || '',/Mac verification · Ready to submit[\s\S]*?>Locked</);
assert.doesNotMatch($('#hist tbody').innerHTML,/999|>100<|Unknown problem/);
assert.match($('#summary').textContent,/Spend unknown for 1 run/);
assert.equal($('#history-scope').hidden,false);
$('#history-all-versions').checked=true;
run('renderTable()');
assert.match($('#hist tbody').innerHTML,/>100<|Unknown problem/);
$('#history-all-versions').checked=false;
$('#chart').clientWidth=900;
$('#chartaxis').value='spend';
$('#chartaxis').onchange();
assert.equal($('#chart-details').hidden,false);
assert.equal($('#chartproblem').value,key('ecdsa.fail','v3'));
assert.equal(($('#chart').innerHTML.match(/<circle /g)||[]).length,2);
assert.match($('#legend').innerHTML,/Local · Shared harness \(1\)/);
assert.match($('#legend').innerHTML,/Mac verification · Shared harness \(1\)/);
const plottedColors=[...$('#chart').innerHTML.matchAll(/<circle [^>]*fill="([^"]+)"/g)].map(match=>match[1]);
assert.equal(new Set(plottedColors).size,2,'Local and attested runs of the same harness need distinct colors');
assert.doesNotMatch($('#legend').innerHTML,/Unknown problem|Sealed harness/);
assert.equal($('#chartscope').textContent,'1 older run has no recorded problem and is omitted.');
assert.match($('#chart')['aria-label'],/ECDSA Fail · Version 3/);
assert.equal($('#chartcount').textContent,'2 plotted · 1 unscored');
// Polling identical data must preserve controls while a click is in progress.
let legendMarkup=$('#legend').innerHTML,legendWrites=0;
Object.defineProperty($('#legend'),'innerHTML',{get:()=>legendMarkup.replaceAll(' checked>',' checked="">'),set:value=>{legendWrites++;legendMarkup=value;}});
run('renderChart()');
assert.equal(legendWrites,0);
run("hidden.add(chartGroupKey(S.runs.find(r=>r.id==='new')));renderChart()");
assert.equal($('#chartcount').textContent,'1 plotted · 1 hidden · 1 unscored');
const attestedPoint=$('#chart').innerHTML.match(/<circle cx="([^"]+)" cy="([^"]+)"/);
$('#chart').onmousemove({clientX:Number(attestedPoint[1]),clientY:Number(attestedPoint[2])});
assert.match($('#tip').innerHTML,/Mac verification/);
assert.match($('#tip').innerHTML,/300.*Shared harness/);
assert.doesNotMatch($('#tip').innerHTML,/new2/);

$('#legnone').onclick();
assert.match($('#chart').innerHTML,/Select runs to plot/);
assert.equal($('#chartcount').textContent,'0 plotted · 2 hidden · 1 unscored');
$('#legall').onclick();
assert.equal(($('#chart').innerHTML.match(/<circle /g)||[]).length,2);

// Selection survives polling, and changing versions clears old hover handlers.
$('#chartproblem').value=key('ecdsa.fail','v4');
$('#chartproblem').onchange();
assert.match($('#chart').innerHTML,/No runs yet/);
assert.equal($('#chart').onmousemove,null);
assert.equal($('#tip').style.display,'none');
assert.equal($('#legend').innerHTML,'');
assert.equal($('#chartcount').textContent,'0 plotted');
run('renderChart()');
assert.equal($('#chartproblem').value,key('ecdsa.fail','v4'));
assert.match($('#summary').textContent,/No runs for this version/);

// A score is observed with either input missing, but each plot needs its own recorded input.
context.S.runs.push(withoutSpend,withoutTime);
$('#chartproblem').value=key('ecdsa.fail','v3');
$('#chartproblem').onchange();
assert.equal(($('#chart').innerHTML.match(/<circle /g)||[]).length,3);
assert.match($('#chartcount').textContent,/1 missing spend/);
assert.match($('#hist tbody').innerHTML,/Experiment[\s\S]*?>0</);
assert.doesNotMatch($('#hist tbody').innerHTML,/>raw-run-id<|\/private\/generated-name|999/);
assert.match($('#legend').innerHTML,/Local · Experiment \(1\)/);
assert.doesNotMatch($('#legend').innerHTML,/raw-run-id|\/private\/generated-name/);
$('#chartaxis').value='time';
$('#chartaxis').onchange();
assert.equal(($('#chart').innerHTML.match(/<circle /g)||[]).length,3);
assert.match($('#chartcount').textContent,/1 missing time/);
$('#chartaxis').value='run';
$('#chartaxis').onchange();
assert.match($('#chartcount').textContent,/4 of 5 runs scored/);
assert.equal(($('#chart').innerHTML.match(/<circle /g)||[]).length,4);
$('#chartaxis').value='spend';

// Zero is a valid score: use a finite linear axis instead of log(0).
$('#chartproblem').value=key('echo.42','v1');
$('#chartproblem').onchange();
assert.equal(($('#chart').innerHTML.match(/<circle /g)||[]).length,1);
assert.doesNotMatch($('#chart').innerHTML,/NaN|Infinity/);
assert.match($('#chartnote').textContent,/Linear scale/);
const point=$('#chart').innerHTML.match(/<circle cx="([^"]+)" cy="([^"]+)"/);
// A direct click/tap works without first hovering, with a generous target.
$('#chart').onclick({clientX:Number(point[1])+20,clientY:Number(point[2])});
assert.equal(context.selected,'echo');
run('renderChart()'); // Polling must not make a subsequent click depend on a stale tooltip.
$('#chart').onclick({clientX:Number(point[1]),clientY:Number(point[2])});
assert.equal(context.selected,null);
$('#chart').onmousemove({clientX:Number(point[1]),clientY:Number(point[2])});
assert.match($('#tip').innerHTML,/Echo 42 · Version 1/);
assert.match($('#tip').innerHTML,/ · Local<br>/);
assert.doesNotMatch($('#tip').innerHTML,/Toffoli|qubits/);
$('#chartproblem').value=key('ecdsa.fail','v2');
$('#chartproblem').onchange();
assert.match($('#chartnote').textContent,/Log scale/);
assert.equal($('#yrange').disabled,false);
assert.equal($('#tip').style.display,'none');
assert.equal(($('#chart').innerHTML.match(/<circle /g)||[]).length,1);
assert.match(html,/id="workspace-best-evaluated-score-vs-spend-lower-is-better-log-scale"/);
// The whole step line selects a run, even far from its evaluation points.
context.S.runs=[{...fixture('step-run','ecdsa.fail','v2','Step harness',200),spend:3,
  curve:[{score:200,usd:1,t:10},{score:100,usd:2,t:20}]}];
run('renderChart()');
const step=$('#chart').innerHTML.match(/<path d="M([0-9.]+),([0-9.]+) H([0-9.]+) V([0-9.]+) H/);
assert(step);
$('#chart').onclick({clientX:(Number(step[1])+Number(step[3]))/2,clientY:Number(step[2])+8});
assert.equal(context.selected,'step-run');
$('#chart').onclick({clientX:0,clientY:0});
assert.equal(context.selected,'step-run','An empty chart click must not select another run');
context.M.problems=[];
context.S.runs=[fixture('historical','historical-problem',undefined,'Old harness',4)];
run('renderChart()');
assert.match($('#chartproblem').innerHTML,/historical-problem · Version unknown/);
assert.equal($('#chartproblem').value,key('historical-problem',''));
// Two one-off attempts with different names should match their history labels.
context.S.runs=[
  run(`macRun({id:'named-first',run_name:'First offline run',harness_name:'Return 42',
    status:'failed',problem_id:'echo.42',problem_release:'v1'})`),
  run(`macRun({id:'named-second',run_name:'Offline first run',harness_name:'Return 42',
    status:'completed',problem_id:'echo.42',problem_release:'v1',
    evaluation:{status:'evaluated',score:{score:1}},usage:{normalized_usd:0}})`),
];
run('renderChart();renderTable()');
assert.match($('#hist tbody').innerHTML,/First offline run[\s\S]*?>No score</);
assert.match($('#hist tbody').innerHTML,/Offline first run[\s\S]*?>1</);
context.S.runs.push({...fixture('invalid-curve','echo.42','v1','Invalid result',9),result_valid:false});
run('renderChart()');
assert.match($('#chartcount').textContent,/1 plotted · 2 unscored/);
assert.doesNotMatch($('#legend').innerHTML,/Invalid result/);
// A shared repeat label does not combine rows or hide differences in settings.
context.S.runs=[
  {...fixture('mixed-one','echo.42','v1','Calibration',0),model:'First model',budget:1},
  {...fixture('mixed-two','echo.42','v1','Calibration',2),model:'Second model',budget:2},
];
$('#full-history').checked=true;
run('renderTable()');
assert.match($('#hist thead').innerHTML,/Repeat label/);
assert.equal(($('#hist tbody').innerHTML.match(/>Calibration</g)||[]).length,4);
assert.match($('#hist tbody').innerHTML,/First model/);
assert.match($('#hist tbody').innerHTML,/Second model/);
$('#full-history').checked=false;
context.S.runs=[];
run('renderChart()');
assert.equal($('#chartscope').textContent,'');
assert.match($('#chart').innerHTML,/No runs yet/);
// History must show the evaluation outcome separately from the execution stop.
context.S.runs=[run(`macRun({id:'budget-run',status:'completed',harness_exit:2,
  harness_error:{code:'model_budget_exhausted'},inputs:{max_cost_microusd:2000000},
  usage:{model_accounting_state:'settled',budget_usd:2.078602},
  evaluation:{status:'evaluated',score:{score:37632301056}}})`)];
run('renderTable()');
assert.match($('#hist tbody').innerHTML, /class="status-ok">Complete<\/span>/);
assert.match($('#hist tbody').innerHTML, /Stopped: budget reached/);
assert.doesNotMatch($('#hist tbody').innerHTML, /harness failed/);
assert.match($('#summary').textContent, /1 scored/);
let historyMarkup=$('#hist tbody').innerHTML,historyWrites=0;
Object.defineProperty($('#hist tbody'),'innerHTML',{get:()=>historyMarkup,set:value=>{historyWrites++;historyMarkup=value;}});
run('renderTable()');
assert.equal(historyWrites,0);
const successful = {...context.S.runs[0]};
for (const [budget,spend,warn] of [
  [2,1.799999,true], [2,1.8,false], [2,2.078602,false],
  [0.1,0.089999,true], [0.1,0.09,false], [2,0,true],
  [0,0,false], [2,null,false], [null,1,false],
]) {
  context.S.runs=[{...successful,budget,spend}];
  run('renderTable()');
  assert.match($('#hist tbody').innerHTML,new RegExp(`class="${warn?'status-warn':'status-ok'}">Complete</span>`));
  assert.equal($('#hist tbody').innerHTML.includes('Spent less than 90%'),warn);
}
// The same rule applies to Docker history; a later process failure is secondary.
context.S.runs=[{...successful,backend:'docker',status:'failed',result_valid:undefined,
  harness_failed:true,budget:2,spend:1,best:0}];
run('renderTable()');
assert.match($('#hist tbody').innerHTML,/class="status-warn">Complete<\/span>/);
context.S.runs=[{...successful,status:'invalid solution',best:null,budget:2,spend:1}];
run('renderTable()');
assert.doesNotMatch($('#hist tbody').innerHTML,/>Complete<\/span>/);
context.S.runs=[{...successful,live:true,status:'running',budget:2,spend:1}];
run('renderTable()');
assert.doesNotMatch($('#hist tbody').innerHTML,/>Complete<\/span>/);
// Choose saved batches explicitly, even when their display labels are identical.
const saved = (id, batch, score, spend, attempts) => ({
  ...fixture(id,'echo.42','v1','Same name',score), harness:'Return 42', repeat_label:'The same label',
  comparison:{batch,attempts,source:batch==='base'?'a':'b',problem:'package',runtime:['28','arm64','native']},
  execution_mode:'Local Docker', runtime_version:'same gateway version', spend, spend_reference:true,
});
context.S.runs=[
  saved('base','base',0,0,3), saved('base-repeat','base',2,0.6,3),
  saved('changed','changed',1,0,2), saved('changed-repeat','changed',null,0.2,2),
  {...saved('outside','outside',900,20,1), problem_release:'v2'},
];
$('#chartproblem').value=key('echo.42','v1');
run('renderChart()');
assert.equal($('#compare-result').hidden,true);
assert.doesNotMatch($('#compare-baseline').innerHTML,/outside/);
assert.equal(($('#compare-baseline').innerHTML.match(/<option /g)||[]).length,3);
$('#compare-baseline').value='base';
$('#compare-variant').value='changed';
$('#compare-variant').onchange();
assert.equal($('#compare-result').hidden,false);
assert.doesNotMatch($('#compare-variant').innerHTML,/value="base"/);
assert.match($('#compare-outcomes').innerHTML,/>Baseline<\/th><td>2 of 3<\/td><td>1<\/td><td>Unknown/);
assert.match($('#compare-outcomes').innerHTML,/>Changed<\/th><td>1 of 2<\/td><td>1<\/td><td>0\.1/);
assert.match($('#compare-status').textContent,/Source saved for 4 of 5 attempts/);
context.S.runs[3].spend=null;
context.S.runs[3].spend_reference=false;
context.S.runs[2].comparison.runtime=['29','arm64','native'];
run('renderChart()');
assert.match($('#compare-outcomes').innerHTML,/>Changed<\/th><td>1 of 2<\/td><td>1<\/td><td>Unknown/);
assert.match($('#compare-settings').innerHTML,/<dt>Runtime<\/dt><dd>Different/);
context.S.runs[2].comparison.runtime=context.S.runs[3].comparison.runtime;
context.S.runs[2].runtime_version='changed gateway revision';
run('renderChart()');
assert.match($('#compare-settings').innerHTML,/<dt>Runtime<\/dt><dd>Different/);
context.S.runs[2].runtime_version=context.S.runs[3].runtime_version;
assert.equal(run("comparisonRuntime({...S.runs[2],offline:true,runtime_version:'old gateway'})"),
  run("comparisonRuntime({...S.runs[2],offline:true,runtime_version:'new gateway'})"));
context.S.runs[3].spend=0.2;
context.S.runs[3].spend_reference=true;
assert.match($('#experiment-chart').innerHTML,/No score/);
assert.match($('#experiment-chart').innerHTML,/Saved attempt unavailable/);
assert.match($('#experiment-chart').innerHTML,/<g data-experiment-run="base" role="button" tabindex="0"/);
assert.doesNotMatch($('#experiment-chart').innerHTML,/900|NaN|Infinity/);
run('renderChart()');
assert.equal($('#compare-baseline').value,'base');
assert.equal($('#compare-variant').value,'changed');
context.S.runs[2].comparison.source='a';
delete context.S.runs[3].comparison.source;
run('renderChart()');
assert.match($('#compare-status').textContent,/Source saved for 3 of 5 attempts/);
assert.doesNotMatch($('#compare-status').textContent,/Same recorded harness code/);
context.S.runs[2].comparison.problem='other package';
run('renderChart()');
assert.equal($('#experiment-plot').hidden,true);
assert.match($('#compare-status').textContent,/Different problem package/);
assert.match($('#compare-outcomes').innerHTML,/2 of 3<\/td><td>–/);
$('#chartproblem').value=key('echo.42','v2');
$('#chartproblem').onchange();
assert.equal($('#compare-result').hidden,true);
assert.equal($('#compare-baseline').value,'');
assert.equal($('#compare-variant').value,'');
$('#chartaxis').value='run';
for (const [baseline,variant] of [[1000,1020],[1000000,1000010],[0.0001,0.0002]]) {
  context.S.runs=[saved('base','base',baseline,0,1),saved('changed','changed',variant,0,1)];
  $('#chartproblem').value=key('echo.42','v1');
  $('#chartproblem').onchange();
  $('#compare-baseline').value='base';
  $('#compare-variant').value='changed';
  $('#compare-variant').onchange();
  for (const id of ['#experiment-chart','#chart']) {
    const labels=[...$(id).innerHTML.matchAll(/text-anchor="end">([^<]+)<\/text>/g)].map(match=>match[1]);
    assert.ok(labels.length>1,id+' has multiple score ticks');
    assert.equal(new Set(labels).size,labels.length,id+' score ticks are distinguishable');
  }
}
console.log('Chart checks passed: problem/version isolation, polling, legends, sealed results, empty states and zero scores.');
