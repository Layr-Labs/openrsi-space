// UI login checks with mocked public status; no account or network access.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
const nodes = new Map();
const node = selector => {
  if (!nodes.has(selector)) nodes.set(selector, {
    textContent:'', innerHTML:'', hidden:false, open:false, dataset:{},
    getAttribute(name) { return this[name]; },
    removeAttribute(name) { delete this[name]; },
    showModal() { this.open=true; }, close() { this.open=false; },
  });
  return nodes.get(selector);
};
let calls = [], resolveLogin;
const context = vm.createContext({
  $:node, refresh:async()=>{}, location:{hostname:'127.0.0.1'},
  api:async(route, body)=>{
    calls.push([route, body]);
    if (route.endsWith('/disconnect')) return {state:'signed_out'};
    return new Promise(resolve=>{resolveLogin=resolve;});
  },
});
vm.runInContext(html.slice(html.indexOf('const esc ='), html.indexOf('const entry =')) +
  html.slice(html.indexOf('let yukonState ='), html.indexOf('function renderHarnessGuide()')), context);
const render = state => { context.status=state; vm.runInContext('renderYukonAccount(status)',context); };

async function check() {
  node('#yukon-action-error').hidden=true;
  node('#yukon-account').onclick();
  assert.equal(calls.length,0,'Opening before status is known must not request a code');
  render({state:'signed_out'});
  assert.equal(node('#yukon-account-label').textContent,'Sign in to Yukon');
  node('#yukon-account').onclick();
  assert(node('#yukon-dialog').open);
  assert.equal(calls.length,1);
  node('#yukon-account').onclick();
  assert.equal(calls.length,1,'Repeated clicks reuse the pending sign-in');
  resolveLogin({state:'pending',user_code:'ABCD-EFGH',verification_url:'https://api.example/cli/auth/verify'});
  await new Promise(resolve=>setImmediate(resolve));
  assert(node('#yukon-status').innerHTML.includes('ABCD-EFGH'));
  assert(node('#yukon-status').innerHTML.includes('Continue on Yukon'));
  assert(node('#yukon-status').innerHTML.includes('Sign-in code'));
  assert(node('#yukon-status').innerHTML.includes('Copy code'));
  let copied;
  context.navigator={clipboard:{writeText:async value=>{copied=value;}}};
  node('#yukon-code').textContent='ABCD-EFGH';
  await node('#yukon-status').onclick({target:{id:'copy-yukon-code'}});
  assert.equal(copied,'ABCD-EFGH');
  assert.equal(node('#yukon-copy-message').textContent,'Code copied.');
  assert(node('#yukon-retry').hidden);
  node('#yukon-close').onclick();
  assert(!node('#yukon-dialog').open);
  assert.equal(calls.length,1,'Closing a dialog neither signs out nor submits');
  render({state:'signed_in',account:{id:'user-a',username:'<researcher>'}});
  assert.equal(node('#yukon-account-label').textContent,'Yukon · <researcher>');
  assert.equal(node('#yukon-initials').hidden,false);
  assert(node('#yukon-status').innerHTML.includes('&lt;researcher&gt;'));
  node('#yukon-account').onclick();
  assert.equal(calls.length,1,'Connected account opens status without another login');
  const connected={state:'signed_in',account:{id:'user-a',username:'researcher'},
    avatar_url:'https://avatars.githubusercontent.com/u/42?v=4'};
  render(connected);
  assert.equal(node('#yukon-avatar').src,connected.avatar_url);
  assert.equal(node('#yukon-avatar').hidden,false);
  assert.equal(node('#yukon-initials').hidden,true);
  node('#yukon-avatar').onerror();
  render(connected);
  assert.equal(node('#yukon-avatar').hidden,true);
  assert.equal(node('#yukon-initials').hidden,false);
  render({...connected,avatar_url:'javascript:alert(1)'});
  assert.equal(node('#yukon-avatar').src,undefined);
  await node('#yukon-disconnect').onclick();
  assert.equal(calls[1][0],'/api/yukon/disconnect');
  assert.equal(node('#yukon-account-label').textContent,'Sign in to Yukon');
  assert.equal(node('#yukon-avatar').hidden,true);
  assert.equal(node('#yukon-initials').hidden,true);
  context.api=async()=>{throw Error('Wait for the current Mac operation');};
  await node('#yukon-retry').onclick();
  render({state:'signed_out'});
  assert.match(node('#yukon-action-error').textContent,/Wait for the current Mac operation/);
  assert.equal(node('#yukon-retry').textContent,'Try again');
  assert(!node('#yukon-retry').hidden);
  context.api=async()=>{throw Object.assign(new Error('Unexpected response'),{status:405});};
  await node('#yukon-retry').onclick();
  assert.match(node('#yukon-action-error').textContent,/local workbench.*manage sign-in/);
  render({state:'signed_out',message:'Sign-in did not complete. Try again.'});
  assert(node('#yukon-status').innerHTML.includes('Try again.'));
  assert(calls.every(([route])=>route.startsWith('/api/yukon/')));

  let previewRequests=0;
  context.api=async()=>{previewRequests++;};
  context.location.hostname='workbench.example';
  render({state:'pending',user_code:'ABCD-EFGH',verification_url:'https://api.example/cli/auth/verify'});
  assert.doesNotMatch(node('#yukon-status').innerHTML,/ABCD-EFGH|Continue on Yukon/);
  assert.match(node('#yukon-status').innerHTML,/127\.0\.0\.1.*Mac.*sign in/);
  assert.equal(node('#yukon-account-label').textContent,'Yukon account');
  assert(node('#yukon-retry').hidden);
  assert(node('#yukon-disconnect').hidden);
  node('#yukon-account').onclick();
  await node('#yukon-retry').onclick();
  await node('#yukon-disconnect').onclick();
  assert.equal(previewRequests,0,'Read-only preview cannot change an account');
  console.log('Yukon UI checks passed: pending, retry, account status, escaping, and explicit approval.');
}
require('node:test')('Yukon sign-in', {timeout: 10_000}, check);
