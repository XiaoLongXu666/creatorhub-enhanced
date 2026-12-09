// Render the real queue row function offline; no API or browser execution.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/web/app.js', 'utf8');
const context = vm.createContext({
  esc: value => String(value ?? ''), jsArg: JSON.stringify,
  PF_NAME: {douyin: '抖音'}, TASK_QUEUE_SELECTED: new Set(),
  taskQueueDate: value => value, taskQueueSourceLabel: () => '评论任务',
});
vm.runInContext(
  source.slice(source.indexOf('const TASK_QUEUE_RAW_STATUS'), source.indexOf('function updateTaskQueuePlatformLabel')) +
  source.slice(source.indexOf('function taskQueueRow('), source.indexOf('function updateTaskQueueSelection(')) +
  '\nthis.render = taskQueueRow;', context);
const base = {id: 51, queue_type: 'comments', queue_label: '自动评论', platform: 'douyin',
  title: 'fixture', account_id: 1, source_tab: 'autocomment'};
const draft = context.render({...base, status: 'draft', state: 'blocked', interaction_hold: true,
  blocked_reason: '请在互动草稿批次中提交已审核批次'});
assert.match(draft, /草稿未入队/);
assert.match(draft, /待确认提交/);
assert.match(draft, /提交已审核批次/);
assert.doesNotMatch(draft, /等待执行|尽快执行|风控延后|草稿待审/);
const queued = context.render({...base, status: 'pending', state: 'pending', interaction_hold: false});
assert.match(queued, /等待执行/);
assert.match(queued, /尽快执行/);
assert.doesNotMatch(queued, /草稿未入队/);
const cooldown = context.render({...base, status: 'pending', state: 'blocked',
  interaction_hold: false, blocked_reason: '账号风控冷却', next_allowed_at: '2026-11-07T15:00:00Z'});
assert.match(cooldown, /等待条件/);
assert.match(cooldown, /账号风控冷却/);
assert.match(cooldown, /最早继续/);
console.log('Task queue draft, pending and cooldown labels passed (offline)');
