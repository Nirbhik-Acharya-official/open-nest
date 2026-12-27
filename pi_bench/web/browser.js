if (document.body.dataset.browser === "true") {
  const form = document.querySelector("#browser-form");
  const display = document.querySelector("#shared-browser");
  const targets = document.querySelector(".targets");
  const image = document.querySelector("#browser-image");
  const pointer = document.querySelector("#browser-pointer");
  const address = document.querySelector("#browser-url");
  const back = document.querySelector("#browser-back");
  const close = document.querySelector("#browser-close");
  const status = document.querySelector("#browser-status");
  const tabs = document.querySelector("#browser-tabs");
  const engine = document.querySelector("#browser-engine");
  const appNames = { web: "the web", youtube: "YouTube", spotify: "Spotify" };
  let app = "web";
  let generation;
  let wheelDelta = 0;
  let errorTimer;
  let pending = false;
  let queued;
  let drag;
  let skipClick = false;
  let version = 0;
  let currentUrl;
  let activity;
  let frame;
  let imageUrl;
  let pendingImageUrl;
  const track = document.querySelector(".companion-track");
  form.hidden = false;
  tabs.hidden = false;

  async function swapImage(blob, expectedVersion) {
    const nextUrl = URL.createObjectURL(blob);
    const loader = new Image();
    loader.src = nextUrl;
    try {
      await loader.decode();
    } catch {
      URL.revokeObjectURL(nextUrl);
      return false;
    }
    if (expectedVersion !== version || display.hidden) {
      URL.revokeObjectURL(nextUrl);
      return false;
    }
    const previous = imageUrl;
    imageUrl = nextUrl;
    image.src = nextUrl;
    if (previous) {
      if (pendingImageUrl) URL.revokeObjectURL(pendingImageUrl);
      pendingImageUrl = previous;
    }
    return true;
  }

  async function request(action, data = {}) {
    const response = await fetch("/browser/action", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, source: "panel", ...data }),
    });
    const text = await response.text();
    let result;
    try {
      result = text ? JSON.parse(text) : {};
    } catch {
      throw new Error(`Browser returned HTTP ${response.status}.`);
    }
    if (!response.ok) throw new Error(result.error || `Browser returned HTTP ${response.status}.`);
    return result;
  }

  async function refresh(wait = false) {
    const before = version;
    const response = await fetch(`/browser/frame?after=${frame ?? ""}&wait=${wait ? 1 : 0}`);
    if (!response.ok) {
      const text = await response.text();
      let detail = `Browser returned HTTP ${response.status}.`;
      try {
        const parsed = text ? JSON.parse(text) : {};
        if (parsed.error) detail = parsed.error;
      } catch {
        // Keep HTTP status fallback.
      }
      throw new Error(detail);
    }
    const stateHeader = response.headers.get("X-Browser-State");
    if (!stateHeader) throw new Error("Missing browser state header.");
    const state = JSON.parse(stateHeader);
    const pixels = response.status === 200 ? await response.blob() : null;
    if (before !== version) return;
    if (display.hidden === state.active || state.generation !== generation) {
      generation = state.generation;
      app = state.app ?? "web";
      wheelDelta = 0;
      if (drag) skipClick = true;
      drag = undefined;
      document.body.classList.toggle("browsing", state.active);
      display.hidden = !state.active;
      back.hidden = !state.active;
      close.hidden = !state.active;
      targets.style.display = state.active ? "none" : "";
      engine.hidden = !state.active;
      engine.textContent = state.engine === "obscura" ? "Obscura" : "Chromium";
      engine.disabled = state.engine !== "obscura";
      engine.title = engine.disabled ? "Using Chromium" : "Reopen this page in Chromium";
      for (const button of tabs.querySelectorAll("button")) {
        button.setAttribute("aria-pressed", String(button.dataset.app === state.app));
      }
      address.placeholder = `Search ${appNames[app]} or enter an address`;
      if (!pixels) image.removeAttribute("src");
    }
    const parent = state.active ? display : targets;
    if (track.parentElement !== parent) parent.append(track);
    if (!state.active) {
      frame = state.frame;
      if (imageUrl) URL.revokeObjectURL(imageUrl);
      if (pendingImageUrl) URL.revokeObjectURL(pendingImageUrl);
      imageUrl = undefined;
      pendingImageUrl = undefined;
      if (currentUrl !== undefined) address.value = "";
      currentUrl = undefined;
      image.removeAttribute("src");
      return false;
    }
    if (state.activity !== activity) {
      const previous = activity ?? 0;
      activity = state.activity;
      if (activity > previous) track.dispatchEvent(new Event("browser-agent-action"));
    }
    if (state.url !== currentUrl) {
      currentUrl = state.url;
      if (document.activeElement !== address) address.value = state.url === "about:blank" ? "" : state.url;
    }
    display.style.setProperty("--browser-ratio", state.width / state.height);
    const swapped = pixels ? await swapImage(pixels, before) : true;
    if (before !== version) return false;
    if (swapped) frame = state.frame;
    pointer.hidden = !state.pointer;
    if (state.pointer) {
      pointer.style.left = `${100 * state.pointer[0] / state.width}%`;
      pointer.style.top = `${100 * state.pointer[1] / state.height}%`;
    }
    return Boolean(pixels && swapped);
  }

  function showError(message) {
    clearTimeout(errorTimer);
    status.textContent = message;
    status.hidden = !message;
    if (message) errorTimer = setTimeout(() => showError(""), 5500);
  }

  async function act(action, data) {
    // Keep the most recent destination if a tap arrives while a request is
    // in flight. Never replay a click or a drag on a different page.
    if (pending) {
      if (["open", "search", "switch", "close", "back"].includes(action)) {
        queued = { action, data };
        wheelDelta = 0;
      }
      return;
    }
    pending = true;
    version++;
    form.setAttribute("aria-busy", "true");
    try {
      showError("");
      const result = await request(action, data);
      if (result.verification_required) showError("Google needs a verification check on the screen.");
      version++;
      await refresh();
    } catch (error) {
      showError(error.message);
    } finally {
      pending = false;
      form.removeAttribute("aria-busy");
      if (queued) {
        const next = queued;
        queued = undefined;
        act(next.action, next.data);
      } else if (wheelDelta) flushWheel();
    }
  }

  form.addEventListener("submit", event => {
    event.preventDefault();
    const value = address.value.trim();
    if (!value) return;
    address.blur();
    if (/^https?:\/\//i.test(value)) act("open", { url: value });
    else if (/^(?:localhost|\[[\da-f:]+\]|[^\s/]+\.[^\s/]+)(?::\d+)?(?:\/\S*)?$/i.test(value)) {
      act("open", { url: `https://${value}` });
    } else act("search", { app, query: value });
  });
  address.addEventListener("focus", () => address.select());
  tabs.addEventListener("click", event => {
    const next = event.target.closest("button")?.dataset.app;
    if (next && (pending || display.hidden || next !== app)) act("switch", { app: next });
    else if (next) address.focus();
  });
  close.addEventListener("click", () => act("close"));
  back.addEventListener("click", () => act("back", { generation }));
  engine.addEventListener("click", () => act("reopen"));
  image.addEventListener("pointerdown", event => {
    if (!event.isPrimary) return;
    skipClick = false;
    if (event.pointerType === "mouse" || !image.naturalHeight) return;
    image.setPointerCapture(event.pointerId);
    drag = { id: event.pointerId, y: event.clientY, scale: image.naturalHeight / image.getBoundingClientRect().height };
  });
  image.addEventListener("pointermove", event => {
    if (event.pointerId !== drag?.id) return;
    const distance = drag.y - event.clientY;
    if (!skipClick && Math.abs(distance) < 7) return;
    skipClick = true;
    drag.y = event.clientY;
    wheelDelta += Math.round(distance * drag.scale);
    if (!pending) requestAnimationFrame(flushWheel);
  });
  image.addEventListener("lostpointercapture", event => {
    if (event.pointerId === drag?.id) drag = undefined;
  });
  image.addEventListener("click", event => {
    if (skipClick) return;
    const bounds = image.getBoundingClientRect();
    if (!image.naturalWidth || !image.naturalHeight || !bounds.width || !bounds.height) return;
    act("click", {
      generation,
      x: Math.max(0, Math.min(image.naturalWidth - 1, Math.floor((event.clientX - bounds.left) * image.naturalWidth / bounds.width))),
      y: Math.max(0, Math.min(image.naturalHeight - 1, Math.floor((event.clientY - bounds.top) * image.naturalHeight / bounds.height))),
    });
  });
  function flushWheel() {
    if (pending || !wheelDelta || display.hidden) return;
    const delta = Math.max(-3000, Math.min(3000, wheelDelta));
    wheelDelta = 0;
    act("scroll", { delta, generation });
  }
  display.addEventListener("wheel", event => {
    event.preventDefault();
    const scale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? image.naturalHeight : 1;
    wheelDelta += Math.round(event.deltaY * scale);
    if (!pending) requestAnimationFrame(flushWheel);
  }, { passive: false });

  async function poll() {
    const started = performance.now();
    let failed = false;
    const before = version;
    try {
      await refresh(true);
    } catch (error) {
      failed = true;
      if (before === version) showError(error.message);
    } finally {
      const interval = failed ? 350 : 16;
      setTimeout(poll, Math.max(0, interval - (performance.now() - started)));
    }
  }
  poll();
}
