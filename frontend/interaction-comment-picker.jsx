import React, { useEffect, useRef, useState } from 'react';

// Reads only stored comments. Draft creation/review stays in interactions.js.
const kinds = { watch: '评论监控记录', own: '本人作品评论', keyword: '关键词采集评论' };
const optionLabel = row => row.nickname || row.alias || row.name || row.desc || row.title || (row.keywords || []).join?.('、') || `#${row.id}`;
export function InteractionCommentPicker({ platform, operation }) {
  const [kind, setKind] = useState('watch');
  return <section className="card cs-comment-picker" aria-label="选择已采集评论">
    <div className="cs-list-heading"><h3>选择已采集评论</h3><span className="mut">只读取本地记录，不启动采集</span></div>
    <label>评论来源<select data-cs="native" aria-label="互动评论来源" value={kind} onChange={e => setKind(e.target.value)}>
      {Object.entries(kinds).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
    </select></label>
    <SourcePicker key={`${platform}/${kind}`} {...{platform, operation, kind}} />
  </section>;
}
function SourcePicker({ platform, operation, kind }) {
  const [options, setOptions] = useState([]), [parent, setParent] = useState('');
  const [works, setWorks] = useState([]), [work, setWork] = useState(''), [workPage, setWorkPage] = useState(1), [pages, setPages] = useState(1);
  const [busy, setBusy] = useState(true), [error, setError] = useState(''), [reload, setReload] = useState(0);
  const [workBusy, setWorkBusy] = useState(false), [workError, setWorkError] = useState('');
  useEffect(() => {
    let active = true;
    setBusy(true); setError('');
    const path = kind === 'watch' ? '/api/comment-watches' : kind === 'own' ? '/api/accounts' : '/api/collections';
    api(`${path}?${new URLSearchParams({platform})}`).then(data => {
      if (!active) return;
      if (!Array.isArray(data)) throw new Error('来源列表返回格式异常');
      setOptions(data.filter(row => row.platform === platform));
    }).catch(e => { if (active) setError(e.message); }).finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [platform, kind, reload]);
  useEffect(() => {
    if (kind === 'watch' || !parent) return;
    let active = true;
    setWorkBusy(true); setWorkError(''); setWorks([]);
    const path = kind === 'own' ? `/api/account-works?account_id=${encodeURIComponent(parent)}&limit=200` : `/api/collections/${Number(parent)}/contents?page=${workPage}&page_size=20`;
    api(path).then(data => {
      if (!active) return;
      const items = kind === 'own' ? data : data.items;
      if (!Array.isArray(items)) throw new Error('作品列表返回格式异常');
      setWorks(items); setPages(kind === 'own' ? 1 : Math.max(1, Number(data.pages || 1)));
    }).catch(e => { if (active) setWorkError(e.message); }).finally(() => { if (active) setWorkBusy(false); });
    return () => { active = false; };
  }, [kind, parent, workPage, reload]);
  const changeParent = value => { setParent(value); setWork(''); setWorks([]); setWorkPage(1); setPages(1); };
  const changePage = value => { setWork(''); setWorkPage(value); };
  return <>
    <div className="cs-interaction-filters">
      <label>{kind === 'own' ? '采集账号' : kind === 'keyword' ? '采集任务' : '评论监控来源'}
        <select data-cs="native" aria-label="互动来源范围" value={parent} disabled={busy} onChange={e => changeParent(e.target.value)}>
          <option value="">{kind === 'watch' ? '全部监控来源' : '请选择'}</option>
          {options.map(row => <option key={row.id} value={row.id}>#{row.id} · {String(optionLabel(row)).slice(0,90)}</option>)}
        </select>
      </label>
      {kind !== 'watch' && parent && <label>已采集作品<select data-cs="native" aria-label="互动来源作品" disabled={workBusy} value={work} onChange={e => setWork(e.target.value)}>
        <option value="">请选择作品</option>{works.map(row => <option key={row.id} value={row.id}>#{row.id} · {String(optionLabel(row)).slice(0,90)}</option>)}
      </select></label>}
    </div>
    {(error || workError) && <p role="alert">读取失败：{error || workError} <button className="ghost sm" onClick={() => setReload(n => n+1)}>重试读取来源</button></p>}
    {workBusy && <p role="status">正在读取已采集作品…</p>}
    {kind === 'keyword' && parent && pages > 1 && <div className="row"><button className="ghost sm" disabled={workBusy || workPage<=1} onClick={() => changePage(workPage-1)}>上一页作品</button><span>{workPage} / {pages}</span><button className="ghost sm" disabled={workBusy || workPage>=pages} onClick={() => changePage(workPage+1)}>下一页作品</button></div>}
    {kind === 'own' && parent && <p className="mut">列出该账号最近 200 条已保存作品；不自动同步。</p>}
    {kind !== 'watch' && parent && !workBusy && !workError && !works.length && <p className="mut">当前范围没有已采集作品。</p>}
    {(kind === 'watch' || work) && <CommentRows key={`${kind}/${parent}/${work}`} {...{platform,operation,kind,parent,work}} />}
    {kind !== 'watch' && !work && <p className="mut">选择来源和作品后读取评论。</p>}
  </>;
}
function CommentRows({ platform, operation, kind, parent, work }) {
  const [q, setQuery] = useState(''), [reply, setReply] = useState(''), [page, setPage] = useState(1), [reload, setReload] = useState(0);
  const [rows, setRows] = useState([]), [total, setTotal] = useState(0), [pages, setPages] = useState(1), [selected, setSelected] = useState(new Map());
  const [busy, setBusy] = useState(true), [error, setError] = useState('');
  const serial = useRef(0);
  useEffect(() => {
    const request = ++serial.current;
    setBusy(true); setRows([]); setError('');
    const params = new URLSearchParams({platform, paginate:'true', page, page_size:20, q, reply_type:reply, sort:'captured_desc'});
    if (parent) params.set('watch_id', parent);
    const path = kind === 'watch' ? `/api/comments?${params}` : kind === 'own' ? `/api/account-works/${Number(work)}/comments?limit=500` : `/api/collections/${Number(parent)}/comments?content_id=${Number(work)}&limit=500`;
    api(path).then(data => {
      if (request !== serial.current) return;
      const list = Array.isArray(data) ? data : data.items;
      if (!Array.isArray(list)) throw new Error('评论返回格式异常');
      setRows(list); setTotal(kind === 'watch' ? Number(data.total ?? list.length) : list.length); setPages(kind === 'watch' ? Math.max(1,Number(data.pages || 1)) : 1);
    }).catch(e => { if (request === serial.current) { setError(e.message); setSelected(new Map()); } })
      .finally(() => { if (request === serial.current) setBusy(false); });
    return () => { ++serial.current; };
  }, [platform,kind,parent,work,page,kind === 'watch' ? q : '',kind === 'watch' ? reply : '',reload]);
  const changeFilter = (setter, value) => { if (kind === 'watch') ++serial.current; setter(value); setSelected(new Map()); setPage(1); if (kind === 'watch') { setRows([]); setBusy(true); } };
  const visible = kind === 'watch' ? rows : rows.filter(row => `${row.text || ''} ${row.user_nickname || ''} ${row.comment_id || ''}`.toLowerCase().includes(q.toLowerCase()) && (!reply || (reply === 'reply') === !!(row.reply_to || row.parent_comment_id)));
  const target = row => ({source_type: kind === 'own' ? 'own_work' : kind, source_record_id: Number(kind === 'watch' ? row.watch_id : work), record_id:Number(row.id)});
  const selectable = visible.filter(row => target(row).source_record_id > 0);
  const toggle = (row, checked) => setSelected(old => { const next = new Map(old); if (checked) next.set(Number(row.id),target(row)); else next.delete(Number(row.id)); return next; });
  const enabled = ['douyin','xhs'].includes(platform);
  return <>
    <div className="cs-interaction-filters">
      <label>搜索评论<input type="search" aria-label="搜索待互动评论" value={q} placeholder="评论内容、用户或作品 ID" onChange={e => changeFilter(setQuery,e.target.value)} /></label>
      <label>评论类型<select data-cs="native" aria-label="筛选待互动评论类型" value={reply} onChange={e => changeFilter(setReply,e.target.value)}><option value="">全部评论</option><option value="top">仅主评论</option><option value="reply">仅回复</option></select></label>
    </div>
    <div className="cs-list-heading">
      <label><input type="checkbox" aria-label="选择本页可互动评论" disabled={busy || !selectable.length} checked={!!selectable.length && selectable.every(row => selected.has(Number(row.id)))} onChange={e => { const checked = e.target.checked; setSelected(old => { const next = new Map(old); selectable.forEach(row => checked ? next.set(Number(row.id),target(row)) : next.delete(Number(row.id))); return next; }); }} />选择本页</label>
      <span role="status">已选 {selected.size} 条{kind === 'watch' ? '（含其他页）' : ''}</span>
      <button className="ghost sm" disabled={!selected.size} onClick={() => setSelected(new Map())}>清除选择</button>
      <button className="ghost" disabled={!enabled || busy || !!error || !selected.size} onClick={() => window.CreatorHubInteractions.startSelection(platform,operation,[...selected.values()])}>{operation === 'dm.send_first' ? '创建首次私信草稿' : '创建公开回复草稿'}</button>
    </div>
    {operation === 'dm.send_first' && <p className="hint">仅选择获准联系的用户。发送账号、作者身份与联系资格仍由原有流程核对。</p>}
    {!enabled && <p className="hint">当前平台仅可查看评论，严格回复与首次私信未开放。</p>}
    {error && <p role="alert">评论读取失败：{error} <button className="ghost sm" onClick={() => setReload(n=>n+1)}>重试读取评论</button></p>}
    {busy ? <p role="status">正在读取已采集评论…</p> : <>
      <p className="mut">显示 {visible.length} / {total} 条{kind !== 'watch' && ' · 本次最多读取 500 条，搜索和类型筛选仅作用于已加载记录'}</p>
      <div className="cs-picker-comments">{visible.map(row => <article key={row.id} className="collection-comment">
        <label><input type="checkbox" aria-label={`选择评论 ${row.id}`} disabled={!target(row).source_record_id} checked={selected.has(Number(row.id))} onChange={e=>toggle(row,e.target.checked)} /> <b>{row.user_nickname || '匿名用户'}</b></label>
        <p className="cs-intent-copy">{row.text || '（空评论）'}</p>
        <small className="mut">评论 {row.comment_id || '未记录'} · 作品 {row.aweme_id || row.item_id || '未记录'}{row.reply_to || row.parent_comment_id ? ` · 回复 ${row.reply_to || row.parent_comment_id}` : ''}{!target(row).source_record_id && ' · 来源缺失，不能创建草稿'}</small>
      </article>)}</div>
      {!visible.length && !error && <p className="mut">当前条件没有已采集评论。</p>}
    </>}
    {kind === 'watch' && <div className="row"><button className="ghost sm" disabled={busy || page<=1} onClick={()=>setPage(page-1)}>上一页评论</button><span>{page} / {pages}</span><button className="ghost sm" disabled={busy || page>=pages} onClick={()=>setPage(page+1)}>下一页评论</button></div>}
  </>;
}
