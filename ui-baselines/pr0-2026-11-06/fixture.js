// PR 0 only: deterministic records layered over the existing offline demo.
// This file is never loaded by the production application.
(() => {
  const previous = window.fetch.bind(window);
  const deleted = new Set();
  const journal = [];
  const flags = document.documentElement.dataset;
  const json = (value, status = 200) => new Response(JSON.stringify(value), {
    status, headers: { 'Content-Type': 'application/json' }
  });
  const rows = platform => Array.from({length: 25}, (_, i) => ({
    id: 101 + i, platform, watch_id: i % 2 ? 22 : 21,
    aweme_id: 'FIXTURE_WORK_' + String(i % 3 + 1),
    comment_id: 'FIXTURE_COMMENT_' + String(i),
    text: i === 0 || i === 1 ? '相同文本的不同评论，核对目标时不能只看文案。' :
      `固定评论 ${String(i + 1).padStart(2, '0')}：希望了解这条作品的创作过程与细节。`,
    user_nickname: i < 2 ? '同名示例用户' : `示例用户 ${i + 1}`,
    user_sec_uid: platform === 'douyin' ? 'FIXTURE_SEC_' + i : '',
    like_count: 30 - i, create_time: 1788854400 - i * 3600,
    captured_at: new Date(Date.UTC(2026, 8, 8, 8, 10) - i * 3600000).toISOString(),
    reply_to: i % 3 === 0 ? 'FIXTURE_PARENT_' + i : '', is_reply: i % 3 === 0,
    watch_source: {id: i % 2 ? 22 : 21, module: 'comments', platform,
      name: i % 2 ? '任务 B · 同一作品的独立观察' : '任务 A · 日常作品反馈',
      kind: 'user', deleted: false, unassigned: false}
  })).filter(row => !deleted.has(row.id));
  document.addEventListener('pr0-export', () => {
    flags.pr0Journal = JSON.stringify(journal);
    flags.pr0Selection = JSON.stringify([...selComment]);
    flags.pr0Context = JSON.stringify(window.CreatorHubBridge.getContext());
  });
  window.fetch = async (input, init = {}) => {
    const url = new URL(typeof input === 'string' ? input : input.url, location.href);
    const method = (init.method || 'GET').toUpperCase();
    const platform = url.searchParams.get('platform') ||
      (Number(url.searchParams.get('account_id')) === 2 ? 'xhs' :
        document.body.classList.contains('pf-xhs') ? 'xhs' : 'douyin');
    if (url.pathname.startsWith('/api/')) journal.push({method, path: url.pathname, query: url.search, body: init.body || null});
    if (method === 'POST' && url.pathname === '/api/comments/batch-delete') {
      if (flags.pr0DeleteFail === 'true') return json({detail: '固定模拟删除失败'}, 500);
      const body = JSON.parse(init.body); body.ids.forEach(id => deleted.add(id));
      flags.pr0DeleteBody = JSON.stringify(body);
      return json({ok: true, deleted: body.ids.length});
    }
    // Opening an existing DM view marks its simulated conversation read.
    if (method === 'POST' && url.pathname.endsWith('/mark-read')) return json({ok: true});
    if (method === 'POST' && url.pathname.endsWith('/fetch-history')) return json({ok: true, fetched: 0, has_more: false, next_cursor: '0'});
    if (method !== 'GET') {
      flags.pr0ForbiddenWrite = `${method} ${url.pathname}`;
      return json({detail: 'PR0: action forbidden in capture fixture'}, 403);
    }
    if (url.pathname === '/api/comments') {
      const q = url.searchParams; let list = rows(platform);
      if (q.has('watch_id')) list = list.filter(x => String(x.watch_id) === q.get('watch_id'));
      if (q.get('q')) list = list.filter(x => (x.text + x.user_nickname).includes(q.get('q')));
      if (q.get('reply_type')) list = list.filter(x => q.get('reply_type') === 'reply' ? x.is_reply : !x.is_reply);
      if (q.get('min_like_count')) list = list.filter(x => x.like_count >= Number(q.get('min_like_count')));
      if (q.get('captured_from')) list = list.filter(x => Date.parse(x.captured_at) >= Date.parse(q.get('captured_from')));
      if (q.get('captured_before')) list = list.filter(x => Date.parse(x.captured_at) < Date.parse(q.get('captured_before')));
      if (['oldest', 'captured_asc'].includes(q.get('sort'))) list.reverse();
      const page = Number(q.get('page') || 1), pageSize = Number(q.get('page_size') || 10);
      return json({items: list.slice((page - 1) * pageSize, page * pageSize), total: list.length,
        page, page_size: pageSize, pages: Math.max(1, Math.ceil(list.length / pageSize)), watch_source: null});
    }
    if (/^\/api\/account-works\/\d+\/comments$/.test(url.pathname)) return json(rows(platform).slice(0, 4));
    if (url.pathname === '/api/comment-tasks') return json(
      ['draft', 'pending', 'doing', 'done', 'failed', 'uncertain', 'canceled'].map((status, i) => ({
        id: 71 + i, platform, account_id: platform === 'xhs' ? 2 : 1,
        content: '感谢反馈，这是一条固定的审核示例回复。', aweme_id: 'FIXTURE_WORK_1',
        target_comment_id: 'FIXTURE_COMMENT_' + i, target_nick: '示例用户',
        scheduled_at: '2026-09-09T03:00:00', method: 'browser', status,
        error: status === 'uncertain' ? '提交后未取得明确结果，请核对' : status === 'failed' ? '固定失败示例' : ''
      })));
    return previous(input, init);
  };
})();
