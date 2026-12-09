// Injected into isolated preview tests only; no real service/identity/AI.
(() => {
  const fallback = window.fetch, batches = [], intents = new Map(), receipts = new Map(), calls = [];
  const flags = document.documentElement.dataset;
  const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  const pf = () => flags.fixtureInteractionPlatform || 'douyin';
  const rows = (platform, kind = 'watch') => Array.from({ length: kind === 'watch' ? 12 : 2 }, (_, n) => ({
    id: (kind === 'watch' ? 101 : kind === 'own_work' ? 201 : 401) + n,
    platform, watch_id: kind === 'watch' ? 21 : 0, aweme_id: 'fixture-work', comment_id: 'cid-' + n,
    text: '固定原评论 ' + n, user_nickname: n < 2 ? '同昵称用户' : '评论用户 ' + n,
    user_uid: n === 2 ? '' : 'uid-' + Math.floor(n / 2), user_sec_uid: n === 2 ? '' : 'sec-' + Math.floor(n / 2),
    like_count: n, create_time: 1788854400, captured_at: '2026-09-08T08:00:00Z',
    watch_source: { id: 21, platform, name: '固定公开作品来源', deleted: false },
  }));
  const source = (row, kind, id) => ({ comment_ref: { platform: row.platform, work_id: row.aweme_id, comment_id: row.comment_id, parent_comment_id: '', root_comment_id: '' },
    author_user_ref: { platform: row.platform, uid: row.user_uid, sec_uid: row.user_sec_uid, display_id: 'display-name', profile_url: '' },
    source_type: kind, source_record_id: id, record_id: row.id, collection_account_id: row.platform === 'xhs' ? 4 : 2,
    collected_at: '2026-09-08T08:00:00Z', completeness: row.user_uid ? 'author_observed' : 'author_pending', identity_source: 'fixture', identity_status: row.user_uid ? 'observed' : 'pending', nickname: row.user_nickname, text: row.text });
  function detail(item) {
    const reasons = [];
    if (flags.fixtureInteractionVerified !== 'true') reasons.push('account_capability_unverified_or_unavailable');
    if (item.source.operation === 'dm.send_first') reasons.push(item.source.author_user_ref.uid ? 'recipient_requires_resolution' : 'recipient_identity_missing');
    if (!item.content) reasons.push('content_required');
    return { ...item, eligible: !reasons.length, reasons, dispatch_enabled: false };
  }
  function batch(id) {
    const b = batches.find(b => b.id === id), items = b.intent_ids.map(i => detail(intents.get(i))), review = {};
    items.forEach(i => review[i.review] = (review[i.review] || 0) + 1);
    return { ...b, items, counts: { selected: b.selected, unique: items.length, deduplicated: b.selected - items.length, review,
      execution: { draft: items.length }, blocked: items.filter(i => !i.eligible).length, generation_failed: items.filter(i => i.generation_error).length } };
  }
  window.fetch = async (input, init = {}) => {
    const url = new URL(typeof input === 'string' ? input : input.url, location.href), path = url.pathname;
    const method = (init.method || 'GET').toUpperCase(), platform = url.searchParams.get('platform') || pf();
    if (method === 'GET' && path === '/api/comment-tasks') return json([
      {id:71,platform,account_id:1,status:'draft',content:'互动草稿任务',interaction_hold:true},
      {id:72,platform,account_id:1,status:'draft',content:'原有历史草稿',interaction_hold:false},
    ]);
    if (path === '/api/comments/batch-delete') { flags.fixtureInteractionDeleted = init.body; return json({deleted:JSON.parse(init.body).ids.length}); }
    if (path === '/api/reports/comments.xlsx') {
      flags.fixtureInteractionExport = url.search;
      return new Response('offline export fixture', {headers:{'Content-Type':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}});
    }
    if (method === 'GET' && path === '/api/accounts') return json([1, 2].map((i) => ({ id: platform === 'xhs' ? i + 2 : i, platform, nickname: i === 1 ? '发送账号' : '采集账号', status: 'active' })));
    if (method === 'GET' && path === '/api/comments') {
      flags.fixtureInteractionQuery = url.search;
      const size = Number(url.searchParams.get('page_size') || 10), page = Number(url.searchParams.get('page') || 1);
      let list = rows(platform); if (url.searchParams.get('q')) list = list.filter(r => r.text.includes(url.searchParams.get('q')));
      return json({ items: list.slice((page - 1) * size, page * size), total: list.length, page, page_size: size, pages: Math.ceil(list.length / size) || 1 });
    }
    if (path === '/api/account-works/301/comments') return json(rows(pf(), 'own_work'));
    if (path === '/api/collections/9/comments') return json(rows(pf(), 'keyword'));
    if (!path.startsWith('/api/interactions/')) return fallback(input, init);
    if (method === 'GET') {
      if (path.endsWith('/targets')) {
        const kind = url.searchParams.get('source_type'), sid = Number(url.searchParams.get('source_record_id'));
        if (sid !== ({ watch: 21, own_work: 301, keyword: 501 })[kind]) return json({ detail: 'source_platform_mismatch' }, 409);
        const rid = Number(url.searchParams.get('record_id'));
        const list = rows(platform, kind).filter(r => !rid || r.id === rid);
        return json({ items: list.map(r => source(r, kind, sid)), has_more: false, platform_complete: false, transport: 'api', status: 'partial', error: '',
          capabilities: ['api', 'browser'].map(transport => ({ platform, transport, status: flags.fixtureInteractionRestricted ? 'restricted' : flags.fixtureInteractionVerified === 'true' ? 'verified' : 'implemented' })) });
      }
      if (/\/intents\/\d+$/.test(path)) return json(detail(intents.get(Number(path.split('/').pop()))));
      if (/\/batches\/\d+$/.test(path)) return json(batch(Number(path.split('/').pop())));
      if (path.endsWith('/batches')) return json({ items: batches.filter(b => b.platform === platform), has_more: false });
    }
    const body = JSON.parse(init.body), key = new Headers(init.headers).get('Idempotency-Key');
    calls.push({ path, method, key, body }); flags.fixtureInteractionCalls = JSON.stringify(calls);
    if (!key) return json({ detail: 'missing key' }, 422);
    const identity = method + path + key;
    if (receipts.has(identity)) {
      const r = receipts.get(identity);
      return JSON.stringify(r.body) === JSON.stringify(body) ? json({ ...r.result, replayed: true }) : json({ detail: 'key conflict' }, 409);
    }
    if (flags.fixtureInteractionFailure === 'network') throw new TypeError('fixture offline');
    if (flags.fixtureInteractionFailure === 'conflict') {
      flags.fixtureInteractionFailure = '';
      const item = intents.get(Number(path.split('/').pop())); if (item) { item.version++; item.content = '服务器较新文案'; }
      return json({ detail: 'stale_draft_version' }, 409);
    }
    let result;
    if (path.endsWith('/batches')) {
      const b = { id: batches.length + 1, platform: body.platform, account_id: body.account_id, operation: body.operation, created_at: '2026-09-08T08:00:00Z', selected: body.targets.length, intent_ids: [] };
      for (const target of body.targets) {
        const row = rows(body.platform, target.source_type).find(r => r.id === target.record_id);
        const src = source(row, target.source_type, target.source_record_id); src.sender = { id: body.account_id, platform: body.platform }; src.operation = body.operation;
        const dup = [...intents.values()].find(i => i.source.sender.id === body.account_id && i.source.operation === body.operation && (body.operation === 'dm.send_first' ? i.source.author_user_ref.uid && i.source.author_user_ref.uid === src.author_user_ref.uid : i.source.comment_ref.comment_id === src.comment_ref.comment_id));
        const id = dup?.id || intents.size + 1;
        if (!dup) intents.set(id, { id, batch_id: b.id, source: src, content: body.content, content_origin: 'manual', version: 1, review: 'draft', approved_version: null, generation_error: '', task_status: 'draft', task_table: body.operation === 'dm.send_first' ? 'accountactiontask' : 'commenttask', task_id: id });
        if (!b.intent_ids.includes(id)) b.intent_ids.push(id);
      }
      batches.push(b); result = { id: b.id, intent_ids: b.intent_ids, selected: b.selected, created: b.intent_ids.length, deduplicated: b.selected - b.intent_ids.length };
    } else if (method === 'PUT') {
      const item = intents.get(Number(path.split('/').pop()));
      if (item.version !== body.version) return json({ detail: 'stale_draft_version' }, 409);
      item.content = body.content; item.version++; item.review = 'draft'; item.approved_version = null; result = detail(item);
    } else {
      const selected = body.items.map(i => intents.get(i.id));
      if (selected.some((i, n) => i.version !== body.items[n].version)) return json({ detail: 'stale_draft_version' }, 409);
      if (path.endsWith('/review')) {
        if (body.decision === 'approved' && selected.some(i => !detail(i).eligible)) return json({ detail: 'account_capability_unverified_or_unavailable' }, 409);
        selected.forEach(i => { i.review = body.decision; i.approved_version = body.decision === 'approved' ? i.version : null; });
        result = { items: selected.map(detail), dispatch_enabled: false };
      } else if (path.endsWith('/generate')) {
        if (flags.fixtureInteractionSlow) await new Promise(resolve => setTimeout(resolve, 600));
        const failed = selected.filter((i, n) => flags.fixtureInteractionFailure === 'ai-disabled' || flags.fixtureInteractionFailure === 'partial' && n === 1);
        selected.forEach(i => { i.version++; i.review = 'draft'; i.approved_version = null; i.generation_error = failed.includes(i) ? 'ai_generation_failed:RuntimeError' : ''; if (!i.generation_error) { i.content = 'AI 文案 ' + i.id; i.content_origin = 'ai'; i.version++; } });
        result = { status: 'completed', items: selected.map(i => ({ id: i.id, version: i.version, error: i.generation_error })) };
      } else throw new Error('unexpected write route ' + path);
    }
    receipts.set(identity, { body, result: structuredClone(result) });
    flags.fixtureInteractionBatchCount = String(batches.length);
    if (flags.fixtureInteractionFailure === 'lost') { flags.fixtureInteractionFailure = ''; throw new TypeError('accepted but response lost'); }
    return json(result);
  };
  document.addEventListener('fixture-interaction-refresh', async () => {
    await refreshComments(true); flags.fixtureInteractionReady = 'true';
  });
  document.addEventListener('fixture-interaction-own', () => openWorkComments(301, pf(), '固定自己的作品'));
  document.addEventListener('fixture-interaction-keyword', () => { COLLECTION_JOB_ID = 9; showCollectionComments(501); });
  document.addEventListener('fixture-interaction-account-change', () => window.CreatorHubInteractions.contextChanged());
})();
