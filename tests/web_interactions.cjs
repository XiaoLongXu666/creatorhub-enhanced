// Real scripts in a DOM/storage double. No network or browser accounts.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');
const { setImmediate: tick } = require('node:timers/promises');
const context = vm.createContext({window:{}, document:{addEventListener(){}}, PLATFORM:'douyin',
  Map, Set, URLSearchParams, Event, console});
const script=fs.readFileSync('app/web/interactions.js','utf8');
vm.runInContext(script,context);
const ui=context.window.CreatorHubInteractions;
assert.equal(typeof ui.startSelection,'function');
assert.equal(ui.select,undefined,'old record-page selection bindings are removed');
assert.equal(ui.sourceLoading,undefined);
assert.match(ui.reasonText('recipient_identity_missing'),/昵称不能作为身份/);
assert.match(ui.reasonText('ai_generation_failed:RuntimeError'),/手工编辑/);
assert.equal(ui.status({review:'approved'})[1],'审核通过');
assert.ok(!/\/run-now|\/api\/account-actions|\/api\/comment-tasks/.test(script),'no old-task mutation route');

async function submissions() {
  const storage=new Map(), window={};
  vm.runInNewContext(fs.readFileSync('app/web/submissions.js','utf8'),{window,crypto:webcrypto,TextEncoder,Uint8Array,Headers,Map,Promise,
    sessionStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)}});
  const run=window.CreatorHubSubmissions.run;
  for (const [path,method] of [['/api/interactions/batches','POST'],['/api/interactions/generate','POST'],['/api/interactions/review','POST'],['/api/interactions/intents/42','PUT']]) {
    const opts={method,body:JSON.stringify({version:1,content:'private buffer'})};let key;
    await assert.rejects(run(path,opts,async o=>{key=o.headers.get('Idempotency-Key');throw Error('lost');}));
    assert.ok(key);assert.ok(!JSON.stringify([...storage]).includes('private buffer'));
    let release, calls=0;
    const send=async o=>{calls++;assert.equal(o.headers.get('Idempotency-Key'),key);await new Promise(r=>release=r);return {status:'completed'};};
    const a=run(path,opts,send),b=run(path,opts,send);while(!release)await tick();release();await Promise.all([a,b]);assert.equal(calls,1);
    await run(path,opts,async o=>{assert.notEqual(o.headers.get('Idempotency-Key'),key);return {};});
  }
  let key;
  const opts={method:'POST',body:'{"items":[{"id":1,"version":1}]}'};
  await run('/api/interactions/generate',opts,async o=>{key=o.headers.get('Idempotency-Key');return {status:'generating'};});
  await run('/api/interactions/generate',opts,async o=>{assert.equal(o.headers.get('Idempotency-Key'),key);return {status:'completed'};});
  assert.equal(storage.size,0);
}
submissions().then(()=>console.log('Interaction UI selection, states and submission contracts passed (offline)')).catch(e=>{console.error(e);process.exitCode=1;});
