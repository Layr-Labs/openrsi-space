const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const html=fs.readFileSync(process.argv[2] || 'tools/local-dashboard/index.html','utf8');
const nodes=new Map();
const $=selector=>{
 if(!nodes.has(selector)) nodes.set(selector,{textContent:'',innerHTML:'',value:'',hidden:false,disabled:false});
 return nodes.get(selector);
};
const calls=[];
let copied='';
const context=vm.createContext({$,L:{storage:{workspace:'/test/workspace',manager:'/test/state'}},
 location:{origin:'http://127.0.0.1:8000'},
 navigator:{clipboard:{writeText:async text=>{copied=text;}}},
 api:async(path,body)=>{calls.push([path,body]);return {};}});
vm.runInContext(html.slice(html.indexOf('const esc ='),html.indexOf('const entry ='))+
 html.slice(html.indexOf('let runtimeInfo='),html.indexOf("window.addEventListener('unhandledrejection'")),context);
function run(script){vm.runInContext(script,context);}
async function test(){
 context.download={state:'missing',distribution:'github-releases',download_sources:[{key:'vm'},{key:'extractor'}]};
 run('renderRuntimeDownload(download)');
 assert.equal(calls.length,0);
 await $('#copy-setup-prompt').onclick();
 assert.equal(calls.length,0,'Setup help only copies instructions, including before an error occurs');
 assert(copied.includes('http://127.0.0.1:8000/#system-updates'));
 assert(copied.includes('OpenRSICoreDev.app'));
 assert(copied.includes('GET /api/state'));
 assert(copied.includes('at Quickstart:'));
 assert(copied.includes('http://127.0.0.1:8000/#quickstart'));
 assert(copied.includes('I will start Echo 42 myself in the dashboard'));
 assert(copied.includes('do not ask for permission to do those steps for me'));
 assert(html.includes('<li id="agent-setup"><strong>Set up with an agent</strong>'));
 assert(html.includes('In Iru Self Service, install <strong>OpenRSI Core (Dev)</strong>'));
 assert(!html.includes('<details id="agent-setup">'),'Setup choices are visible without expanding a section');
 const writeClipboard=context.navigator.clipboard.writeText;
 context.navigator.clipboard.writeText=async()=>{throw new Error('Clipboard unavailable');};
 await $('#copy-setup-prompt').onclick();
 assert($('#setup-agent-details').open);
 assert($('#setup-agent-status').textContent.includes('Select and copy'));
 context.navigator.clipboard.writeText=writeClipboard;

 assert(!$('#download-mac-runtime').disabled);
 assert(!$('#download-mac-runtime').hidden);
 const checked={checks:[{id:'docker',label:'Docker',status:'fail',detail:'Start Docker.',help_url:'https://docs.docker.com/'},
  {id:'full-security',label:'Full Security',status:'manual',detail:'Unknown',help_url:'https://support.apple.com/'},
  {id:'vm',label:'VM <script>',status:'fail',detail:'Download <runtime>',help_url:'javascript:bad()'}]};
 context.api=async(path,body)=>{calls.push([path,body]);return checked;};
 await $('#check-mac-setup').onclick();
 assert.deepEqual(calls.map(x=>x[0]),['/api/mac/checks']);
 assert($('#download-mac-runtime').disabled,'Failed Docker check must identify the prerequisite first');
 assert($('#runtimedownloadstatus').textContent.includes('Start Docker'));
 assert(!$('#setup-check-actions').innerHTML.includes('Full Security'));
 assert($('#setup-check-results').innerHTML.includes('Full Security · Check manually'));
 assert($('#setup-check-actions').innerHTML.includes('&lt;script&gt;'));
 assert(!$('#setup-check-actions').innerHTML.includes('javascript:'));
 assert(!$('#setup-check-details').hidden);
 checked.checks=checked.checks.filter(x=>x.id==='full-security');
 await $('#check-mac-setup').onclick();
 assert(!$('#download-mac-runtime').disabled,'Unknown Full Security is not a failed download prerequisite');
 assert(!$('#setup-check-status').textContent.includes('passed'));
 assert.equal($('#setup-check-status').textContent,'Check Full Security manually.');
 assert($('#setup-check-actions').hidden);
 checked.checks[0].status='fail';
 await $('#check-mac-setup').onclick();
 assert($('#setup-check-actions').innerHTML.includes('Full Security · Needs attention'));
 checked.checks[0].status='manual';
 await $('#check-mac-setup').onclick();
 let resolveDownload;
 context.api=async(path,body)=>{calls.push([path,body]);return new Promise(resolve=>{resolveDownload=resolve;});};
 const downloading=$('#download-mac-runtime').onclick();
 const count=calls.length;
 await $('#download-mac-runtime').onclick();
 assert.equal(calls.length,count,'A double click must not start another job');
 assert.equal(calls.at(-1)[0],'/api/mac/runtime');
 resolveDownload({...context.download,state:'downloading',active:true});
 await downloading;
 assert($('#download-mac-runtime').disabled);
 assert($('#runtimedownloadstatus').textContent.includes('Downloading'));
 run('renderRuntimeDownload({...download,state:"ready",active:false,available:"Compatible VM",assets:"/test/runtime",bundled:true,result_transport:"openrsi.byte-export/1"})');
 assert($('#runtimedownloadstatus').textContent.includes('finish enrollment'),'Download must not claim enrollment success');
 assert($('#download-mac-runtime').hidden,'A prepared first-launch VM needs no extra download action');
 assert.equal($('#runtime-version').textContent,'Compatible VM');
 assert.equal($('#component-assets').value,'/test/runtime');
 assert($('#runtime-docker-help').textContent.includes('no GitHub sign-in or Docker'));
 run('runtimeInfo.notice="Could not check for newer releases. Using the last verified compatible release."; renderGuidedDownload()');
 assert(!$('#runtimedownloadstatus').hidden);
 assert($('#runtimedownloadstatus').textContent.includes('last verified compatible release'));
 assert($('#runtimedownloadstatus').className.includes('status-warn'));
 run('delete runtimeInfo.notice');
 context.update={configured:true,installed:false,runtime_present:true,state:'idle',active:false,
  distribution:'github-releases',download_sources:[{key:'vm'},{key:'extractor'}],check:{compatible:true},
  app:{},vm:{},extractor:{compatible:true},pair:{}};
 run('renderRuntimeUpdate(update)');
 assert.equal($('#download-mac-runtime').textContent,'Update VM');
 assert(!$('#download-mac-runtime').hidden);
 context.api=async(path,body)=>{calls.push([path,body]);throw new Error('GitHub release access denied');};
 await $('#download-mac-runtime').onclick();
 assert.equal(calls.at(-1)[0],'/api/mac/runtime-update','Configured Macs use the compatible update worker');
 assert.equal($('#download-mac-runtime').textContent,'Retry');
 assert(!$('#runtime-download-help').hidden);
 assert(!$('#runtime-troubleshooting').hidden);
 const beforeCopy=calls.length;
 await $('#copy-runtime-troubleshooting').onclick();
 assert.equal(calls.length,beforeCopy,'Copying troubleshooting instructions must not perform downloads or authentication');
 assert(copied.includes('http://127.0.0.1:8000/#pull-runtime-package'));
 assert(copied.includes('/test/state'));
 assert(copied.includes('GitHub release access denied'));
 assert(copied.includes('signature, digest and attestation checks enabled'));
 context.navigator.clipboard.writeText=async()=>{throw new Error('Clipboard unavailable');};
 await $('#copy-runtime-troubleshooting').onclick();
 assert($('#runtime-troubleshooting-details').open);
 assert($('#runtime-troubleshooting-status').textContent.includes('Select and copy'));
 context.promptInfo={release_id:'approved',download_sources:[{name:'vm.tar.gz',digest:'sha256:approved'}],token:'must-not-copy',credentials:{secret:'must-not-copy'}};
 run('globalThis.safePrompt=runtimeTroubleshootingPrompt(promptInfo,L.storage,location.origin,"Download failed")');
 assert(context.safePrompt.includes('sha256:approved'));
 assert(!context.safePrompt.includes('must-not-copy'),'Copy only selected diagnostic fields, never raw state or credentials');
 context.update.check.compatible=false;
 run('renderRuntimeUpdate(update)');
 assert($('#download-mac-runtime').disabled);
 context.update.check.compatible=true;
 context.update.installed=true;
 run('runtimeDownloadError=""; renderRuntimeUpdate(update)');
 assert(!$('#download-mac-runtime').hidden,'The download action remains visible for installed runtimes');
 assert.equal($('#download-mac-runtime').textContent,'Check for updates');
 assert($('#runtime-troubleshooting').hidden,'Hide troubleshooting once the error clears');
 assert($('#runtimedownloadstatus').hidden,'Do not repeat the installed status below the control');
 assert(!$('#download-mac-runtime').disabled);
 context.api=async(path,body)=>{calls.push([path,body]);return context.update;};
 await $('#download-mac-runtime').onclick();
 assert.equal(calls.at(-1)[0],'/api/mac/runtime-update','Installed runtimes use the same verified update flow');
 context.api=async()=>{throw new Error('Check unavailable');};
 await $('#check-mac-setup').onclick();
 assert.equal($('#setup-check-status').textContent,'Check unavailable');
 assert(!$('#check-mac-setup').disabled,'Checks can be retried after a failure');
 context.update={...context.update,distribution:'github-releases',result_transport:'openrsi.byte-export/1',
  download_sources:[{key:'vm'},{key:'pins'}],download_commands:{'github-releases':'gh release download'},
  extractor:{required:false,compatible:true}};
 run('setupCheckInfo={checks:[{id:"docker",status:"fail"}]}; renderRuntimeUpdate(update)');
 assert(!$('#download-mac-runtime').disabled,'A byte-transfer release download must work while Docker is stopped');
 assert.equal($('#download-mac-runtime').textContent,'Check for updates');
 assert(!html.includes('runtime-option-ghcr'),'Registry download controls have been removed');
 assert(!html.includes('runtime-docker-signin'));
 assert($('#runtime-manual-help').textContent.includes('Docker is not needed'));
 assert(!$('#runtime-manual-help').textContent.includes('Two options'));
 assert(html.includes('<details id="manual-runtime-downloads"><summary>Download details</summary>'));
 console.log('Guided setup passed: checks, prerequisites, duplicate protection, release downloads, errors, readiness, and manual instructions.');
}
require('node:test')('Guided setup', {timeout: 10_000}, test);
