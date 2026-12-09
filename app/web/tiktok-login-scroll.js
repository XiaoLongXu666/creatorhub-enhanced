/* Only the active TikTok login image forwards wheel/trackpad gestures. */
(() => {
  let current = null;
  const clamp = value => Math.max(-1200, Math.min(1200, value));
  function stop() {
    if (!current) return;
    current.image.removeEventListener('wheel', current.wheel);
    current.image.removeEventListener('click', current.blockClick, true);
    current.image.removeEventListener('load', current.loaded);
    clearTimeout(current.timer);
    current.controller?.abort();
    current = null;
  }
  function sync(task, platform, status) {
    if (platform !== 'tiktok' || !['opening', 'waiting', 'verification'].includes(status)) {
      stop(); return;
    }
    if (current?.task === task) return;
    stop();
    const image = document.getElementById('login-view-image');
    if (!image) return;
    const state = { task, image, dx: 0, dy: 0, busy: false, stale: false };
    current = state;
    state.loaded = () => { if (!state.busy) state.stale = false; };
    state.blockClick = event => {
      if (state.busy || state.stale) { event.preventDefault(); event.stopImmediatePropagation(); }
    };
    state.wheel = event => {
      // Preserve browser zoom shortcuts; native page chrome is never intercepted.
      if (current !== state || image.hidden || event.ctrlKey) return;
      const box = image.getBoundingClientRect();
      if (!box.width || !box.height) return;
      event.preventDefault();
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? image.naturalHeight : 1;
      let dx = event.deltaX * unit, dy = event.deltaY * unit;
      if (event.shiftKey && !dx) { dx = dy; dy = 0; }
      state.dx = clamp(state.dx + dx);
      state.dy = clamp(state.dy + dy);
      state.x = Math.max(0, Math.min(1, (event.clientX - box.left) / box.width));
      state.y = Math.max(0, Math.min(1, (event.clientY - box.top) / box.height));
      if (!state.busy && !state.timer) state.timer = setTimeout(() => send(state), 80);
    };
    image.addEventListener('wheel', state.wheel, { passive: false });
    image.addEventListener('click', state.blockClick, true);
    image.addEventListener('load', state.loaded);
  }
  async function send(state) {
    state.timer = null;
    if (current !== state || (!state.dx && !state.dy)) return;
    state.busy = state.stale = true;
    const body = { task_id: state.task, x: state.x, y: state.y,
      delta_x: state.dx, delta_y: state.dy };
    state.dx = state.dy = 0;
    const marker = document.getElementById('login-view-focus');
    if (marker) marker.hidden = true;
    state.controller = new AbortController();
    const timeout = setTimeout(() => state.controller.abort(), 5000);
    try {
      const response = await fetch('/api/login/browser/tiktok-scroll', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body), signal: state.controller.signal,
      });
      if (!response.ok) throw new Error('scroll unavailable');
    } catch (_) {
      // An uncertain wheel operation is never automatically replayed.
      state.dx = state.dy = 0;
      if (current === state) {
        const label = document.getElementById('login-view-status');
        if (label) label.textContent = '请等待画面更新后再滚动。';
      }
    } finally {
      clearTimeout(timeout);
      state.busy = false;
      if (current === state && (state.dx || state.dy)) state.timer = setTimeout(() => send(state), 80);
    }
  }
  window.TikTokLoginScroll = { sync, stop };
  window.addEventListener('pagehide', stop);
})();
