/* Login-page images, clicks and keyboard input share one serialized view. */
(() => {
  let active = null;
  const element = id => document.getElementById(id);
  const hint = "点击画面中的输入框后可直接输入或粘贴；也可扫码登录。";

  function inputHint(state) {
    if (state.blocked) return "请等待新画面，再点击要输入的位置。";
    if (!state.inputToken) return hint;
    return `已选中：${state.inputLabel || "输入框"}。` +
      (document.activeElement === element("login-view-keyboard")
        ? "可直接输入或粘贴。" : "点击下方“远程登录输入”即可继续输入。");
  }

  function showFocus(state) {
    const marker = element("login-view-focus"), image = element("login-view-image");
    if (!marker || !image) return;
    const box = state.inputBounds;
    marker.hidden = active !== state || state.blocked || !state.inputToken || !box || !image.naturalWidth;
    if (marker.hidden) return;
    marker.style.left = `${image.offsetLeft + image.clientLeft + box.x / image.naturalWidth * image.clientWidth}px`;
    marker.style.top = `${image.offsetTop + image.clientTop + box.y / image.naturalHeight * image.clientHeight}px`;
    marker.style.width = `${box.width / image.naturalWidth * image.clientWidth}px`;
    marker.style.height = `${box.height / image.naturalHeight * image.clientHeight}px`;
  }

  function message(state, text, keep = 0) {
    if (active !== state) return;
    state.messageUntil = Date.now() + keep;
    element("login-view-status").textContent = text;
  }

  function stop() {
    const previous = active;
    active = null;
    if (previous) {
      previous.queue.length = 0;
      previous.inputToken = null;
      clearTimeout(previous.timer);
      for (const request of previous.requests) request.abort();
      if (previous.url) URL.revokeObjectURL(previous.url);
    }
    const panel = element("login-view");
    if (panel) panel.hidden = true;
    const image = element("login-view-image");
    if (image) { image.hidden = true; image.removeAttribute("src"); }
    const keyboard = element("login-view-keyboard");
    if (keyboard) { keyboard.value = ""; keyboard.blur(); }
    const marker = element("login-view-focus");
    if (marker) marker.hidden = true;
  }

  async function request(state, url, options = {}, image = false) {
    const controller = new AbortController();
    state.requests.add(controller);
    const timeout = setTimeout(() => controller.abort(), 12000);
    try {
      const response = await fetch(url, { ...options, cache: "no-store", signal: controller.signal });
      if (!response.ok) {
        const body = await response.json();
        throw new Error(typeof body.detail === "string" ? body.detail : "请等待新画面后重试");
      }
      return image ? { blob: await response.blob(), frame: response.headers.get("X-Login-Frame") }
        : await response.json();
    } finally {
      clearTimeout(timeout);
      state.requests.delete(controller);
    }
  }

  function schedule(state, delay = 1000) {
    if (active !== state) return;
    clearTimeout(state.timer);
    state.timer = setTimeout(() => refresh(state), delay);
  }

  async function refresh(state) {
    if (active !== state || state.refreshing) return;
    if (document.hidden || state.interacting) { schedule(state); return; }
    state.refreshing = true;
    const generation = state.generation;
    let nextUrl = null;
    try {
      const frame = await request(state,
        "/api/login/browser/frame?task_id=" + encodeURIComponent(state.task), {}, true);
      if (active !== state || generation !== state.generation || state.interacting) return;
      if (!frame.frame) throw new Error("画面缺少交互标识，请刷新页面后重试");
      nextUrl = URL.createObjectURL(frame.blob);
      const decoded = new Image();
      decoded.src = nextUrl;
      await decoded.decode();
      if (active !== state || generation !== state.generation || state.interacting) return;
      const image = element("login-view-image");
      const previousUrl = state.url;
      image.src = nextUrl;
      image.hidden = false;
      state.url = nextUrl;
      nextUrl = null;
      state.frame = frame.frame;
      if (previousUrl) URL.revokeObjectURL(previousUrl);
      showFocus(state);
      if (Date.now() >= state.messageUntil) message(state, inputHint(state));
    } catch (error) {
      if (active === state && generation === state.generation && Date.now() >= state.messageUntil) {
        message(state, error.name === "AbortError" ? "画面连接较慢，正在重试…" : error.message, 3000);
      }
    } finally {
      if (nextUrl) URL.revokeObjectURL(nextUrl);
      state.refreshing = false;
      if (active === state && !state.interacting) schedule(state, generation === state.generation ? 1000 : 0);
    }
  }

  function click(event) {
    const state = active;
    if (!state) return;
    const image = event.currentTarget;
    const box = image.getBoundingClientRect();
    if (!box.width || !box.height) return;
    // Map the actual image content, excluding its border (including CSS zoom).
    const scaleX = box.width / image.offsetWidth, scaleY = box.height / image.offsetHeight;
    const width = image.clientWidth * scaleX, height = image.clientHeight * scaleY;
    const x = (event.clientX - box.left - image.clientLeft * scaleX) / width;
    const y = (event.clientY - box.top - image.clientTop * scaleY) / height;
    if (x < 0 || x > 1 || y < 0 || y > 1) return;
    if (!state.frame) {
      const field = state.inputBounds;
      const px = x * image.naturalWidth, py = y * image.naturalHeight;
      const samePendingClick = state.pendingClick && state.lastClick &&
        Math.abs(x - state.lastClick.x) * image.naturalWidth < 12 &&
        Math.abs(y - state.lastClick.y) * image.naturalHeight < 12;
      const sameInput = field && (state.inputToken || (state.interacting && !state.pendingClick)) && px >= field.x - 4 &&
        px <= field.x + field.width + 4 && py >= field.y - 4 && py <= field.y + field.height + 4;
      if (!state.blocked && (samePendingClick || sameInput)) {
        // A second click while the first click/frame is in flight is common.
        // Keep keyboard capture; never blur it or replay the consumed click.
        state.wantKeyboard = true;
        element("login-view-keyboard").focus({ preventScroll: true });
        message(state, state.inputToken ? inputHint(state) : "正在连接输入框，可直接输入…", 2000);
      } else {
        // Do not send text to the previously selected field if a new field
        // could not be selected from the frame currently being displayed.
        state.blocked = true;
        state.wantKeyboard = false;
        state.queue.length = 0;
        showFocus(state);
        message(state, "画面正在更新，请稍候再点击新的输入框。", 3000);
      }
      schedule(state, 0);
      return;
    }
    const frame = state.frame;
    state.frame = null;
    state.blocked = false;
    state.wantKeyboard = true;
    state.pendingClick = true;
    state.lastClick = { x, y };
    element("login-view-keyboard").focus({ preventScroll: true });
    state.queue.push({ kind: "click", frame_id: frame, x, y });
    pump(state);
  }

  async function pump(state) {
    if (active !== state || state.interacting || !state.queue.length) return;
    state.interacting = true;
    ++state.generation;
    clearTimeout(state.timer);
    try {
      while (active === state && state.queue.length) {
        const action = state.queue.shift();
        let path, body;
        if (action.kind === "click") {
          message(state, "正在定位输入框或按钮…");
          path = "/api/login/browser/click";
          body = { task_id: state.task, frame_id: action.frame_id, x: action.x, y: action.y };
        } else {
          if (!state.inputToken) throw new Error("请先点击画面中的手机号、验证码或密码输入框");
          message(state, "正在输入…");
          path = "/api/login/browser/input";
          body = { task_id: state.task, input_token: state.inputToken,
            ...(action.kind === "text" ? { text: action.text } : { key: action.key }) };
          state.inputToken = null;
        }
        const result = await request(state, path, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (active !== state) return;
        state.inputToken = result.input_token || null;
        state.inputBounds = result.input_bounds || null;
        state.inputLabel = result.input_label || "输入框";
        if (action.kind === "click") state.pendingClick = false;
        element("login-view-keyboard").inputMode = result.input_mode || "text";
        if (state.wantKeyboard && !state.blocked && state.inputToken) {
          element("login-view-keyboard").focus({ preventScroll: true });
        }
        showFocus(state);
        message(state, state.inputToken || state.blocked ? inputHint(state)
          : "操作已发送，正在更新画面…", 2000);
      }
    } catch (error) {
      state.queue.length = 0;
      state.inputToken = null;
      state.pendingClick = false;
      showFocus(state);
      message(state, error.name === "AbortError"
        ? "操作结果未确认，请查看新画面并重新点击输入框后再操作。" : error.message, 5000);
    } finally {
      state.interacting = false;
      state.frame = null;
      // Input is never retried. Discard any capture made before this click.
      ++state.generation;
      schedule(state, 0);
    }
  }

  function enqueue(kind, value) {
    const state = active;
    if (!state || !value) return;
    if (state.blocked) { message(state, "请先在新画面中重新点击要输入的框。", 3000); return; }
    if (!state.inputToken && !state.interacting && !state.queue.length) {
      message(state, "请先点击上方画面中的输入框，再输入内容。", 4000);
      return;
    }
    if (kind === "text" && value.length > 4096) {
      message(state, "一次输入内容过长，请分段输入。", 4000);
      return;
    }
    // Preserve typing/click/Tab order, including fast typing while a request
    // is in flight. Adjacent text can share one insert operation.
    const last = state.queue[state.queue.length - 1];
    if (kind === "text" && last?.kind === "text" && last.text.length + value.length <= 4096) last.text += value;
    else state.queue.push({ kind, [kind]: value });
    pump(state);
  }

  function typed(event) {
    if (event.isComposing || active?.composing) return;
    const input = element("login-view-keyboard"), text = input.value;
    input.value = "";
    enqueue("text", text);
  }

  function keydown(event) {
    if (event.isComposing || active?.composing || event.keyCode === 229) return;
    let key = event.key;
    if ((event.ctrlKey || event.metaKey) && key.toLowerCase() === "a") key = "ControlOrMeta+A";
    else if (event.ctrlKey || event.metaKey || event.altKey) return;
    else if (!["Backspace", "Delete", "Tab", "Enter", "Escape", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(key)) return;
    else if (event.shiftKey && ["Tab", "ArrowLeft", "ArrowRight", "Home", "End"].includes(key)) key = "Shift+" + key;
    event.preventDefault();
    enqueue("key", key);
  }

  function start(task) {
    if (active && active.task === task) return;
    stop();
    if (!element("login-view")) return;
    const state = { task, requests: new Set(), timer: null, url: null, frame: null,
      interacting: false, refreshing: false, generation: 0, messageUntil: 0,
      queue: [], inputToken: null, inputBounds: null, inputLabel: "", composing: false,
      pendingClick: false, lastClick: null, blocked: false, wantKeyboard: false };
    active = state;
    element("login-view").hidden = false;
    message(state, "正在连接登录画面…");
    const image = element("login-view-image");
    // Native mousedown on an image moves focus to the document before click.
    // Repeated clicks must not disconnect the keyboard input proxy.
    image.onmousedown = event => event.preventDefault();
    image.onclick = click;
    const keyboard = element("login-view-keyboard");
    keyboard.onkeydown = keydown;
    keyboard.oninput = typed;
    keyboard.onfocus = () => {
      if (active === state) {
        state.wantKeyboard = true;
        if (state.inputToken) message(state, inputHint(state), 2000);
      }
    };
    keyboard.onblur = () => {
      if (active === state && state.inputToken && !state.interacting) message(state, inputHint(state), 2000);
    };
    keyboard.oncompositionstart = () => { if (active) active.composing = true; };
    keyboard.oncompositionend = event => { if (active) active.composing = false; typed(event); };
    keyboard.onbeforeinput = event => {
      if (event.isComposing || active?.composing) return;
      const key = { deleteContentBackward: "Backspace", deleteContentForward: "Delete" }[event.inputType];
      if (key) { event.preventDefault(); enqueue("key", key); }
    };
    keyboard.onpaste = event => {
      event.preventDefault();
      enqueue("text", event.clipboardData.getData("text/plain"));
      keyboard.value = "";
    };
    document.querySelectorAll("[data-login-key]").forEach(button => {
      button.onclick = () => { keyboard.focus({ preventScroll: true }); enqueue("key", button.dataset.loginKey); };
    });
    refresh(state);
  }

  window.LoginView = { start, stop };
  window.addEventListener("pagehide", stop);
  window.addEventListener("resize", () => { if (active) showFocus(active); });
  document.addEventListener("pointerdown", event => {
    if (active && !event.target.closest("#login-view-image,#login-view-keyboard,[data-login-key]")) active.wantKeyboard = false;
  });
})();
