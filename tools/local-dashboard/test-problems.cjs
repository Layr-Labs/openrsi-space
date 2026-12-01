// Run with: node tools/local-dashboard/test-problems.cjs
// Exercise the real inline UI without downloads, VM runs, or model calls.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
new vm.Script(html.split('<script>')[1].split('</script>')[0]);
const source = html.slice(html.indexOf('const problemStorageKey ='), html.indexOf('function macDefaults()'));
const escapeSource = html.slice(html.indexOf('const esc ='), html.indexOf('const entry ='));
// Catalog order is publication order. Deliberately don't follow version numbering.
const exampleGuide = {schema_version:1, author_guidance:'Build a general-purpose research harness.', links:[{label:'Reference papers',url:'https://example.org/papers'}]};
const initial = [
  {id:'ecdsa.fail', release:'v10', title:'ECDSA', downloaded:true, authoring:exampleGuide},
  {id:'echo.42', release:'v2', title:'Echo 42', downloaded:false},
  {id:'ecdsa.fail', release:'v2', title:'ECDSA', downloaded:true, authoring:exampleGuide},
  {id:'echo.42', release:'v1', title:'Echo 42', downloaded:true},
];
function ui({storage = new Map(), blocked = false, all = false} = {}) {
  const nodes = new Map();
  const node = selector => {
    if (!nodes.has(selector)) nodes.set(selector, {textContent:'', innerHTML:'', value:'', checked:false, disabled:false});
    return nodes.get(selector);
  };
  node('#downloadedonly').checked = !all;
  node('#problemsort').value = 'newest';
  const context = vm.createContext({
    M:{configured:true, problems:structuredClone(initial), jobs:[]}, $:node, stateConnected:true,
    document:{querySelectorAll:()=>[]},
    localStorage:{
      getItem(key) { if (blocked) throw Error('Storage unavailable'); return storage.get(key) ?? null; },
      setItem(key,value) { if (blocked) throw Error('Storage unavailable'); storage.set(key,value); },
    },
  });
  vm.runInContext(escapeSource + source, context);
  const run = code => vm.runInContext(code, context);
  return {storage,context,node,run,
    render() { run('renderProblems()'); return node('#macproblems').innerHTML; },
    add(problem) { context.M.problems.push(problem); },
  };
}
const groupIds = markup => [...markup.matchAll(/data-problem="([^"]+)"/g)].map(m=>m[1]);
const versions = markup => [...markup.matchAll(/data-version-id="([^"]+)" data-version="([^"]+)"/g)].map(m=>`${m[1]}/${m[2]}`);
const badges = markup => (markup.match(/class="newbadge"/g) || []).length;
const archived = view => view.node('#macarchived').innerHTML;
assert(/id="downloadedonly"[^>]*checked/.test(html));
assert(!html.includes('id="macdownloaded"') && !html.includes('Downloaded Problems'));
assert(html.includes('Sort by publication time'));

// One list defaults to downloaded versions, newest publication first, with exact version badges.
const first = ui();
let markup = first.render();
assert.deepEqual(groupIds(markup), ['echo.42','ecdsa.fail']);
assert.deepEqual(versions(markup), ['echo.42/v1','ecdsa.fail/v2','ecdsa.fail/v10']);
assert.equal((markup.match(/class="downloadedbadge"/g) || []).length, 3);
assert(markup.includes('Downloaded Version 2, Version 10'));
assert(!markup.includes('data-macpull'));
assert(markup.includes('data-macversionarchive="ecdsa.fail" data-release="v10"'));
assert.equal(badges(markup), 0);
assert.equal(first.node('#macstatus').hidden, true);
assert(markup.includes('About this problem') && markup.includes('Reference papers'));
assert(markup.includes('target="_blank" rel="noopener noreferrer"'));
assert(!markup.includes(' open>'));

// Requirements come from the selected package's data, never its name or another version.
assert(first.run('problemOverview(M.problems[0])').includes('For harness authors:'));
assert(first.run('problemOverview(M.problems[0])').includes('general-purpose research harness'));
assert(!first.run('problemOverview({id:"ecdsa.fail",release:"future"})').includes('For harness authors:'));
assert(!first.run('problemOverview({id:"echo.42"})').includes('For harness authors:'));
assert.deepEqual(first.context.M.problems, initial);
const custom = {id:'new.problem',release:'v1',authoring:{schema_version:1,
  author_guidance:'Task-specific tools allowed <script>alert(1)</script>',
  links:[{label:'Unsafe',url:'javascript:alert(1)'},{label:'Source',url:'https://example.org/new'}]}};
first.context.custom=custom;
const customMarkup=first.run('problemOverview(custom)');
assert(customMarkup.includes('Task-specific tools allowed &lt;script&gt;'));
assert(!customMarkup.includes('javascript:') && !customMarkup.includes('<script>'));
assert(customMarkup.includes('https://example.org/new'));

// Unchecking the filter exposes other versions in place, rather than opening a second list.
first.node('#downloadedonly').checked = false;
markup = first.render();
assert.deepEqual(versions(markup), ['echo.42/v1','echo.42/v2','ecdsa.fail/v2','ecdsa.fail/v10']);
assert(markup.includes('data-macpull="echo.42" data-release="v2"'));
assert.equal((markup.match(/class="downloadedbadge"/g) || []).length, 3);
first.node('#problemsort').value = 'oldest';
assert.deepEqual(versions(first.render()), ['ecdsa.fail/v10','ecdsa.fail/v2','echo.42/v2','echo.42/v1']);
first.node('#downloadedonly').checked = true;
assert.deepEqual(versions(first.render()), ['ecdsa.fail/v10','ecdsa.fail/v2','echo.42/v1']);
first.node('#problemsearch').value = 'v10';
assert.deepEqual(versions(first.render()), ['ecdsa.fail/v10']);
assert(first.render().includes('data-section="active" open>'));
first.node('#problemsearch').value = 'absent';
assert(/No (?:downloaded problems match|matching problems)/.test(first.render()));
first.node('#problemsearch').value = '';
first.run('problemExpansion.set(JSON.stringify(["","ecdsa.fail","active"]),true)');
assert(first.render().includes('data-problem="ecdsa.fail" data-query="" data-section="active" open>'));

// Sync preserves filters and expands neither groups nor the archive. New hidden releases still alert.
first.add({id:'ecdsa.fail',release:'v3',title:'ECDSA',downloaded:false});
assert.equal(badges(first.render()), 1);
assert(!versions(first.render()).includes('ecdsa.fail/v3'));
assert.equal(first.node('#downloadedonly').checked, true);
assert.equal(first.node('#problemsort').value, 'oldest');
first.node('#downloadedonly').checked = false;
assert.equal(badges(first.render()), 2);
const reload = ui({storage:first.storage});
reload.context.M.problems = structuredClone(first.context.M.problems);
assert.equal(badges(reload.render()), 1);
assert.equal(reload.node('#downloadedonly').checked, true); // New page uses requested defaults.
assert.equal(reload.node('#problemsort').value, 'newest');
reload.run('markProblemSeen("ecdsa.fail")');
assert.equal(badges(reload.render()), 0);

// Archive only one version, persist it, restore one from Archive all, then restore the whole problem.
const partial = ui();
const before = JSON.stringify(partial.context.M.problems);
partial.render();
partial.run('setProblemVersionArchived("ecdsa.fail","v10",true)');
assert.deepEqual(versions(partial.render()), ['echo.42/v1','ecdsa.fail/v2']);
assert.deepEqual(versions(archived(partial)), ['ecdsa.fail/v10']);
assert(archived(partial).includes('data-macversionrestore="ecdsa.fail" data-release="v10"'));
assert.equal(partial.node('#archivedproblems').open, undefined);
partial.node('#archivedproblems').open = true;
partial.render();
assert.equal(partial.node('#archivedproblems').open, true);
const partialReload = ui({storage:partial.storage});
partialReload.render();
assert.deepEqual(versions(archived(partialReload)), ['ecdsa.fail/v10']);
partialReload.run('setProblemArchived("ecdsa.fail",true)');
assert.deepEqual(versions(partialReload.render()), ['echo.42/v1']);
assert.deepEqual(versions(archived(partialReload)), ['ecdsa.fail/v2','ecdsa.fail/v10']);
partialReload.run('setProblemVersionArchived("ecdsa.fail","v2",false)');
assert.deepEqual(versions(partialReload.render()), ['echo.42/v1','ecdsa.fail/v2']);
assert.deepEqual(versions(archived(partialReload)), ['ecdsa.fail/v10']);
partialReload.run('setProblemArchived("ecdsa.fail",false)');
assert.deepEqual(versions(archived(partialReload)), []);
assert.equal(JSON.stringify(partialReload.context.M.problems), before);
partialReload.run('setProblemVersionArchived("echo.42","v2",true)');
assert.equal(partialReload.run('archivedProblemVersions.size'), 0); // Not downloaded.
partialReload.run('setProblemArchived("missing.problem",true)');
assert(!partialReload.run('archivedProblems.has("missing.problem")'));

// Whole-problem archives preserve future downloads, while uninstalled releases remain discoverable.
partialReload.run('setProblemArchived("ecdsa.fail",true)');
partialReload.add({id:'ecdsa.fail',release:'v3',title:'ECDSA',downloaded:false});
partialReload.node('#downloadedonly').checked = false;
assert(versions(partialReload.render()).includes('ecdsa.fail/v3'));
partialReload.context.M.problems.at(-1).downloaded = true;
partialReload.render();
assert(versions(archived(partialReload)).includes('ecdsa.fail/v3'));
assert(!versions(partialReload.render()).includes('ecdsa.fail/v3'));
assert.equal(partialReload.node('#archivednew').hidden, false);
partialReload.run('markProblemSeen("ecdsa.fail")');
assert.equal(partialReload.node('#archivednew').hidden, true);

// Empty downloaded view offers the filter; successful downloads become visible on refresh.
const empty = ui();
empty.context.M.problems.forEach(p=>p.downloaded=false);
assert(empty.render().includes('Turn off Downloaded only'));
empty.node('#downloadedonly').checked = false;
assert.equal(versions(empty.render()).length, 4);
empty.node('#downloadedonly').checked = true;
empty.context.M.problems.at(-1).downloaded = true;
assert.deepEqual(versions(empty.render()), ['echo.42/v1']);

// Job/error handling and unavailable browser storage do not lose the catalog or preferences.
first.context.M.jobs = [{operation:'sync',state:'running',active:true}];
first.render();
assert(first.node('#macjobs').innerHTML.includes('Syncing problems…'));
assert.equal(first.node('#macsync').disabled, true);
first.context.M.jobs = [{operation:'sync',state:'done',active:false}];
first.render();
assert.equal(first.node('#macjobs').innerHTML, '');
assert.equal(first.node('#macsync').disabled, false);
first.context.stateConnected = false;
first.render();
assert.equal(first.node('#macsync').disabled, true);
first.context.stateConnected = true;
first.context.M.jobs = [{operation:'pull',state:'failed',active:false,error:'Network unavailable'}];
first.render();
assert(first.node('#macjobs').innerHTML.includes('Problem download failed: Network unavailable'));
first.context.M.error = 'Host unavailable';
assert(!first.render().includes('No matching problems'));
assert.equal(first.node('#macstatus').textContent,'Could not load problems. Check System.');
assert.equal(first.node('#macstatus').hidden, false);
delete first.context.M.error;
assert(versions(first.render()).length > 0);
const unavailable = ui();
unavailable.context.M = {configured:false,message:'Configure host'};
assert.equal(unavailable.render(),'');
assert.equal(unavailable.node('#macstatus').textContent,'Set up the Mac app in System to download problems.');
assert.equal(unavailable.storage.size, 0);
const privateTab = ui({blocked:true});
privateTab.render();
privateTab.run('setProblemVersionArchived("ecdsa.fail","v10",true)');
assert.deepEqual(versions(archived(privateTab)), ['ecdsa.fail/v10']);
privateTab.run('setProblemVersionArchived("ecdsa.fail","v10",false)');
assert.deepEqual(versions(archived(privateTab)), []);
const malformed = ui({storage:new Map([['openrsi-dashboard:problem-versions:v1','{bad']])});
assert.equal(versions(malformed.render()).length, 3);

// Signed identities remain distinct when older names are grouped in the UI.
const renamed = ui({all:true});
renamed.context.M.problems = [
  {id:'answer.example',release:'v1',title:'Old example',downloaded:false},
  {id:'answer.example',release:'v2',title:'Old example',downloaded:true},
  {id:'echo.42',release:'v1',title:'Echo 42',downloaded:true},
];
markup = renamed.render();
assert.deepEqual(groupIds(markup), ['echo.42']);
assert.deepEqual(versions(markup), ['echo.42/v1','answer.example/v2','answer.example/v1']);
assert(markup.includes('data-macpull="answer.example" data-release="v1"'));
renamed.run('setProblemVersionArchived("answer.example","v2",true)');
assert.deepEqual(versions(archived(renamed)), ['answer.example/v2']);
assert(versions(renamed.render()).includes('echo.42/v1'));

// Untrusted catalog text stays escaped and generic descriptions retain relevant links.
const escaped = ui({all:true});
escaped.context.M.problems = [{id:'bad"<id>',release:'v"<1>',title:'<img src=x>',description:'<script>bad()</script> https://example.org/statement'}];
markup = escaped.render();
assert(!markup.includes('<img') && !markup.includes('<script>'));
assert(markup.includes('data-macpull="bad&quot;&lt;id&gt;"'));
assert(markup.includes('data-release="v&quot;&lt;1&gt;"'));
assert(markup.includes('href="https://example.org/statement"'));
console.log('Problem UI checks passed: one list, downloaded default, publication sorting, inline version status, archives, sync, reloads, search, expansion, and escaping.');
