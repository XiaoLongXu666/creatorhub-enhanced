// Exercise actual work-link routing without a browser or network.
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync('app/web/app.js', 'utf8');
const opened = [], errors = [];
const ctx = vm.createContext({URL, window: {open: (...args) => opened.push(args)}, toast: value => errors.push(value)});
vm.runInContext(source.slice(source.indexOf('function workLink('), source.indexOf('function workCard(')), ctx);
ctx.openWork('tiktok', '123', 'https://www.tiktok.com/@alice/video/123');
assert.strictEqual(opened[0][0], 'https://www.tiktok.com/@alice/video/123');
ctx.openWork('tiktok', '123', 'https://evil.test/@alice/video/123');
ctx.openWork('tiktok', '123');
assert.strictEqual(opened.length, 1);
assert.strictEqual(errors.length, 2);
assert.strictEqual(ctx.workLink('douyin', '123'), 'https://www.douyin.com/video/123');
assert.strictEqual(ctx.workLink('xhs', 'abc'), 'https://www.xiaohongshu.com/explore/abc');
console.log('TikTok work routing passed');
