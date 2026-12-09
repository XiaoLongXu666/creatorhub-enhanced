const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/web/app.js', 'utf8');
function fn(name) {
  const match = new RegExp(`^(?:async )?function ${name}\\(`, 'm').exec(source);
  const next = source.indexOf('\n', match.index) + 1;
  return source.slice(match.index, next + /^}$/m.exec(source.slice(next)).index + 1);
}
async function run() {
  const thread = { innerHTML: '', scrollTop: 0, scrollHeight: 500 };
  const requests = [];
  let fail = false, pending;
  const context = vm.createContext({
    document: { querySelectorAll: () => [] },
    $: () => thread, esc: String, fmtTime: String, dmBody: m => m.text,
    markDmRead() {},
    beginViewRequest: () => () => true,
    api: async path => {
      requests.push(path);
      if (path.startsWith('/api/dm/messages')) return [{ id: 1, text: 'saved', create_time: 1 }];
      if (pending) return pending;
      if (fail) return { skipped: true, reason: '账号连续操作后休息中' };
      return path.endsWith('cursor=0')
        ? { fetched: 50, next_cursor: '9223372036854775806', has_more: true }
        : { fetched: 2, next_cursor: '17', has_more: false };
    },
  });
  vm.runInContext(`let HUB_ACC = '1', DM_CONV = null, DM_HISTORY = null, DM_NEW_TARGET = '', PLATFORM = 'douyin';`, context);
  for (const name of ['openDmConv', 'loadDmHistory', 'refreshDmMessages']) vm.runInContext(fn(name), context);
  await context.openDmConv('chat');
  assert.match(thread.innerHTML, /加载更早消息/);
  await context.loadDmHistory(true);
  assert.ok(requests.some(path => path.endsWith('cursor=9223372036854775806')), 'large cursor must stay exact');
  assert.match(thread.innerHTML, /已显示平台当前可获取/);
  fail = true;
  await context.openDmConv('chat');
  assert.match(thread.innerHTML, /账号连续操作后休息中/);
  assert.match(thread.innerHTML, /saved/);
  assert.match(thread.innerHTML, /重试加载/);
  fail = false;
  await context.loadDmHistory(true);
  assert.match(thread.innerHTML, /加载更早消息/);
  let finish;
  pending = new Promise(resolve => { finish = resolve; });
  const old = context.loadDmHistory(true);
  await new Promise(resolve => setImmediate(resolve));
  vm.runInContext(`HUB_ACC = '2'; DM_CONV = null; DM_HISTORY = null;`, context);
  thread.innerHTML = 'other account';
  finish({ next_cursor: '1', has_more: false });
  await old;
  assert.equal(thread.innerHTML, 'other account');
  console.log('DM history UI: pagination, exact cursors, visible errors, retry and account switching passed');
}
run().catch(error => { console.error(error); process.exitCode = 1; });
