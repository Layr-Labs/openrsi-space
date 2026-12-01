// Setup status and update notices without hardware, network, downloads or enrollment.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const html=fs.readFileSync(require('node:path').join(__dirname,'index.html'),'utf8');
new vm.Script(html.split('<script>')[1].split('</script>')[0]);
const nodes=new Map();
const $=selector=>{
  if(!nodes.has(selector)) nodes.set(selector,{textContent:'',innerHTML:'',value:'',hidden:false,disabled:false,scrollIntoView(){}});
  return nodes.get(selector);
};
let calls=[];
const context=vm.createContext({$,L:{storage:{}},location:{hash:'welcome',origin:'http://127.0.0.1:8765'},
  api:async (path,body)=>{calls.push([path,body]); return {};}});
vm.runInContext(html.slice(html.indexOf('const esc ='),html.indexOf('const entry ='))+
  html.slice(html.indexOf('let runtimeInfo='),html.indexOf("window.addEventListener('unhandledrejection'")),context);
async function check(){
  assert.equal(calls.length,0,'Rendering does not start downloads or compatibility checks');
  context.download={state:'ready',assets:'/managed/vm',pins:'/managed/vm/runtime-pins.json',directory:'/managed',bytes:388000000};
  vm.runInContext('renderRuntimeDownload(download)',context);
  assert($('#runtimedownloadstatus').textContent.includes('finish enrollment'));
  assert(html.includes('id="download-mac-runtime"'),'Guided runtime download is available');
  assert(html.includes('<details id="manual-runtime-downloads"><summary>Download details</summary>'),'Manual instructions are preserved and collapsed');
  context.update={state:'idle',configured:true,installed:false,available:'VM v2',release_id:'vm-v2',bytes:388000000,
    download_sources:[
      {key:'vm',label:'Linux VM and sandbox',name:'vm.tar.gz',bytes:239382266,url:'https://github.com/Layr-Labs/enchantment/releases/download/test/vm.tar.gz'},
      {key:'extractor',label:'Result extractor',name:'extractor.tar.gz',bytes:148913614,url:'https://github.com/Layr-Labs/enchantment/releases/download/test/extractor.tar.gz'},
      {key:'pins',label:'Runtime metadata',name:'runtime-pins.json',bytes:45145,url:'https://github.com/Layr-Labs/enchantment/releases/download/test/runtime-pins.json'}],
    download_commands:{'github-releases':'gh release download test --repo Layr-Labs/enchantment'},
    download_directory:'/managed/downloads/vm-v2',install_directory:'/managed/runtime/vm-v2',
    app:{path:'/Applications/OpenRSICoreDev.app',version:'1.0',build:'1',digest:'abcdef123456'},
    vm:{present:true,version:'VM v1',digest:'123456abcdef'},
    extractor:{present:true,compatible:true,digest:'sha256:abc123def4567890',message:''},
    pair:{compatible:true,message:'Mac app and VM are a compatible pair.'},
    assets:'/managed/vm-v1',check:{state:'available',compatible:true,checked_at:Date.now()/1000,release_id:'vm-v2'}};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert(!$('#first-time-setup').hidden,'First-time setup remains the second System box');
  assert.equal($('#core-app-status').textContent,'1.0 (build 1)');
  assert.equal($('#runtime-version').textContent,'VM v1','An available update must not relabel the installed VM');
  assert.equal($('#extractor-version').textContent,'sha256:abc123def456');
  assert.equal($('#extractor-version').title,'sha256:abc123def4567890');
  assert($('#extractor-compatibility').hidden);
  assert.equal($('#system-compatibility').className,'msg status-ok');
  assert.equal($('#system-update-status').textContent,'Update available');
  assert($('#component-download-links').innerHTML.includes(context.update.download_sources[0].url));
  const legacySources=context.update.download_sources;
  context.update.distribution='github-releases';
  context.update.download_sources=legacySources.slice(0,2).map(source=>({...source,
    digest:'sha256:'+'a'.repeat(64)}));
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#runtime-release-command').textContent,context.update.download_commands['github-releases']);
  assert.equal($('#guided-runtime-source').textContent,'GitHub Releases');
  assert(!html.includes('runtime-option-ghcr'));
  assert(!$('#component-download-links').innerHTML.includes('docker pull'));
  assert($('#component-download-links').innerHTML.includes('sha256:'+'a'.repeat(64)));
  context.update.download_sources=legacySources;
  context.update.distribution='github-releases';
  context.update.app.present=false;
  context.update.vm.present=false;
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#core-app-status').textContent,'Not connected');
  assert.equal($('#runtime-version').textContent,'Not connected');
  assert(!$('#first-time-setup').hidden,'Missing app shows first-time instructions');
  context.update.app.present=true;
  context.update.vm.present=true;
  context.update.runtime_present=false;
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert(!$('#first-time-setup').hidden,'Missing VM shows first-time instructions');
  context.update.runtime_present=true;
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert(!$('#first-time-setup').hidden);
  assert($('#core-app-status').textContent.includes('1.0'));
  context.update.check={state:'attention',compatible:false,message:'Update the app separately'};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#system-update-status').textContent,'Needs attention');
  assert.equal($('#system-compatibility').className,'msg status-ok','New release incompatibility must not mark the installed pair broken');
  context.update.pair={compatible:false,message:'Mac app and VM are out of sync. Follow System updates below.'};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#system-compatibility').className,'msg status-bad');
  assert($('#system-compatibility').textContent.includes('System updates'));
  context.update.check={state:'approval_required',compatible:false,message:'OpenRSI release approval is needed.'};
  context.update.pair={status:'approval_required',compatible:false,message:'The app signature is valid; release approval is needed.'};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#system-update-status').textContent,'Release approval needed');
  assert.equal($('#system-compatibility').className,'msg status-warn');
  assert($('#runtime-notice-link').textContent.includes('App release approval'));
  assert($('#download-mac-runtime').disabled,'Unapproved apps must not activate a runtime');
  assert($('#runtimedownloadstatus').textContent.includes('release approval'));
  context.update.extractor.compatible=false;
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#system-update-status').textContent,'Needs attention','A broken component must not be hidden by missing approval');
  context.update.extractor.compatible=true;
  context.update.vm.version=null;
  context.update.pair={compatible:null,message:'Installed VM compatibility is unknown.'};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#runtime-version').textContent,'Build 123456abcdef');
  assert.equal($('#system-compatibility').className,'msg muted');
  context.update.check={state:'current',compatible:true,checked_at:Date.now()/1000,release_id:'vm-v2'};
  context.update.installed=true;
  context.update.pair={compatible:true,message:'Mac app and VM are a compatible pair.'};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#system-update-status').textContent,'Up to date');
  assert($('#system-update-status').title.includes('once a day'));
  context.update.extractor={present:true,compatible:false,digest:'sha256:bbbbbbbbbbbbbbbb',
    message:'Result extractor does not match this VM. Select the matching Docker image in Current versions.'};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#extractor-version').className,'status-bad');
  assert.equal($('#extractor-compatibility').className,'msg status-bad');
  assert.equal($('#system-update-status').textContent,'Needs attention');
  assert(!$('#extractor-compatibility').hidden);
  assert(!$('#runtime-notice').hidden);
  context.update.extractor={present:false,compatible:false,configured_image:'sha256:abc123',
    needs_download:true,message:'Result extractor is missing. Download and update the runtime below.'};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#extractor-version').textContent,'Not installed');
  assert.equal(calls.length,0,'Displaying commands does not start downloads');
  context.update.extractor={present:null,compatible:null,message:'Start Docker to check the installed result extractor.'};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#extractor-version').textContent,'Unavailable');
  assert.equal($('#extractor-compatibility').className,'msg muted');
  assert.equal($('#system-update-status').textContent,'Check components');
  context.update.extractor={present:true,compatible:true,digest:'sha256:abc123def4567890',message:''};
  context.update.check.checked_at-=86401;
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#system-update-status').textContent,'Not checked','Stale checks must not claim up to date');
  context.update.check={active:true};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#system-update-status').textContent,'Checking…');
  context.update.check={error:'Could not reach GitHub'};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#system-update-status').textContent,'Check failed');
  assert(html.indexOf('id="system-versions"')<html.indexOf('id="first-time-setup"'));
  assert(html.indexOf('id="first-time-setup"')<html.indexOf('id="system-updates"'));
  assert(html.indexOf('id="system-updates"')<html.indexOf('id="system-debug"'));
  assert(html.indexOf('id="system-debug"')<html.indexOf('id="check-mac-setup"'));
  assert(html.includes('<details class="setupdebug" id="setup-check-step">'),'Debug is collapsed by default');
  assert(html.includes('<h2>System updates</h2>'));
  assert(!html.includes('Installed files'));
  assert(!html.includes('Save locations'));
  assert(html.includes('href="#quickstart">First local run'));
  context.update.check={};
  context.update.extractor.configured_image='sha256:'+'a'.repeat(64);
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#component-app').value,context.update.app.path);
  assert.equal($('#component-assets').value,context.update.assets);
  assert.equal($('#component-extractor').value,context.update.extractor.configured_image);
  $('#component-app').value='/Applications/Moved.app';
  $('#component-app').oninput();
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#component-app').value,'/Applications/Moved.app','Polling preserves unsaved edits');
  assert(!$('#component-app').disabled);
  context.api=async(path,body)=>{calls.push([path,body]);return {component_paths:{state:'validating',active:true}};};
  await $('#component-app').onchange();
  assert.equal(calls.at(-1)[0],'/api/mac/components');
  assert.equal(calls.at(-1)[1].app,'/Applications/Moved.app');
  assert($('#component-app').disabled);
  context.update.component_paths={state:'failed',error:'Incompatible app',active:false};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#component-app').value,'/Applications/Moved.app','Failed validation preserves the draft');
  assert.equal($('#component-path-status').textContent,'Incompatible app');
  await $('#component-app').onchange();
  context.update.app.path='/Applications/Moved.app';
  context.update.component_paths={state:'saved',message:'Locations saved.',active:false};
  vm.runInContext('renderRuntimeUpdate(update)',context);
  assert.equal($('#component-app').value,context.update.app.path);
  assert(!$('#component-app').disabled);
  const savedCalls=calls.length;
  await $('#component-app').onchange();
  assert.equal(calls.length,savedCalls,'Unchanged locations do not trigger another save');
  const pages=['welcome','system','quickstart'].map(page=>({dataset:{page}}));
  const anchors=new Map(['quickstart','system-versions','system-updates','system-debug'].map(id=>[id,{
    closest:()=>pages[id==='quickstart'?2:1],
    scrollIntoView(){this.scrolled=true;},focus(){this.focused=true;}
  }]));
  const navigation=vm.createContext({$,S:null,location:{hash:'#prerequisites',pathname:'/',search:''},
    history:{replaceState(_,__,url){navigation.location.hash=url.slice(url.indexOf('#'));}},document:{
    querySelectorAll:selector=>selector==='[data-page]'?pages:[],
    getElementById:id=>anchors.get(id),
  }});
  vm.runInContext(html.slice(html.indexOf('function showPage()'),html.indexOf("window.addEventListener('hashchange'")),navigation);
  vm.runInContext('showPage()',navigation);
  assert.equal(pages[1].hidden,false,'Old prerequisites links open System');
  assert.equal(pages[0].hidden,true,'Welcome contains no maintenance controls');
  for(const [id,anchor] of anchors) {
    navigation.location.hash='#'+id;
    vm.runInContext('showPage()',navigation);
    assert.equal(anchor.closest().hidden,false);
    assert(anchor.scrolled && anchor.focused,'Section link scrolls and focuses its box');
  }
  assert($('#setup-check-step').open,'Debug bookmark opens its checks');
  navigation.location.hash='#runtimeupdates';
  vm.runInContext('showPage()',navigation);
  assert.equal(navigation.location.hash,'#system-updates','Old bookmark redirects to the renamed section');
  assert.equal(pages[1].hidden,false);
  for(const old of ['welcome-quickstart','quickstartpage']) {
    const anchor=anchors.get('quickstart');
    anchor.scrolled=false; anchor.focused=false;
    navigation.location.hash='#'+old;
    vm.runInContext('showPage()',navigation);
    assert.equal(navigation.location.hash,'#quickstart');
    assert.equal(pages[2].hidden,false,'Old Quickstart links open Quickstart');
    assert.equal(pages[1].hidden,true);
    assert(anchor.scrolled && anchor.focused,'Redirect focuses the existing Quickstart box');
  }
  console.log('System UI passed: Iru Self Service app, first-time guidance, update notices, compatibility gating, paths and legacy navigation.');
}
require('node:test')('System checks', {timeout: 10_000}, check);
