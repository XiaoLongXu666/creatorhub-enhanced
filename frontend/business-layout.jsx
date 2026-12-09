import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { InteractionCommentPicker } from './interaction-comment-picker';

// Navigation and read-only projections. Existing controls own every mutation.
const bridge = window.CreatorHubBridge;
const groups = [
  ['operations', '运营总览', 'overview', ['overview']],
  ['identity', '账号管理', 'card', ['accounts']],
  ['collection', '采集与监控', 'target', ['collections', 'monitors', 'comments', 'danmaku']],
  ['content', '内容与互动', 'library', ['hub', 'publish', 'share-download', 'interaction-replies', 'interaction-messages', 'interaction-drafts', 'interaction-records', 'autocomment']],
  ['tasks', '任务中心', 'list', ['queue']],
  ['system', '系统管理', 'settings', ['notifications', 'risk-control', 'settings']],
];
const interactionNames = { 'interaction-replies': '评论回复', 'interaction-messages': '私信', 'interaction-drafts': '互动草稿', 'interaction-records': '互动记录' };
const operationName = op => op === 'dm.send_first' ? '首次私信' : '精准公开回复';
const panels = new Map();
let installed = false;
let refreshCurrentInteraction = null;
export async function refreshInteractionWorkspace() { await refreshCurrentInteraction?.(); }
const lastRoutes = new Map();
export function installBusinessLayout() {
  const sidebar = document.getElementById('main-sidebar');
  const secondary = sidebar.querySelector('nav');
  secondary.setAttribute('aria-label', '二级业务菜单');
  secondary.querySelectorAll('.nav-sep').forEach(node => node.remove());
  for (const [route, name] of Object.entries(interactionNames)) {
    const button = document.createElement('button');
    button.className = 'navitem'; button.dataset.tab = route; button.type = 'button';
    button.innerHTML = `<svg aria-hidden="true"><use href="#i-msg"/></svg><span class="nav-label">${name}</span>`;
    button.onclick = () => bridge.navigate(route, true); secondary.append(button);
    const panel = document.createElement('section'); panel.dataset.panel = route;
    panel.style.display = bridge.getContext().tab === route ? '' : 'none';
    document.getElementById('main-content').append(panel); panels.set(route, panel);
  }
  const primary = document.createElement('nav'); primary.className = 'cs-primary'; primary.setAttribute('aria-label', '一级功能导航');
  secondary.before(primary);
  for (const [id, label, icon, routes] of groups) {
    const section = document.createElement('div'); section.className = 'cs-secondary-group'; section.dataset.businessGroup = id;
    const title = document.createElement('h2'); title.className = 'cs-menu-title'; title.textContent = label; section.append(title);
    for (const route of routes) {
      const node = secondary.querySelector(`[data-tab="${route}"]`);
      if (route === 'interaction-replies' || route === 'autocomment') {
        const caption = document.createElement('p'); caption.className = 'cs-menu-caption'; caption.textContent = route === 'autocomment' ? '原有规则自动化' : '评论互动'; section.append(caption);
      }
      section.append(node);
    }
    const empty = document.createElement('p'); empty.className = 'cs-menu-empty'; empty.textContent = '当前平台没有此类功能，请切换平台。'; section.append(empty);
    secondary.append(section);
    const button = document.createElement('button'); button.type = 'button'; button.dataset.businessModule = id;
    button.innerHTML = `<svg aria-hidden="true"><use href="#i-${icon}"/></svg><span>${label}</span>`;
    button.onclick = () => {
      showGroup(id);
      const eligible = [...section.querySelectorAll('.navitem')].filter(node => !node.classList.contains('hidden') && getComputedStyle(node).display !== 'none');
      const target = eligible.find(node => node.dataset.tab === lastRoutes.get(id)) || eligible[0];
      if (target && !routes.includes(bridge.getContext().tab)) bridge.navigate(target.dataset.tab, true);
    }; primary.append(button);
  }
  const footer = sidebar.querySelector('.cs-sidebar-footer');
  const source = document.createElement('a'); source.href = 'https://github.com/3441293738/creatorhub'; source.target = '_blank'; source.rel = 'noopener'; source.textContent = 'CreatorHub 原项目'; footer.append(source);
  const license = document.createElement('a'); license.href = 'https://github.com/3441293738/creatorhub/blob/main/LICENSE'; license.target = '_blank'; license.rel = 'noopener'; license.textContent = '原项目授权说明'; footer.append(license);
  const switcher = document.querySelector('.pswitch');
  const label = document.createElement('label'); label.className = 'cs-platform-picker'; label.htmlFor = 'cs-platform'; label.append('当前平台');
  const select = document.createElement('select'); select.id = 'cs-platform'; select.dataset.cs = 'native'; select.setAttribute('aria-label', '统一平台选择器');
  switcher.querySelectorAll('button[data-pf]').forEach(button => select.add(new Option(button.textContent, button.dataset.pf)));
  select.onchange = () => bridge.selectPlatform(select.value); label.append(select); switcher.before(label); switcher.hidden = true;
  // Retain old nodes/IDs for capability switches and old callers, not a second UI.
  switcher.setAttribute('aria-hidden', 'true');
  document.body.classList.add('cs-business-layout'); installed = true;
  syncBusinessNavigation(bridge.getContext());
}
function showGroup(id) {
  document.querySelectorAll('[data-business-group]').forEach(el => { el.hidden = el.dataset.businessGroup !== id; });
  document.querySelectorAll('[data-business-module]').forEach(el => { el.setAttribute('aria-pressed', String(el.dataset.businessModule === id)); });
}
export function syncBusinessNavigation(ctx) {
  if (!installed) return;
  document.getElementById('cs-platform').value = ctx.platform;
  const group = groups.find(g => g[3].includes(ctx.tab));
  if (group) { lastRoutes.set(group[0], ctx.tab); showGroup(group[0]); }
  document.querySelectorAll('[data-business-group]').forEach(el => {
    const empty = ![...el.querySelectorAll('.navitem')].some(n => !n.classList.contains('hidden') && getComputedStyle(n).display !== 'none');
    el.querySelector('.cs-menu-empty').hidden = !empty;
  });
  document.querySelectorAll('.cs-primary button').forEach(el => {
    if (el.dataset.businessModule === group?.[0]) el.setAttribute('aria-current', 'true'); else el.removeAttribute('aria-current');
  });
  // Route titles remain the original authoritative page context.
  document.querySelectorAll('.navitem').forEach(el => {
    const active = el.dataset.tab === ctx.tab; el.classList.toggle('active', active);
    if (active) el.setAttribute('aria-current', 'page'); else el.removeAttribute('aria-current');
  });
}
function sourcePage(route, section) {
  bridge.navigate(route, true);
  if (section) window.CreatorHubWorkbench.showSection(route, section);
}
export function InteractionWorkspace({ context }) {
  if (!panels.has(context.tab)) return null;
  return createPortal(<InteractionPage key={`${context.platform}/${context.tab}`} context={context} />, panels.get(context.tab));
}
function InteractionPage({ context }) {
  const { platform, tab } = context;
  const [rows, setRows] = useState([]), [detail, setDetail] = useState(null);
  const [query, setQuery] = useState(''), [account, setAccount] = useState(''), [filter, setFilter] = useState('');
  const [loading, setLoading] = useState(false), [error, setError] = useState(''), [more, setMore] = useState(false);
  const [detailError, setDetailError] = useState(''), [detailLoading, setDetailLoading] = useState(false);
  const serial = useRef(0), detailSerial = useRef(0), offset = useRef(0), selectedId = useRef(null);
  const operation = tab === 'interaction-replies' ? 'comments.reply_exact' : tab === 'interaction-messages' ? 'dm.send_first' : '';
  const records = tab === 'interaction-records';
  async function load(append = false) {
    const request = ++serial.current; setLoading(true); setError('');
    try {
      const result = await api(`/api/interactions/batches?${new URLSearchParams({ platform, limit: 50, offset: append ? offset.current : 0 })}`);
      if (request !== serial.current) return;
      if (!Array.isArray(result.items)) throw new Error('互动批次接口返回异常，请刷新重试。');
      offset.current = (append ? offset.current : 0) + result.items.length;
      setRows(old => append ? [...old, ...result.items] : result.items); setMore(!!result.has_more);
    } catch (e) { if (request === serial.current) setError(e.message); }
    finally { if (request === serial.current) setLoading(false); }
  }
  async function inspect(id) {
    selectedId.current = id;
    const request = ++detailSerial.current; setDetail(null); setDetailError(''); setDetailLoading(true);
    try {
      const result = await api(`/api/interactions/batches/${id}`);
      if (request === detailSerial.current && result.platform === platform) setDetail(result);
    } catch (e) { if (request === detailSerial.current) setDetailError(e.message); }
    finally { if (request === detailSerial.current) setDetailLoading(false); }
  }
  useEffect(() => {
    load();
    const changed = () => Promise.all([load(), selectedId.current ? inspect(selectedId.current) : Promise.resolve()]);
    refreshCurrentInteraction = changed;
    // Existing editor closes after local edits/reviews; update this read-only view.
    window.addEventListener('creatorhub:interaction-closed', changed);

    return () => { ++serial.current; ++detailSerial.current; window.removeEventListener('creatorhub:interaction-closed', changed); if (refreshCurrentInteraction === changed) refreshCurrentInteraction = null; };
  }, []);
  const available = rows.filter(r => !operation || r.operation === operation);
  const visible = available.filter(r => (!account || String(r.account_id) === account) && `${r.id} ${r.account_id} ${operationName(r.operation)} ${r.created_at}`.toLowerCase().includes(query.toLowerCase()));
  const items = (detail?.items || []).filter(item => !filter || item.task_status === filter || item.review === filter);
  const openBatch = id => window.CreatorHubInteractions.openBatch(id, platform);
  return <div className="cs-interaction-workspace">
    <div className="cs-interaction-tabs" aria-label="评论互动功能">
      {Object.entries(interactionNames).map(([route, name]) => <button key={route} className="ghost" aria-current={tab === route ? 'page' : undefined} onClick={() => bridge.navigate(route, true)}>{name}</button>)}
    </div>
    <section className="card cs-interaction-guide">
      <div><h3>{records ? '核对每一次互动的结果' : operation === 'dm.send_first' ? '联系获准联系的评论作者' : operation ? '回复到准确的那条评论' : '草稿、审核与批次集中处理'}</h3>
        <p className="mut">{records ? '已确认、失败与结果未知分别处理。打开原有详情查看平台回执与人工核对入口；不要用再次发送验证结果。' : '选择来源评论 → 固定发送账号与目标 → 编辑或 AI 生成 → 人工审核 → 明确提交 → 核对回执。保存和审核不会发送。'}</p>
        {!['douyin', 'xhs'].includes(platform) && <p className="hint">当前平台的严格回复与首次私信尚未开放；此处仅查看已有记录，不新增发送能力。</p>}
        {tab === 'interaction-messages' && <p className="hint">首次联系需要联系授权及平台资格检查。已有私信会话请进入「我的内容 → 私信」，两者不是同一个流程。</p>}
      </div>
      <div className="cs-source-actions">
        {!operation && <><button className="ghost" onClick={() => sourcePage('interaction-replies')}>选择评论创建回复草稿</button><button className="ghost" onClick={() => sourcePage('interaction-messages')}>选择获准联系用户</button></>}
        <button className="ghost" onClick={() => sourcePage('hub')}>我的内容与会话</button>
        <button className="ghost" onClick={() => sourcePage('queue')}>查看执行任务</button>
      </div>
    </section>
    {operation && <InteractionCommentPicker platform={platform} operation={operation} />}
    <div className="cs-interaction-columns">
      <section className="card cs-batch-list" aria-label="互动批次列表">
        <div className="cs-list-heading"><h3>{records ? '互动批次与记录' : '互动草稿批次'}</h3><button className="ghost sm" disabled={loading} onClick={() => { load(); if (detail) inspect(detail.id); }}>刷新列表</button></div>
        <div className="cs-interaction-filters">
          <label>搜索已加载批次<input type="search" aria-label="搜索互动批次" value={query} onChange={e => setQuery(e.target.value)} placeholder="批次、账号、类型或日期" /></label>
          <label>发送账号<select data-cs="native" aria-label="筛选互动发送账号" value={account} onChange={e => setAccount(e.target.value)}><option value="">所有已加载账号</option>{[...new Set(available.map(r => r.account_id))].map(id => <option key={id} value={id}>账号 #{id}</option>)}</select></label>
        </div>
        <p className="mut" role="status">已加载 {rows.length} 个批次 · 匹配 {visible.length} 个{more ? ' · 还有历史批次可加载' : ''}</p>
        {error && <p role="alert">加载失败：{error}<button className="ghost sm" onClick={() => load()}>重试</button></p>}
        {!loading && !error && !visible.length && <div className="empty"><b>当前范围没有匹配批次</b><span>可调整筛选，或从已采集评论创建草稿。{more && '类型筛选仅覆盖已加载记录，请继续加载历史批次。'}</span></div>}
        <div className="cs-batch-scroll" aria-busy={loading}>
          {visible.map(batch => <button key={batch.id} className="cs-batch-row ghost" aria-pressed={detail?.id === batch.id} onClick={() => inspect(batch.id)}><span><b>批次 #{batch.id}</b><small>{operationName(batch.operation)} · 账号 #{batch.account_id}</small></span><time title={batch.created_at}>{String(batch.created_at || '').replace('T', ' ').slice(0,16)}</time></button>)}
        </div>
        {loading && <p role="status">正在读取批次…</p>}
        {more && <button className="ghost" disabled={loading} onClick={() => load(true)}>加载更多批次</button>}
      </section>
      <section className="card cs-batch-detail" aria-label="互动批次详情">
        {detailLoading ? <p role="status">正在读取详情…</p> : detailError ? <p role="alert">{detailError}</p> : !detail ? <div className="empty"><h3>选择一个批次</h3><p>在左侧查看来源、审核与执行状态。详情沿用现有草稿及结果核对组件。</p></div> : <>
          <div className="cs-list-heading"><h3>批次 #{detail.id}</h3><button className="ghost" onClick={() => openBatch(detail.id)}>{records ? '打开详情与结果核对' : '编辑、AI 生成与审核'}</button></div>
          <p className="mut">{operationName(detail.operation)} · 发送账号 #{detail.account_id} · 去重复用 {detail.counts?.deduplicated || 0}</p>
          <label className="cs-state-filter">筛选本批次状态<select data-cs="native" aria-label="筛选互动状态" value={filter} onChange={e => setFilter(e.target.value)}><option value="">全部状态</option>{[['draft','待审核'],['approved','审核通过'],['rejected','已驳回'],['pending','已入队'],['doing','执行中'],['done','已确认'],['failed','失败'],['uncertain','结果未知'],['canceled','已取消']].map(([value,name]) => <option key={value} value={value}>{name}</option>)}</select></label>
          <div className="cs-intent-list">{items.map(item => <article key={item.id} className="collection-comment"><b>草稿 #{item.id} · 版本 {item.version}</b><p className="mut">{({draft:'待审核',approved:'审核通过',rejected:'已驳回'})[item.review] || item.review} · {({draft:'未提交',pending:'已入队',doing:'执行中',done:'写入已确认',failed:'执行失败',uncertain:'结果未知',canceled:'已取消（不代表未发送）'})[item.task_status] || item.task_status || '未提交'}</p><p className="cs-intent-copy">{item.content || '（空草稿）'}</p>{item.task_status === 'uncertain' && <p className="hint">结果未知：先核对平台回执，不重复发送。</p>}<button className="ghost sm" disabled={!!item.error} onClick={() => window.CreatorHubInteractions.openIntent(item.id, detail.id, platform)}>查看草稿与回执</button></article>)}</div>
          {!items.length && <p className="mut">本批次没有匹配状态的草稿。</p>}
        </>}
      </section>
    </div>
  </div>;
}
