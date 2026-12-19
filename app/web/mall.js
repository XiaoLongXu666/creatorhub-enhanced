(() => {
  const button = document.createElement('button');
  button.textContent = '商城账号';
  button.className = 'ghost';
  button.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:900';
  const dialog = document.createElement('dialog');
  dialog.setAttribute('aria-labelledby', 'mall-title');
  dialog.style.cssText = 'max-width:620px;width:calc(100% - 48px);max-height:85vh;overflow:auto;border:1px solid var(--line);border-radius:14px;background:var(--surface,#fff);color:var(--fg,#173c47);padding:24px';
  dialog.innerHTML = `
    <h2 id="mall-title">商城账号与套餐</h2>
    <p data-account></p><p data-status role="status"></p><p data-expiry></p>
    <p data-platforms></p><p data-features></p><p data-limits></p><p data-activation-note></p>
    <p>第三方平台账号仍在“账号管理”中维护。购买时请使用与软件相同的商城账号。</p>
    <p>还没有商城账号？<a href="https://mall.chaoshuzhineng.cn/login" target="_blank" rel="noopener noreferrer">前往商城注册</a>，在登录页切换“注册”，完成后回到这里登录。</p>
    <div style="display:flex;flex-wrap:wrap;gap:8px">
      <button data-action="login">商城账号登录</button>
      <button data-action="cancel-login" class="ghost">取消登录</button>
      <button data-action="activate" class="ghost">激活本机</button>
      <button data-action="sync">我已购买，重新同步权益</button>
      <button data-action="logout" class="ghost">退出商城账号</button>
    </div>
    <p><a data-login target="_blank" rel="noopener noreferrer" hidden>打开商城登录页</a></p>
    <p><a data-purchase target="_blank" rel="noopener noreferrer">购买／续费／升级</a> ·
      <a href="https://mall.chaoshuzhineng.cn/devices" target="_blank" rel="noopener noreferrer">管理设备／解绑</a> ·
      <a href="https://mall.chaoshuzhineng.cn/orders" target="_blank" rel="noopener noreferrer">订单</a></p>
    <button data-close class="ghost">关闭</button>`;
  document.body.append(button, dialog);
  let token = '', busy = false, refreshing = false, lastSync = 0, state = null;
  const notice = dialog.querySelector('[data-status]');
  const loginLink = dialog.querySelector('[data-login]');
  const labels = {collection:'关键词采集', monitoring:'监控', interactions:'评论回复／私信',
    ai_copy:'AI 文案', publishing:'发布', downloads:'下载', automation:'自动回复规则', data_export:'数据导出'};
  const platformNames = {douyin:'抖音', xhs:'小红书', kuaishou:'快手', shipinhao:'视频号', tiktok:'TikTok'};
  const banner = document.createElement('p');
  banner.id = 'mall-platform-status'; banner.setAttribute('role', 'status');
  banner.style.cssText = 'padding:8px 12px;border:1px solid var(--line);border-radius:8px;color:var(--mut)';
  (document.querySelector('.main') || document.querySelector('main'))?.prepend(banner);
  function paintPlatformStatus() {
    const platform = typeof PLATFORM === 'string' ? PLATFORM : 'douyin';
    const enabled = state?.authorized && state.features['platform_' + platform] === true;
    banner.hidden = !!enabled;
    banner.textContent = !state ? '正在读取商城授权…' : '当前' + (platformNames[platform] || '平台') + '业务未授权，可查看已有记录；使用业务功能前请打开“商城账号”登录并同步权益。';
    document.querySelectorAll('#cs-platform option').forEach(option => {
      const name = platformNames[option.value] || option.value;
      option.textContent = name + (state?.authorized && state.features['platform_' + option.value] === true ? '' : '（仅历史）');
    });
  }
  globalThis.CreatorHubMall = {
    platformChanged: paintPlatformStatus,
    // UI feedback only. Backend resolves actual persisted account/task platforms.
    beforeRequest(path, opts) {
      if (!state) return;
      const url = new URL(path, location.href), method = (opts?.method || 'GET').toUpperCase();
      if (url.pathname.startsWith('/api/mall/') || !/\/(?:collections|monitors|comment-watches|danmaku-watches|account-works|account-actions|interactions|publish|comment-rules|comment-tasks|dm)(?:\/|$)/.test(url.pathname)) return;
      if (method === 'GET' || method === 'HEAD' || url.pathname.endsWith('/cancel')) return;
      let body = {};
      try { if (typeof opts?.body === 'string') body = JSON.parse(opts.body); } catch (_) {}
      const platform = body.platform || url.searchParams.get('platform') || (typeof PLATFORM === 'string' ? PLATFORM : 'douyin');
      if (!state.authorized || state.features['platform_' + platform] !== true) {
        throw new Error('当前套餐未开放' + (platformNames[platform] || '该平台') + '业务，请打开“商城账号”同步权益');
      }
    }
  };
  function controls() {
    const signedIn = !!state?.account.id;
    const disabled = {login: !state?.configured || signedIn || state?.login_pending,
      'cancel-login': !state?.login_pending, activate: !signedIn || state?.activation_supported === false,
      sync: !signedIn, logout: !signedIn};
    dialog.querySelectorAll('[data-action]').forEach(b => b.disabled = busy || !!disabled[b.dataset.action]);
  }
  async function refresh() {
    const r = await fetch('/api/mall/status');
    if (!r.ok) throw Error('无法读取商城状态，请稍后重试');
    state = await r.json();
    dialog.querySelector('[data-account]').textContent = state.account.id
      ? '当前账号：' + (state.account.display_name || state.account.username || state.account.id) : '尚未登录商城账号';
    notice.textContent = state.login_pending ? '请在浏览器中完成商城登录；登录页有效期为 3 分钟。' : state.message;
    dialog.querySelector('[data-activation-note]').textContent = state.activation_message || '';
    dialog.querySelector('[data-expiry]').textContent = state.expires_at
      ? '当前授权有效至：' + new Date(state.expires_at * 1000).toLocaleString() : '';
    const features = Object.entries(labels).filter(([k]) => state.features[k] === true).map(([,v]) => v);
    const platforms = Object.entries(platformNames).filter(([k]) => state.features['platform_' + k] === true).map(([,v]) => v);
    dialog.querySelector('[data-platforms]').textContent = state.authorized ? '已授权平台：' + (platforms.join('、') || '无') : '';
    dialog.querySelector('[data-limits]').textContent = state.authorized
      ? (state.features.account_unlimited === true ? '账号不限' : '账号规则以套餐为准') + ' · ' + (state.features.device_unlimited === true ? '设备不限' : '设备规则以套餐为准') : '';
    dialog.querySelector('[data-features]').textContent = state.authorized
      ? '当前可用功能：' + (features.join('、') || '无已开放功能') : '';
    const a = dialog.querySelector('[data-purchase]');
    if (state.purchase_url) a.href = state.purchase_url; else a.removeAttribute('href');
    if (!state.login_pending) { loginLink.hidden = true; loginLink.removeAttribute('href'); }
    controls();
    paintPlatformStatus();
  }
  async function run(action) {
    if (busy) return;
    if (action === 'activate' && !confirm('确认用当前商城账号注册并激活本机？设备规则以已购套餐为准。')) return;
    busy = true; controls();
    const popup = action === 'login' ? window.open('about:blank', '_blank') : null;
    if (popup) popup.opener = null;
    try {
      if (!token) {
        const r = await fetch('/api/mall/session');
        if (!r.ok) throw Error('无法连接本机服务');
        token = (await r.json()).csrf_token;
      }
      const r = await fetch('/api/mall/' + action, {method:'POST',
        headers:{'X-Mall-Session':token, 'Content-Type':'application/json'}, body:'{}'});
      const data = await r.json();
      if (!r.ok) { if (r.status === 403) token = ''; throw Error(data.detail?.message || data.detail || '商城操作未完成'); }
      if (data?.url) {
        loginLink.href = data.url; loginLink.hidden = false;
        if (popup) popup.location = data.url;
      }
      await refresh();
    } catch (e) {
      if (popup) popup.close();
      notice.textContent = e.message;
    } finally { busy = false; controls(); }
  }
  async function showStatus() {
    if (refreshing) return;
    refreshing = true;
    try { await refresh(); } catch (e) { notice.textContent = e.message; }
    finally { refreshing = false; }
  }
  button.onclick = () => { dialog.showModal(); showStatus(); };
  dialog.querySelector('[data-close]').onclick = () => dialog.close();
  dialog.querySelectorAll('[data-action]').forEach(b => b.onclick = () => run(b.dataset.action));
  showStatus();
  setInterval(() => { if (!busy) showStatus(); }, 3000);
  function syncOnReturn() {
    if (Date.now() - lastSync < 45000) return;
    lastSync = Date.now();
    fetch('/api/mall/status').then(r => r.json()).then(s => { if (s.account.id) run('sync'); }).catch(() => {});
  }
  window.addEventListener('online', syncOnReturn);
  window.addEventListener('focus', syncOnReturn);
})();
