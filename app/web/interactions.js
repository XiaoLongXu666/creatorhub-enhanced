// Original tasks own execution; reviewed single/batch releases use live browser checks.
(() => {
  const buffers = new Map();
  let state = null, origin = null, serviceReady = false;
  async function checkService() {
    if (serviceReady) return;
    try {
      const result = await api('/api/interactions/batches?limit=1');
      if (!Array.isArray(result.items)) throw new Error('互动接口返回格式不匹配，请重启 CreatorHub 并强制刷新页面。');
      serviceReady = true;
    } catch (error) {
      if (error.status === 404) throw new Error('当前运行的 CreatorHub 服务尚未加载互动接口。请停止旧服务并从当前项目目录重新启动，再按 Ctrl+Shift+R 强制刷新页面。');
      throw error;
    }
  }
  const label = op => op === 'dm.send_first' ? '私信草稿' : '公开回复草稿';
  const reasons = {
    exact_comment_identity_missing: '目标评论身份不完整，不能精准回复',
    recipient_identity_missing: '私信收件人身份缺失（昵称不能作为身份）',
    recipient_requires_resolution: '收件人尚需平台身份解析，首次联系资格待确认',
    account_capability_unverified_or_unavailable: '账号能力尚未验证或不可用',
    account_capability_unverified: '能力待验证', transport_unavailable: '操作通道不可用',
    explicit_single_transport_required: '操作受限制：需要验证明确的单一执行通道',
    unsupported_platform: '平台不支持该操作', sender_unavailable_or_changed: '发送账号不可用或身份已变化',
    existing_task_not_editable: '关联任务已释放、取消或执行过，不能作为新草稿选择和编辑', content_required: '文案为空，请先保存内容',
    write_receipt_exists_reconcile_first: '已有写入记录，必须先核对结果',
    generation_in_progress_or_interrupted: '生成中或已中断，请核对本次请求',
    execution_preflight_unavailable: '执行资格检查暂不可用', task_deferred: '账号操作受限制，请稍后检查',
    browser_operation_not_implemented: '该平台尚无可用的严格网页执行器',
    recipient_is_sender: '私信目标与发送账号相同',
    already_released_no_automatic_retry: '此任务已经提交，不能重复释放',
    task_not_editable_or_requires_reconciliation: '任务已入队或存在执行记录，不能重复提交',
    stale_draft_version: '草稿版本已变化，请刷新并重新审核',
    browser_logged_in_identity_missing_or_mismatch: '网页登录身份无法确认或与发送账号不一致，已停止',
    browser_identity_response_missing: '网页未返回当前登录用户身份，已停止；请检查该账号网页登录状态',
    browser_identity_fields_missing: '本人身份响应缺少必要 UID 或 sec_uid，无法确认发送账号，已停止',
    browser_identity_response_unreadable: '本人身份响应读取失败或超时，已停止',
    browser_identity_request_failed: '本人身份检查网络请求失败，已停止',
    browser_identity_navigation_failed: '本人页面加载失败，无法确认发送账号，已停止',
    browser_identity_response_http_error: '平台身份检查返回 HTTP 错误，已停止；请查看下方诊断',
    browser_identity_response_rejected: '平台拒绝本人身份检查，已停止；请检查登录状态或平台限制',
    browser_logged_in_identity_mismatch: '网页当前登录账号与所选发送账号不一致，已停止；请核对账号',
    browser_account_identity_incomplete: '本地发送账号缺少必要身份，请先同步账号身份',
    browser_login_required: '网页当前未登录或跳转登录页，已停止',
    browser_session_identity_unavailable: '浏览器缺少可核对的登录会话，已停止',
    comment_target_work_page_mismatch: '网页未停留在指定作品，已停止定位评论',
    comment_target_dom_unavailable: '无法读取评论区结构，已停止；不能判断评论已删除',
    comment_target_binding_ambiguous: '目标评论 ID 对应多个可见节点或身份冲突，已停止',
    comment_target_changed_before_reply: '回复前目标评论节点发生变化，已停止',
    comment_target_reply_entry_ambiguous: '目标评论已找到，但无法唯一识别其回复入口，已停止',
    comment_target_not_loaded: '等待并滚动后仍未加载评论区，请检查作品访问及评论区状态',
    comment_target_id_unavailable: '评论区已加载，但当前页面结构未提供可可靠绑定的评论 ID，已停止',
    comment_target_not_found_in_loaded_rows: '本次有限滚动范围内未找到指定评论 ID；可能尚未加载、已删除或不可访问，已停止',
    comment_target_search_limit: '已达到本次评论定位的时长、滚动或节点上限，尚未找到目标；不代表评论已删除，已停止',
    comment_target_loading_stalled: '已到达当前加载区域底部，连续等待后仍无新增评论；尚未找到目标，已停止',
    comment_editor_unavailable: '评论输入框已消失或不可见，已停止',
    comment_content_not_ready: '评论输入框尚未显示文案，已停止',
    comment_submit_not_found: '当前评论输入区域内未找到发送或发布控件，已停止',
    comment_submit_scope_ambiguous: '无法确定唯一评论编辑区域，已停止',
    comment_submit_ambiguous: '当前评论编辑区域有多个可见发送控件，已停止',
    comment_submit_disabled: '等待后评论发送控件仍被禁用，已停止；请检查网页提示',
    comment_submit_not_ready: '等待后评论发送控件仍未就绪，已停止',
    comment_submit_changed: '提交前评论发送控件发生变化，已停止',
    browser_account_changed_before_submit: '浏览器账号在执行前发生变化，已停止',
    web_dm_entry_unavailable: '当前网页没有唯一可用的私信入口',
    web_dm_editor_unavailable: '私信输入框不可用；可能受权限或网页能力限制',
    web_dm_send_entry_unavailable: '网页发送入口不可用，未降级为回车发送',
    web_conversation_creation_unverified: '网页建会请求尚未验证，已阻止提交',
    web_dm_request_schema_unverified: '网页私信协议已变化或尚未验证，已阻止提交',
    conversation_creation_unconfirmed: '建会结果未知，不能继续发消息或重复建会',
    accepted_not_confirmed: '平台已接受提交，但消息写入尚未确认，请人工核对',
    service_worker_write_cannot_be_verified: '当前网页请求由 Service Worker 接管，无法安全核对写入',
    websocket_write_guard_unavailable: '当前浏览器版本无法拦截未知私信通道，已停止',
    task_target_changed: '目标已变化，请重新核对', task_binding_changed: '账号或目标已变化，请重新核对',
  };
  function reasonText(value) {
    if (reasons[value]) return reasons[value];
    if (String(value).startsWith('recipient_contact_restricted:')) return '收件人或平台限制联系：' + String(value).split(':').slice(1).join(':');
    if (String(value).startsWith('ai_generation_failed:')) return 'AI 生成失败，请检查现有 AI 配置；仍可手工编辑';
    return String(value || '');
  }
  function identityDiagnostic(outcome) {
    const entry = (outcome?.evidence || []).find(e => typeof e === 'string' && e.startsWith('browser_identity_check:'));
    if (!entry) return '';
    try {
      const info = JSON.parse(entry.slice('browser_identity_check:'.length));
      return `身份检查：本人接口请求 ${info.requests_seen} 次，响应 ${info.responses_seen} 次；HTTP ${info.http_status ?? '无响应'}；身份字段 ${(info.identity_fields || []).join('、') || '未取得'}；补充只读检查 ${info.read_retried ? '已进行' : '未进行'}`;
    } catch { return ''; }
  }
  function commentTargetDiagnostic(outcome) {
    const entry = (outcome?.evidence || []).find(e => typeof e === 'string' && e.startsWith('comment_target_check:'));
    if (!entry) return '';
    try {
      const info = JSON.parse(entry.slice('comment_target_check:'.length));
      const modes = {attribute: '评论 ID 属性', row_props: '评论节点绑定数据'};
      const stops = {matched: '已匹配', timeout: '达到时长上限', scroll_limit: '达到滚动上限', row_limit: '达到节点上限', no_progress: '底部连续无新增'};
      const containers = {comments: '评论区', document: '整页'};
      return `评论定位：本次采样 ${info.rows} 行，可识别 ID ${info.identified} 行，目标匹配 ${info.matches} 行，冲突 ${info.conflicts} 行；滚动 ${info.scrolls} 次；定位方式 ${modes[info.binding_mode] || '未确认'}` +
        (info.unique_seen == null ? '' : `；累计识别 ${info.unique_seen} 个不同评论；滚动区域 ${containers[info.scroll_container] || '未滚动'}；耗时 ${info.elapsed_seconds} 秒；停止原因 ${stops[info.stop_reason] || '校验未通过'}`);
    } catch { return ''; }
  }
  function commentSubmitDiagnostic(outcome) {
    const entry = (outcome?.evidence || []).find(e => typeof e === 'string' && e.startsWith('comment_submit_check:'));
    if (!entry) return '';
    try {
      const info = JSON.parse(entry.slice('comment_submit_check:'.length));
      return `发送控件检查：编辑区域层级 ${info.scope_depth}，可见候选 ${info.visible_candidates} 个；按钮 ${info.label || '未识别'}；${info.enabled ? '已就绪' : '未就绪'}；等待 ${info.waited_seconds} 秒`;
    } catch { return ''; }
  }
  function status(item) {
    return item.review === 'approved' ? ['done', '审核通过'] :
      item.review === 'rejected' ? ['failed', '审核驳回'] : ['pending', '草稿待审'];
  }
  const pill = (tone, text) => `<span class="pill ${tone}">${esc(text)}</span>`;
  function flags(item) {
    const [tone, text] = status(item);
    const execution = {pending: item.blocked_reason ? '已入队 · 等待执行条件' : '已入队', doing: '执行中', done: '写入已确认', uncertain: '结果待确认', failed: '执行失败', canceled: '已取消（不代表未发送）'};
    return pill(tone, text) + (execution[item.task_status] ? ' ' + pill(item.task_status === 'done' ? 'done' : item.task_status === 'failed' ? 'failed' : 'pending', execution[item.task_status]) : '') + (item.generation_error ? ' ' + pill('failed', reasonText(item.generation_error)) : '') +
      (item.task_status === 'draft' ? ' ' + pill('pending', item.eligible && item.review === 'approved' ? '可提交 · 网页待自动检查' : item.eligible ? '待审核后提交' : '受限 · 查看原因') : '');
  }
  function notify(text, error = false) {
    const el = $('interaction-feedback');
    el.textContent = text; el.setAttribute('role', error ? 'alert' : 'status');
  }
  function contextChanged() {
    if (state) {
      state.stale = true;
      notify('平台或账号已切换。已保留输入；请关闭后在当前范围重新打开草稿。', true);
      updateButtons();
    }
  }
  function open(title) {
    const modal = $('interaction-modal');
    if (modal.style.display === 'none') { origin = document.activeElement; modal.style.display = 'flex'; modalOpened(modal); }
    $('interaction-title').textContent = title;
    $('interaction-notice').textContent = '审核与生成不会发送。单条或批次提交后，浏览器自动检查账号、准确目标与操作入口；符合条件才发送。';
    notify(''); $('interaction-title').focus({ preventScroll: true });
  }
  function remember() {
    if (state?.kind === 'editor' && state.dirty) buffers.set(state.item.id, { text: $('interaction-content').value, version: state.item.version });
  }
  async function discard(message = '尚有未保存文案。确认放弃这些本地修改？') {
    if (!state?.dirty) return true;
    const ok = await uiConfirm({ title: '保留或放弃修改', message, okText: '放弃修改' });
    if (ok && state.kind === 'editor') buffers.delete(state.item.id);
    return ok;
  }
  async function close() {
    if (state?.busy) return;
    // Closing preserves the edit buffer; revisiting never silently replaces it.
    remember();
    const modal = $('interaction-modal'); modal.style.display = 'none'; modalClosed(modal);
    window.dispatchEvent(new Event('creatorhub:interaction-closed'));
    if (origin?.isConnected) setTimeout(() => origin.focus({ preventScroll: true }), 0);
  }
  function button(text, action, extra = '') {
    return `<button type="button" class="ghost sm" data-interaction-action="${action}" ${extra}>${text}</button>`;
  }
  function updateButtons() {
    if (!state) return;
    $('interaction-modal').setAttribute('aria-busy', String(!!state.busy));
    $('interaction-body').inert = !!state.busy || !!state.stale;
    $('interaction-modal').querySelector('.pv-close').disabled = !!state.busy;
    document.querySelectorAll('#interaction-actions button').forEach(b => {
      b.disabled = !!state.busy || (state.stale && b.dataset.interactionAction !== 'close') || b.dataset.disabled === 'true';
      if (state.retry && !['reconcile', 'reload', 'close'].includes(b.dataset.interactionAction)) b.disabled = true;
      if ((state.conflict || state.dirty) && ['qualification', 'release', 'resolve'].includes(b.dataset.interactionAction)) b.disabled = true;
      if (state.conflict && ['save', 'generate', 'approve', 'reject'].includes(b.dataset.interactionAction)) b.disabled = true;
    });
    if (state.kind === 'batch') syncBatch();
  }
  async function run(work) {
    if (!state || state.busy || state.stale) return;
    const current = state;
    current.busy = true; updateButtons();
    try { await work(current); }
    catch (e) {
      if (!state || state.stale) return;
      const conflict = e.status === 409;
      if (conflict) current.conflict = true;
      notify(conflict ? '版本冲突或审核资格不足：请重新读取服务器状态，再核对文案并审核。' : e.message || '操作失败，输入已保留', true);
    } finally {
      current.busy = false; if (state) state.busy = false; updateButtons();
    }
  }
  function errorMessage(e) {
    return e.status === 409 ? '版本冲突或资格不满足，请读取服务器版本后重新核对。' :
      e.status && e.status < 500 ? `操作未完成：${e.message}` : '服务器返回结果不确定，输入已保留。请核对本次提交，勿另建重复操作。';
  }
  async function write(current, path, body, method = 'POST') {
    if (!window.CreatorHubSubmissions) { notify('幂等提交组件不可用；请刷新应用后重试。当前内容已保留。', true); return null; }
    const submission = { path, body, method };
    try {
      const result = await api(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      if (result.status === 'generating') {
        current.retry = submission;
        notify('生成中或已中断；可核对本次提交。重新读取后可用新版本明确重新生成，不会自动重试。', true);
        retryButtons(); return null;
      }
      current.retry = null;
      return result;
    } catch (e) {
      if (!e.status || e.status >= 500) { current.retry = submission; retryButtons(); }
      if (e.status === 409) { current.conflict = true; retryButtons(); }
      notify(errorMessage(e), true);
      return null;
    }
  }
  function retryButtons() {
    for (const [text, action] of [['核对本次提交', 'reconcile'], ['重新读取服务器状态', 'reload']]) {
      if (action === 'reconcile' && !state.retry) continue;
      if (!$('interaction-actions').querySelector(`[data-interaction-action="${action}"]`)) $('interaction-actions').insertAdjacentHTML('beforeend', button(text, action));
    }
  }
  async function startSelection(platform, operation, targets) {
    if (state?.busy || platform !== PLATFORM || !targets.length ||
        !['comments.reply_exact', 'dm.send_first'].includes(operation)) return;
    remember();
    state = { kind: 'create', operation, platform, targets: targets.map(target => ({ ...target })), valid: [], accounts: [], dirty: false };
    open(label(operation));
    $('interaction-body').innerHTML = '<p class="mut">正在读取发送账号…</p>'; $('interaction-actions').innerHTML = button('关闭', 'close');
    await run(async current => {
      await checkService();
      current.accounts = await api('/api/accounts?platform=' + encodeURIComponent(current.platform));
      if (current !== state || current.stale) return;
      $('interaction-body').innerHTML = `<label class="field" for="interaction-account">发送账号（可以不同于采集账号）</label><select id="interaction-account"><option value="">请选择发送账号</option>${current.accounts.filter(a => a.platform === current.platform).map(a => `<option value="${a.id}">${esc(a.nickname || `账号 #${a.id}`)} · #${a.id}${a.status !== 'active' ? '（账号不可用）' : ''}</option>`).join('')}</select>
        <p id="interaction-validation" class="hint" role="status">已选 ${current.targets.length} 条。选择发送账号后校验来源与资格；昵称不能作为收件人身份。</p>
        <label class="field" for="interaction-content">${label(operation)}初始文案（可留空，创建后逐条编辑）</label><textarea id="interaction-content" rows="4" maxlength="${operation === 'dm.send_first' ? 500 : 200}"></textarea>`;
    $('interaction-actions').innerHTML = button('关闭', 'close') + button('确认创建草稿', 'create', 'data-disabled="true"');
      $('interaction-account').onchange = validateTargets;
    });
  }
  async function validateTargets() {
    await run(async current => {
      current.accountId = Number($('interaction-account').value); current.valid = [];
      $('interaction-actions').querySelector('[data-interaction-action="create"]').dataset.disabled = 'true';
      if (!current.accountId) { $('interaction-validation').textContent = '请选择发送账号。'; return; }
      const errors = [], blocked = [], selected = current.targets;
      $('interaction-validation').textContent = '正在校验实际选中来源…';
      for (let i = 0; i < selected.length; i += 10) {
        if (current.stale || current !== state) return;
        const results = await Promise.all(selected.slice(i, i + 10).map(async target => {
          if (!target.source_record_id) return { error: '记录未关联可确认来源，请从作品评论中选择' };
          try {
            const params = new URLSearchParams({ ...target, account_id: current.accountId, platform: current.platform, operation: current.operation });
            const data = await api('/api/interactions/targets?' + params);
            const row = data.items?.find(r => r.record_id === target.record_id);
            if (!row) return { error: `来源评论 #${target.record_id} 已不存在或不在当前范围` };
            const why = [];
            if (current.operation === 'comments.reply_exact' && !row.comment_ref.comment_id) why.push(reasons.exact_comment_identity_missing);
            if (current.operation === 'dm.send_first' && (!row.author_user_ref.uid ||
                current.platform === 'douyin' && (!row.author_user_ref.sec_uid || !/^[0-9]+$/.test(row.author_user_ref.uid)))) why.push(reasons.recipient_identity_missing);
            if (!data.browser_execution?.enabled) why.push(reasonText(data.browser_execution?.reason || 'browser_operation_not_implemented'));
            if (current.accounts.find(a => a.id === current.accountId)?.status !== 'active') why.push('账号权限或登录状态不满足');
            return { target, why, row };
          } catch (e) { return { error: `来源 #${target.record_id} 校验失败：${e.message}` }; }
        }));
        for (const r of results) if (r.error) errors.push(r.error); else { current.valid.push(r.target); if (r.why.length) blocked.push(r.why.join('；')); }
      }
      if (current.stale || current !== state) return;
      $('interaction-validation').textContent = `可创建 ${current.valid.length} 条来源草稿（服务端按目标去重）；暂不能执行 ${blocked.length} 条；无法确认来源 ${errors.length} 条。${[...new Set([...blocked, ...errors])].join('。')} 草稿创建与审核均不会发送；提交后自动检查网页目标和操作权限。`;
      $('interaction-actions').querySelector('[data-interaction-action="create"]').dataset.disabled = String(!current.valid.length || current.valid.length > 200);
      if (current.valid.length > 200) $('interaction-validation').textContent += ' 每批最多 200 条，请减少选择。';
    });
  }
  async function create(current) {
    if (!current.valid.length || !current.accountId) return;
    const confirmed = await uiConfirm({ title: '确认创建' + label(current.operation), message: $('interaction-validation').textContent + ` 发送账号 #${current.accountId} · ${PF_NAME[current.platform] || current.platform}。`, okText: '创建草稿' });
    if (!confirmed || current.stale) return;
    const result = await write(current, '/api/interactions/batches', { account_id: current.accountId, platform: current.platform, operation: current.operation, targets: current.valid, content: $('interaction-content').value });
    if (result) await loadBatch(result.id, current.platform);
  }
  async function batches(accountId = null) {
    if (state?.busy) return;
    remember();
    state = { kind: 'list', platform: PLATFORM, accountId, offset: 0 };
    open('互动草稿批次'); await run(loadBatches);
  }
  async function loadBatches(current) {
    await checkService();
    const params = new URLSearchParams({ platform: current.platform, offset: current.offset, limit: 20 });
    if (current.accountId) params.set('account_id', current.accountId);
    const result = await api('/api/interactions/batches?' + params);
    if (state !== current || current.stale) return;
    current.hasMore = result.has_more;
    $('interaction-body').innerHTML = (result.items || []).map(batch => `<article class="collection-comment"><b>批次 #${batch.id} · ${label(batch.operation)}</b><p class="mut">${esc(PF_NAME[batch.platform] || batch.platform)} · 发送账号 #${batch.account_id} · ${esc(batch.created_at)}</p><button class="ghost sm" data-batch-id="${batch.id}">查看批次详情</button></article>`).join('') || '<p class="mut">当前范围暂无互动草稿。</p>';
    $('interaction-actions').innerHTML = button('关闭', 'close') + button('上一页', 'previous', `data-disabled="${!current.offset}"`) + button('下一页', 'next', `data-disabled="${!result.has_more}"`) + button('刷新批次', 'reload');
  }
  async function loadBatch(id, platform = state.platform) {
    const current = state;
    const result = await api('/api/interactions/batches/' + id);
    if (current !== state || current.stale) return;
    state = { kind: 'batch', platform, batch: result, selected: new Set(), busy: current.busy };
    open(`互动草稿 · 批次 #${id}`); renderBatch();
  }
  function renderBatch() {
    const { batch, selected } = state, counts = batch.counts;
    $('interaction-body').innerHTML = `<p class="hint">${esc(PF_NAME[batch.platform] || batch.platform)} · 发送账号 #${batch.account_id} · ${label(batch.operation)}<br>草稿 ${counts.unique} · 去重复用 ${counts.deduplicated || 0} · 待审 ${counts.review.draft || 0} · 通过 ${counts.review.approved || 0} · 驳回 ${counts.review.rejected || 0} · 阻塞 ${counts.blocked} · AI 失败 ${counts.generation_failed}<br>已入队 ${counts.execution.pending || 0} · 执行中 ${counts.execution.doing || 0} · 已确认 ${counts.execution.done || 0} · 失败 ${counts.execution.failed || 0} · 结果未知 ${counts.execution.uncertain || 0}</p>
      <div class="toolbar-actions"><label class="watch-record-selection"><input type="checkbox" id="interaction-batch-all" aria-label="全选可编辑草稿" aria-describedby="interaction-batch-hint">全选</label>${button('AI 批量生成', 'generate')}${button('审核选中草稿', 'approve')}${button('驳回选中草稿', 'reject')}</div><p id="interaction-batch-hint" class="mut" role="status"></p>
      ${batch.items.map(item => `<article class="collection-comment"><div class="collection-comment-head"><label class="watch-record-selection"><input type="checkbox" data-intent-select="${item.id}" aria-label="选择草稿 ${item.id}" ${item.error || item.editable === false ? 'disabled' : ''}><b>草稿 #${item.id} · 版本 ${item.version}</b></label>${item.error ? pill('failed', item.error) : flags(item)}</div>${item.error ? '' : `<p class="wc-text">${esc(item.content || '（空草稿）')}</p><p class="mut">${esc([...(item.reasons || []), item.task_error].filter(Boolean).map(reasonText).join('；'))}</p><button class="ghost sm" data-intent-id="${item.id}">编辑草稿与查看来源</button>`}</article>`).join('')}`;
    $('interaction-actions').innerHTML = button('关闭', 'close') + button('返回批次列表', 'list') + button('刷新批次', 'reload') + button('提交已审核批次', 'release-batch', `data-disabled="${!batch.items.some(i => i.review === 'approved' && i.editable)}"`);
    $('interaction-batch-all').onchange = e => {
      selected.clear();
      if (e.target.checked) selectableBatchItems().forEach(i => selected.add(i.id));
      syncBatch();
    };
    syncBatch();
  }
  function selectableBatchItems() {
    return state.batch.items.filter(i => !i.error && i.editable !== false);
  }
  function syncBatch() {
    const selectable = selectableBatchItems(), allowed = new Set(selectable.map(i => i.id));
    for (const id of state.selected) if (!allowed.has(id)) state.selected.delete(id);
    const rows = selectable.filter(i => state.selected.has(i.id));
    const all = $('interaction-batch-all'), eligible = rows.length > 0 && rows.every(i => i.review_eligible);
    all.disabled = !selectable.length || !!(state.busy || state.stale || state.retry || state.conflict);
    all.checked = rows.length > 0 && rows.length === selectable.length;
    all.indeterminate = rows.length > 0 && !all.checked;
    document.querySelectorAll('#interaction-body [data-intent-select]').forEach(cb => {
      cb.checked = state.selected.has(Number(cb.dataset.intentSelect));
    });
    const excluded = state.batch.items.length - selectable.length;
    const hint = $('interaction-batch-hint');
    if (!selectable.length) {
      const reused = state.batch.counts.deduplicated || 0;
      hint.textContent = state.batch.items.length
        ? `本批次没有可选择的可编辑草稿。${reused ? `${reused} 条选中来源命中去重，复用了历史记录。` : ''}已释放、取消、失败或有写入回执的任务不能重新选择、生成或提交。可查看各条状态及原因；本次不会重建或重发任务。`
        : '本批次暂无草稿，无法全选。';
    } else {
      const scope = `可选 ${selectable.length} 条${excluded ? `；${excluded} 条历史或不可用记录不参与全选` : ''}。`;
      hint.textContent = scope + (rows.length ? `已选 ${rows.length} 条。${eligible ? '可以审核文案，仍不会发送。' : '审核不可用：' + [...new Set(rows.flatMap(i => i.review_reasons || []).map(reasonText))].join('；')}` : '未选择草稿，批量生成与审核不可用。');
    }
    document.querySelectorAll('#interaction-body [data-interaction-action]').forEach(b => {
      b.disabled = !!(state.busy || state.stale || state.retry || state.conflict) || !rows.length || (b.dataset.interactionAction === 'approve' && !eligible);
    });
  }
  async function editor(id, batchId = state?.batch?.id) {
    if (state?.busy && state.kind === 'editor') return;
    const current = state;
    const item = await api('/api/interactions/intents/' + id);
    if (current !== state || current?.stale) return;
    const saved = buffers.get(id);
    state = { kind: 'editor', platform: item.source.comment_ref.platform, item, batchId: batchId || item.batch_id,
      buffer: saved?.text ?? item.content, dirty: !!saved, conflict: !!saved && saved.version !== item.version, busy: current?.busy };
    open('编辑' + label(item.source.operation)); renderEditor();
  }
  function renderEditor() {
    const { item } = state, source = item.source, ref = source.comment_ref, user = source.author_user_ref;
    $('interaction-body').innerHTML = `<p class="hint">${esc(PF_NAME[state.platform] || state.platform)} · 发送账号 #${source.sender.id}（创建后固定） · 采集账号 ${source.collection_account_id ? '#' + source.collection_account_id : '未记录'}<br>${source.operation === 'comments.reply_exact' ? '精准回复目标评论：' + esc(ref.comment_id || '缺失，不能执行') : '首次私信收件人（昵称仅供展示）：'}<br>作品 ${esc(ref.work_id)} · 评论 ${esc(ref.comment_id)}${ref.parent_comment_id ? ' · 父评论 ' + esc(ref.parent_comment_id) : ''}</p>
      <p class="mut">${esc(source.nickname || '匿名')} · UID: ${esc(user.uid || '缺失')} · sec_uid: ${esc(user.sec_uid || '未提供')} · 展示号: ${esc(user.display_id || '未提供')}</p><div class="rp-src">原评论：${esc(source.text || '（空评论）')}</div>
      <p>${flags(item)}</p><p class="mut">${esc((item.reasons || []).map(reasonText).join('；'))}</p><label class="field" for="interaction-content">${label(source.operation)} · 版本 ${item.version}</label><textarea id="interaction-content" rows="5" maxlength="${source.operation === 'dm.send_first' ? 500 : 200}" ${item.editable === false ? 'readonly' : ''}>${esc(state.buffer)}</textarea>`;
    const locked = `data-disabled="${item.editable === false}"`;
    $('interaction-actions').innerHTML = button('关闭', 'close') + button('返回批次', 'batch') + button('保存草稿', 'save', locked) + button('AI 重新生成', 'generate', locked) +
      button('审核通过', 'approve', `data-disabled="${!item.review_eligible || state.conflict || state.dirty}"`) + button('驳回草稿', 'reject', locked) + button('读取服务器版本', 'reload') +
      button('查看发送资格', 'qualification') +
      button('单条执行', 'release', `data-disabled="${!item.eligible || item.review !== 'approved' || state.dirty}"`) +
      button('人工核对结果', 'resolve', `data-disabled="${item.task_status !== 'uncertain'}"`);
    $('interaction-body').insertAdjacentHTML('beforeend', `<p class="mut">网页检查：入队后由浏览器自动核对登录账号、准确目标和可用入口；审核通过不保证平台允许发送。<br>${esc(reasonText(item.task_error || ''))}${item.write_outcome ? '<br>提交状态：' + esc(item.write_outcome.submission_state) + ' · 结果：' + esc(item.write_outcome.state) + '<br>平台对象：' + esc(item.write_outcome.result_id || '未确认') + '<br>' + esc((item.write_outcome.related_ids || []).map(([k,v]) => k + ': ' + v).join(' · ')) : ''}</p>`);
    const diagnostic = identityDiagnostic(item.write_outcome);
    if (diagnostic) $('interaction-body').insertAdjacentHTML('beforeend', `<p class="mut">${esc(diagnostic)}</p>`);
    const targetDiagnostic = commentTargetDiagnostic(item.write_outcome);
    if (targetDiagnostic) $('interaction-body').insertAdjacentHTML('beforeend', `<p class="mut">${esc(targetDiagnostic)}</p>`);
    const submitDiagnostic = commentSubmitDiagnostic(item.write_outcome);
    if (submitDiagnostic) $('interaction-body').insertAdjacentHTML('beforeend', `<p class="mut">${esc(submitDiagnostic)}</p>`);
    if (state.conflict) notify('版本冲突：已保留本地编辑，请读取并确认服务器版本后再保存。', true);
    else if (state.dirty) notify('已恢复未保存修改；本地文案尚未审核，保存后需重新审核。');
    $('interaction-content').oninput = () => {
      state.buffer = $('interaction-content').value; state.dirty = state.buffer !== state.item.content;
      if (state.dirty) remember(); else buffers.delete(item.id);
      if (!state.retry && !state.conflict) notify(state.dirty ? '有未保存修改；本地文案尚未审核，保存后原审核失效。' : '文案与服务器一致。');
      const approve = $('interaction-actions').querySelector('[data-interaction-action="approve"]');
      approve.dataset.disabled = String(state.dirty || !item.review_eligible || state.conflict); updateButtons();
    };
    updateButtons();
  }
  function selection(current) {
    return current.kind === 'editor' ? [{ id: current.item.id, version: current.item.version }] :
      current.batch.items.filter(i => current.selected.has(i.id)).map(i => ({ id: i.id, version: i.version }));
  }
  async function refreshAfter(current, result) {
    if (current.stale) return;
    if (current.kind === 'create') return loadBatch(result.id, current.platform);
    if (current.kind === 'editor') {
      const item = await api('/api/interactions/intents/' + current.item.id);
      if (current.stale) return;
      current.item = item;
      if (current.dirty && result.items?.some(i => i.error)) {
        remember(); renderEditor(); notify('AI 生成失败，未保存的手工文案已保留。', true); return;
      }
      current.buffer = item.content; current.dirty = false; current.conflict = false;
      buffers.delete(item.id); renderEditor();
    } else await loadBatch(current.batch.id);
    const failed = result.items?.filter(i => i.error).length || 0;
    notify(failed ? `已处理，${failed} 条生成失败；原文案保留，可手工编辑。` : '已保存服务器状态。审核与生成均不会发送。', !!failed);
  }
  async function mutate(current, action) {
    if (current.retry || current.conflict && action !== 'reload') { notify('请先核对本次提交或读取服务器版本，输入已保留。', true); return; }
    if (action === 'save') {
      const result = await write(current, '/api/interactions/intents/' + current.item.id, { version: current.item.version, content: $('interaction-content').value }, 'PUT');
      if (result) await refreshAfter(current, result);
      return;
    }
    const items = selection(current); if (!items.length) return;
    if (action === 'generate' && current.dirty && !await uiConfirm({ title: '重新生成草稿', message: '有未保存的手工编辑。确认生成成功后用 AI 文案替换？失败时保留本地编辑。', okText: '确认重新生成' })) return;
    if (['approve', 'reject'].includes(action) && current.dirty) { notify('请先保存手工修改，再按最新版本审核。', true); return; }
    if (['approve', 'reject'].includes(action) && !await uiConfirm({ title: action === 'approve' ? '审核草稿' : '驳回草稿', message: `对 ${items.length} 条明确版本的草稿执行人工审核。本操作不会发送。`, okText: '确认审核' })) return;
    if (current.stale) return;
    const result = await write(current, '/api/interactions/' + (action === 'generate' ? 'generate' : 'review'), action === 'generate' ? { items, instructions: '' } : { items, decision: action === 'approve' ? 'approved' : 'rejected', note: '' });
    if (result) await refreshAfter(current, result);
  }
  async function executionAction(current, name) {
    if (current.kind !== 'editor') return;
    if (current.dirty || current.conflict || current.retry) {
      notify('请先保存文案或核对服务器状态；发送操作不会使用未保存修改。', true); return;
    }
    const id = current.item.id, base = '/api/interactions/intents/' + id;
    const fresh = await api(base + '/qualification');
    if (current.stale) return;
    if (fresh.version !== current.item.version) {
      current.conflict = true; notify('服务器版本已变化，请刷新并重新审核。', true); return;
    }
    current.item = fresh; renderEditor();
    let path, body;
    if (name === 'qualification') {
      notify((fresh.reasons || []).map(reasonText).join('；') || '本地提交条件满足。入队后自动检查网页登录账号、目标与操作权限；无需人工填写网页验证记录。');
      return;
    } else if (name === 'release') {
      if (!fresh.eligible || fresh.review !== 'approved') { notify('当前资格或审核不满足，请重新核对。', true); return; }
      if (!await uiConfirm({ title: '执行单条互动', message: `账号 #${fresh.source.sender.id} 将通过浏览器执行草稿 #${id}（版本 ${fresh.version}）。请确认该账号与目标已获授权；首次私信仅限获得用户授权或符合联系资格的收件人。入队后自动检查网页，符合条件可能立即发送；结果不明时不会重发。内容：${fresh.content}`, okText: '授权本条入队执行' })) return;
      path = base + '/release'; body = { version: fresh.version, authorized_target: true };
    } else {
      if (fresh.task_status !== 'uncertain') return;
      const choice = await uiSelect({ title: '人工核对平台结果', hint: '请在平台检查账号、目标及实际内容；取消只终止任务，不表示未发送，不会重试。', options: [{value: 'canceled', label: '取消后续执行，保留未知回执'}, {value: 'done', label: '已确认对应回复/消息写入'}], value: 'canceled' });
      if (!choice) return;
      const note = await uiPrompt({title: '核对说明', hint: '记录平台实际结果和核对依据', multiline: true, value: ''});
      if (!note?.trim()) return;
      let platformId = '';
      if (choice === 'done') {
        platformId = await uiPrompt({ title: '平台回复或消息 ID', hint: '填写已核对的新回复/消息 ID，不能填写目标评论 ID 或会话 ID。', value: '' });
        if (!platformId?.trim()) return;
      }
      path = base + '/reconcile'; body = { version: fresh.version, outcome: choice, note: note.trim(), platform_object_id: platformId.trim() };
    }
    if (current.stale) return;
    const result = await write(current, path, body);
    if (result) {
      await refreshAfter(current, result);
      notify(name === 'release' ? '已单条入队；点击读取服务器版本查看执行结果。请勿另建重复任务。' : '已记录人工核对；没有重新发送。');
    }
  }
  async function batchReleasePreview(current) {
    if (current.retry || current.conflict) { notify('请先核对上次提交结果或刷新批次。', true); return; }
    const batch = await api('/api/interactions/batches/' + current.batch.id);
    if (current.stale) return;
    const items = batch.items.filter(i => i.review === 'approved' && i.editable);
    state = { kind: 'release-preview', platform: current.platform, batch, items, busy: current.busy };
    open(`确认提交 · 批次 #${batch.id}`);
    $('interaction-body').innerHTML = `<p class="hint">${esc(PF_NAME[batch.platform] || batch.platform)} · 发送账号 #${batch.account_id} · ${label(batch.operation)}<br>已审核待提交 ${items.length} 条 · 当前可入队 ${items.filter(i => i.eligible).length} 条。账号权限、准确目标及网页入口将在执行时自动复查。已提交或有执行记录的任务不再释放。</p>
      ${items.map(i => `<article class="collection-comment"><b>草稿 #${i.id} · 版本 ${i.version} · ${i.eligible ? '可入队' : '受限'}</b><p class="mut">作品 ${esc(i.source.comment_ref.work_id)} · 目标评论 ${esc(i.source.comment_ref.comment_id)}<br>收件人 UID ${esc(i.source.author_user_ref.uid || '未提供')} · sec_uid ${esc(i.source.author_user_ref.sec_uid || '未提供')} · ${esc(i.source.nickname || '匿名（昵称仅供展示）')}</p><p class="wc-text">${esc(i.content)}</p><p class="mut">${esc((i.reasons || []).map(reasonText).join('；'))}</p></article>`).join('') || '<p class="mut">没有待提交的已审核草稿。</p>'}`;
    $('interaction-actions').innerHTML = button('关闭', 'close') + button('返回批次', 'batch') +
      button('确认提交已审核批次', 'confirm-batch-release', `data-disabled="${!items.some(i => i.eligible)}"`);
  }
  async function releaseBatch(current) {
    if (current.kind !== 'release-preview' || current.retry || current.conflict) return;
    const eligible = current.items.filter(i => i.eligible);
    if (!eligible.length) return;
    if (!await uiConfirm({ title: '确认授权批次执行', message: `批次 #${current.batch.id} · 账号 #${current.batch.account_id} · 提交已预览的 ${current.items.length} 条，当前可入队 ${eligible.length} 条。请核对预览中的目标和文案，确认发送账号已授权；私信收件人须已授权或符合联系资格。原队列会按风控间隔执行，网页拒绝或不能准确定位时停止该条；结果未知不重发。`, okText: '确认目标并提交' })) return;
    if (current.stale) return;
    const result = await write(current, '/api/interactions/batches/' + current.batch.id + '/release', {
      items: current.items.map(i => ({ id: i.id, version: i.version })), authorized_target: true,
    });
    if (result) { await loadBatch(current.batch.id); releaseSummary(result); }
  }
  function releaseSummary(result) {
    const errors = (result.items || []).filter(i => !i.released).map(i => {
      const value = i.error?.reasons || [i.error];
      return `草稿 #${i.id}：${value.map(reasonText).join('；')}`;
    });
    notify(`本次提交：${result.released} 条已入队，${result.blocked} 条未释放。刷新批次查看最新执行状态。${errors.join('；')}`, !!errors.length);
  }
  async function action(name) {
    if (name === 'close') return close();
    await run(async current => {
      if (name === 'release-batch') return batchReleasePreview(current);
      if (name === 'confirm-batch-release') return releaseBatch(current);
      if (['qualification', 'release', 'resolve'].includes(name)) return executionAction(current, name);
      if (name === 'create') return create(current);
      if (['save', 'generate', 'approve', 'reject'].includes(name)) return mutate(current, name);
      if (name === 'reconcile' && current.retry) {
        const { path, body, method } = current.retry;
        const result = await write(current, path, body, method);
        if (result) {
          await refreshAfter(current, result);
          if (/\/batches\/\d+\/release$/.test(path)) releaseSummary(result);
        }
        return;
      }
      if (name === 'reload') {
        if (current.kind === 'editor') {
          if (!await discard('重新读取将用服务器内容替换本地编辑。是否确认？')) return;
          current.retry = null; current.conflict = false;
          const item = await api('/api/interactions/intents/' + current.item.id);
          current.item = item; current.buffer = item.content; current.dirty = false; renderEditor();
        } else if (['batch', 'release-preview'].includes(current.kind)) await loadBatch(current.batch.id);
        else if (current.kind === 'list') await loadBatches(current);
        else notify('创建结果待确认，请使用“核对本次提交”重取同一批次。');
        return;
      }
      if (name === 'batch') { if (await discard()) await loadBatch(current.batchId || current.batch.id); return; }
      if (name === 'list') {
        state = { kind: 'list', platform: current.platform, offset: 0, busy: true };
        await loadBatches(state); return;
      }
      current.offset = Math.max(0, current.offset + (name === 'next' ? 20 : -20)); await loadBatches(current);
    });
  }
  document.addEventListener('click', e => {
    const control = e.target.closest('#interaction-modal button'); if (!control || control.disabled) return;
    if (control.dataset.interactionAction) action(control.dataset.interactionAction);
    else if (control.dataset.batchId) run(() => loadBatch(Number(control.dataset.batchId)));
    else if (control.dataset.intentId) run(() => editor(Number(control.dataset.intentId)));
  });
  document.addEventListener('change', e => {
    if (!e.target.dataset.intentSelect || state?.kind !== 'batch') return;
    const id = Number(e.target.dataset.intentSelect);
    if (state.busy || state.stale || state.retry || state.conflict || !selectableBatchItems().some(i => i.id === id)) { syncBatch(); return; }
    e.target.checked ? state.selected.add(id) : state.selected.delete(id); syncBatch();
  });
  // Independent workspace entries reuse the same editor, guards and write handlers.
  async function openWorkspaceItem(id, batchId, platform, intent = false) {
    if (state?.busy || platform !== PLATFORM) return;
    remember();
    state = { kind: 'list', platform, accountId: null, offset: 0 };
    open(intent ? '互动草稿详情' : '互动批次详情');
    $('interaction-body').textContent = '正在读取互动详情…';
    $('interaction-actions').innerHTML = button('关闭', 'close');
    await run(() => intent ? editor(id, batchId) : loadBatch(id, platform));
  }
  window.CreatorHubInteractions = { startSelection, batches, close,
    openBatch: (id, platform = PLATFORM) => openWorkspaceItem(id, null, platform),
    openIntent: (id, batchId, platform = PLATFORM) => openWorkspaceItem(id, batchId, platform, true),
    contextChanged,
    // Read-only presentation helpers also exercised by the offline Node suite.
    reasonText, status };
})();
