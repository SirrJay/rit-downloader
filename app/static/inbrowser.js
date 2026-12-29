/* Rit Downloader - social sites shown inside the app (Accounts).
   Each site runs in the app's own private browser profile, invisibly, so sign-ins stay in Rit Downloader and the
   user's usual browser is never touched. Its picture is streamed into the Accounts tab, and clicks, typing,
   scrolling and pasting are sent back (Chromium DevTools protocol), so it works like a browser tab inside the app:
   sound, sign-in pop-ups, file uploads and downloads included. */
"use strict";
const InBrowser = (() => {
  // ------------------------------------------------------------------ one DevTools connection
  class Cdp {
    constructor(url) { this.url = url; this.n = 0; this.wait = new Map(); this.on = {}; this.closed = false; }
    open() {
      return new Promise((res, rej) => {
        const ws = this.ws = new WebSocket(this.url);
        ws.onopen = () => res(this);
        ws.onerror = () => rej(new Error("The browser could not be started."));
        ws.onclose = () => {
          this.closed = true;
          for (const w of this.wait.values()) w.rej(new Error("closed"));
          this.wait.clear();
          if (this.onclose) this.onclose();
        };
        ws.onmessage = (ev) => {
          const m = JSON.parse(ev.data);
          if (m.id && this.wait.has(m.id)) {
            const w = this.wait.get(m.id); this.wait.delete(m.id);
            m.error ? w.rej(new Error(m.error.message)) : w.res(m.result || {});
          } else if (m.method && this.on[m.method]) this.on[m.method](m.params || {});
        };
      });
    }
    send(method, params = {}) {
      if (!this.ws || this.ws.readyState !== 1) return Promise.reject(new Error("closed"));
      const id = ++this.n;
      return new Promise((res, rej) => { this.wait.set(id, { res, rej }); this.ws.send(JSON.stringify({ id, method, params })); });
    }
    fire(method, params = {}) { this.send(method, params).catch(() => {}); }
    close() { this.onclose = null; try { this.ws && this.ws.close(); } catch { /* gone */ } }
  }

  const S = { site: "", info: {}, page: null, br: null, cur: "", pages: {}, popups: {}, titles: {}, url: "", w: 0, h: 0,
              shown: false, ready: false, box: null, onState: null, cursorT: 0, name: "", logo: "" };
  // S.pages[site] = target id of the site's page; S.popups[site] = [target ids of pop-ups and new tabs it opened]

  // ------------------------------------------------------------------ the panel
  function build(box) {
    S.box = box;
    box.innerHTML = `
      <div class="ib-bar">
        <span class="ib-site" id="ibSite"></span>
        <button class="btn ghost icon sm" data-ib="back" title="${esc(t("Back"))}">◀</button>
        <button class="btn ghost icon sm" data-ib="fwd" title="${esc(t("Forward"))}">▶</button>
        <button class="btn ghost icon sm" data-ib="reload" title="${esc(t("Reload"))}">⟳</button>
        <button class="btn ghost icon sm" data-ib="home" title="${esc(t("Home page of this site"))}">⌂</button>
        <input class="ib-url" id="ibUrl" spellcheck="false" autocomplete="off">
        <button class="btn sm primary" data-ib="dl" title="${esc(t("Download the video on this page"))}">⬇ ${esc(t("Download"))}</button>
        <button class="btn sm" data-ib="play" title="${esc(t("Play this page's video in the Rit player"))}">▶ ${esc(t("Play"))}</button>
        <span class="ib-acct" id="ibAcct"></span>
      </div>
      <div class="ib-pages hidden" id="ibPages"></div>
      <div class="ib-view" id="ibView">
        <img class="ib-img" id="ibImg" alt="" draggable="false">
        <textarea class="ib-key" id="ibKey" aria-label="${esc(t("Typing goes to the site"))}" autocomplete="off" spellcheck="false"></textarea>
        <div class="ib-wait" id="ibWait"><div class="ib-spin"></div><span>${esc(t("Opening..."))}</span></div>
        <div class="ib-menu hidden" id="ibMenu"></div>
      </div>`;
    bindInput();
    box.querySelector(".ib-bar").addEventListener("click", (e) => {
      const b = e.target.closest("[data-ib]"); if (!b) return;
      ({ back: () => history(-1), fwd: () => history(1), reload: () => S.page && S.page.fire("Page.reload", {}),
         home: () => go(S.info.url), dl: () => offer(S.url, b), play: () => playHere(S.url) }[b.dataset.ib] || (() => {}))();
    });
    $("#ibUrl").addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      const v = e.target.value.trim(); if (!v) return;
      go(/^[a-z][\w+.-]*:\/\//i.test(v) ? v : /^[^\s]+\.[^\s]{2,}$/.test(v) ? "https://" + v
        : "https://www.google.com/search?q=" + encodeURIComponent(v));
      $("#ibKey").focus();
    });
    $("#ibPages").addEventListener("click", (e) => {
      const x = e.target.closest("[data-pclose]");
      if (x) { e.stopPropagation(); return closePopup(x.dataset.pclose); }
      const p = e.target.closest("[data-pid]");
      if (p) attach(p.dataset.pid);
    });
    new ResizeObserver(() => fit()).observe($("#ibView"));
    window.addEventListener("resize", () => fit());
  }

  function wait(on, text) {
    const w = $("#ibWait"); if (!w) return;
    w.classList.toggle("hidden", !on);
    if (text) w.querySelector("span").textContent = text;
  }

  // ------------------------------------------------------------------ open a site / switch page
  async function show(site, name, logo) {
    S.shown = true;
    S.name = name || S.name; S.logo = logo || S.logo;
    $("#ibSite").innerHTML = `<span class="acc-logo">${logo || ""}</span><b>${esc(name)}</b>`;
    if (S.site === site && S.page && !S.page.closed) { start(); return; }
    if (S.site && S.page) S.page.fire("Runtime.evaluate", { expression: "document.querySelectorAll('video, audio').forEach((m) => m.pause())" });
    S.site = site;
    wait(true, t("Opening..."));
    $("#ibImg").removeAttribute("src");
    let info;
    try { info = await api("accounts/view", { site }); }
    catch (e) { wait(true, t(e.message)); return; }
    if (S.site !== site) return;
    S.info = info;
    S.pages[site] = info.target;
    await connectBrowser(info);
    await attach(info.target, info.fresh ? info.url : "");
  }

  async function connectBrowser(info) {
    if (S.br && !S.br.closed && S.br.url === info.browser_ws) return;
    if (S.br) S.br.close();
    const br = S.br = new Cdp(info.browser_ws);
    try { await br.open(); } catch { return; }
    br.on["Target.targetCreated"] = ({ targetInfo: ti }) => {
      if (ti.type !== "page" || !ti.openerId) return;
      const owner = Object.keys(S.pages).find((k) => S.pages[k] === ti.openerId || (S.popups[k] || []).includes(ti.openerId));
      if (!owner) return;
      (S.popups[owner] = S.popups[owner] || []).push(ti.targetId);
      S.titles[ti.targetId] = ti.title || ti.url;
      if (owner === S.site) attach(ti.targetId);           // a sign-in pop-up or a link opened in a new tab
    };
    br.on["Target.targetInfoChanged"] = ({ targetInfo: ti }) => {
      if (S.titles[ti.targetId] !== undefined || Object.values(S.pages).includes(ti.targetId)) { S.titles[ti.targetId] = ti.title || ti.url; renderPages(); }
    };
    br.on["Target.targetDestroyed"] = ({ targetId }) => {
      for (const k of Object.keys(S.popups)) S.popups[k] = S.popups[k].filter((x) => x !== targetId);
      delete S.titles[targetId];
      if (targetId === S.cur) attach(S.pages[S.site]);       // the pop-up closed itself (for example after signing in)
      else renderPages();
    };
    br.on["Browser.downloadWillBegin"] = ({ suggestedFilename }) => toast(t("Saving {name}...", { name: suggestedFilename }));
    br.on["Browser.downloadProgress"] = ({ state }) => {
      if (state === "completed") toast(t("Saved in the “Rit Accounts” folder of your download folder."), "ok");
    };
    br.fire("Target.setDiscoverTargets", { discover: true });
    br.fire("Browser.setDownloadBehavior", { behavior: "allow", downloadPath: info.downloads, eventsEnabled: true });
  }

  function wsFor(tid) { return S.info.ws.replace(/[^/]+$/, tid); }

  async function attach(tid, navigate = "") {
    if (!tid) return;
    if (S.page) { S.page.fire("Page.stopScreencast", {}); S.page.close(); }
    S.cur = tid; S.ready = false;
    renderPages();
    const page = S.page = new Cdp(wsFor(tid));
    try { await page.open(); }
    catch {
      if (tid === S.pages[S.site]) { S.page = null; return reopen(); }
      return attach(S.pages[S.site]);
    }
    page.onclose = () => {       // the invisible browser was closed (idle, or the app restarted it): open the site again
      if (S.page !== page) return;
      S.ready = false;
      wait(true, t("Reconnecting..."));
      setTimeout(() => { if (S.page === page && S.shown) reopen(); }, 1200);
    };
    page.on["Page.screencastFrame"] = ({ data, sessionId }) => {
      page.fire("Page.screencastFrameAck", { sessionId });
      if (S.page !== page) return;
      $("#ibImg").src = "data:image/jpeg;base64," + data;
      wait(false);
    };
    page.on["Page.frameNavigated"] = ({ frame }) => { if (!frame.parentId) setUrl(frame.url); };
    page.on["Page.navigatedWithinDocument"] = ({ url }) => setUrl(url);
    page.on["Page.javascriptDialogOpening"] = ({ type, message, defaultPrompt }) => {
      let accept = true, text;
      if (type === "confirm" || type === "beforeunload") accept = window.confirm(message || t("Leave this page?"));
      else if (type === "prompt") { text = window.prompt(message, defaultPrompt || ""); accept = text !== null; }
      else window.alert(message);
      page.fire("Page.handleJavaScriptDialog", { accept, promptText: text || "" });
    };
    page.on["Page.fileChooserOpened"] = async ({ backendNodeId, mode }) => {
      toast(t("A file picker opened. It may be behind this window."));
      const r = await api("tools/pick", { many: mode === "selectMultiple" }).catch(() => ({}));
      const files = (r.files || []).map((f) => f.path);
      if (files.length) page.fire("DOM.setFileInputFiles", { files: mode === "selectMultiple" ? files : files.slice(0, 1), backendNodeId });
    };
    await page.send("Page.enable").catch(() => {});
    page.fire("Emulation.setUserAgentOverride", { userAgent: S.info.ua, userAgentMetadata: S.info.meta });
    page.fire("Emulation.setFocusEmulationEnabled", { enabled: true });
    page.fire("Page.setInterceptFileChooserDialog", { enabled: true });
    page.fire("Page.bringToFront", {});
    S.ready = true;
    await fit(true);
    if (navigate) page.fire("Page.navigate", { url: navigate });
    else page.send("Runtime.evaluate", { expression: "location.href", returnByValue: true }).then((r) => setUrl(r.result.value)).catch(() => {});
    $("#ibKey").focus({ preventScroll: true });
  }

  function reopen() {
    const site = S.site;
    S.site = "";
    if (site) show(site, S.name, S.logo);
  }

  function setUrl(u) {
    if (!u || u === "about:blank") return;
    S.url = u;
    const box = $("#ibUrl");
    if (box && document.activeElement !== box) box.value = u;
    if (S.onState) S.onState();
  }

  function renderPages() {
    const box = $("#ibPages"); if (!box) return;
    const list = S.site ? [S.pages[S.site], ...(S.popups[S.site] || [])].filter(Boolean) : [];
    box.classList.toggle("hidden", list.length < 2);
    box.innerHTML = list.map((id, i) => `<button class="ib-ptab${id === S.cur ? " on" : ""}" data-pid="${esc(id)}">
      <span>${esc((S.titles[id] || (i ? t("New tab") : t("Main page"))).slice(0, 40))}</span>
      ${i ? `<i data-pclose="${esc(id)}" title="${esc(t("Close"))}">✕</i>` : ""}</button>`).join("");
  }

  function closePopup(id) {
    if (S.br) S.br.fire("Target.closeTarget", { targetId: id });
    if (id === S.cur) attach(S.pages[S.site]);
  }

  async function history(step) {
    if (!S.page) return;
    try {
      const h = await S.page.send("Page.getNavigationHistory");
      const e = h.entries[h.currentIndex + step];
      if (e) S.page.fire("Page.navigateToHistoryEntry", { entryId: e.id });
    } catch { /* closed */ }
  }
  function go(url) { if (S.page && url) S.page.fire("Page.navigate", { url }); }

  // ------------------------------------------------------------------ size and picture
  async function fit(force) {
    const view = $("#ibView");
    if (!S.box || !view || !S.shown) return;
    const main = S.box.closest("main");
    if (main) {        // the page fills the tab down to the bottom of the window; the app page itself does not scroll
      main.scrollTop = 0;
      const top = view.getBoundingClientRect().top, bottom = main.getBoundingClientRect().bottom;
      view.style.height = Math.max(300, Math.floor(bottom - top - 16)) + "px";
    }
    const w = Math.max(200, Math.floor(view.clientWidth)), h = Math.max(200, Math.floor(view.clientHeight));
    if (!S.page || !S.ready || (!force && w === S.w && h === S.h)) return;
    S.w = w; S.h = h;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    S.page.fire("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: dpr, mobile: false,
      screenWidth: w, screenHeight: h });
    start(dpr);
  }
  function start(dpr = Math.min(2, window.devicePixelRatio || 1)) {
    if (!S.page || !S.ready || !S.shown) return;
    S.page.fire("Page.stopScreencast", {});
    S.page.fire("Page.startScreencast", { format: "jpeg", quality: 82, maxWidth: Math.round(S.w * dpr), maxHeight: Math.round(S.h * dpr), everyNthFrame: 1 });
  }
  function hide() {
    S.shown = false;
    if (S.page) S.page.fire("Page.stopScreencast", {});
  }

  // ------------------------------------------------------------------ mouse, keyboard, paste
  const mods = (e) => (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.metaKey ? 4 : 0) | (e.shiftKey ? 8 : 0);
  const BTN = ["left", "middle", "right"];
  function at(e) { const r = $("#ibImg").getBoundingClientRect(); return { x: Math.round(e.clientX - r.left), y: Math.round(e.clientY - r.top) }; }
  function mouse(type, e, extra = {}) {
    if (!S.page || !S.ready) return;
    S.page.fire("Input.dispatchMouseEvent", { type, ...at(e), modifiers: mods(e), buttons: e.buttons, ...extra });
  }
  function bindInput() {
    const view = $("#ibView"), key = $("#ibKey");
    let down = false, moveQ = null;
    view.addEventListener("mousedown", (e) => {
      if (e.target.closest("#ibMenu")) return;
      e.preventDefault(); menu(false);
      key.focus({ preventScroll: true });
      down = true;
      mouse("mousePressed", e, { button: BTN[e.button] || "left", clickCount: e.detail || 1 });
    });
    window.addEventListener("mouseup", (e) => {
      if (!down) return;
      down = false;
      mouse("mouseReleased", e, { button: BTN[e.button] || "left", clickCount: e.detail || 1 });
    });
    window.addEventListener("mousemove", (e) => {
      if (!down && !e.target.closest("#ibImg")) return;
      if (moveQ) { moveQ = e; return; }
      moveQ = e;
      requestAnimationFrame(() => {
        const m = moveQ; moveQ = null;
        mouse("mouseMoved", m, { button: m.buttons & 1 ? "left" : m.buttons & 2 ? "right" : "none" });
        cursorAt(m);
      });
    });
    view.addEventListener("wheel", (e) => {
      e.preventDefault();
      const k = e.deltaMode === 1 ? 40 : e.deltaMode === 2 ? S.h : 1;
      mouse("mouseWheel", e, { button: "none", deltaX: e.deltaX * k, deltaY: e.deltaY * k });
    }, { passive: false });
    view.addEventListener("contextmenu", (e) => { e.preventDefault(); if (!e.target.closest("#ibMenu")) rightMenu(e); });
    view.addEventListener("dblclick", (e) => e.preventDefault());

    key.addEventListener("keydown", (e) => {
      e.stopPropagation();
      if (e.isComposing || e.keyCode === 229) return;            // typing with an input method (Chinese, Hindi...)
      const ctrl = e.ctrlKey || e.metaKey, k = e.key.toLowerCase();
      if (ctrl && k === "v") return;                             // the paste event below sends the text
      if (ctrl && (k === "c" || k === "x")) setTimeout(copySelection, 80);
      if (ctrl && k === "l") { e.preventDefault(); $("#ibUrl").focus(); $("#ibUrl").select(); return; }
      if ((ctrl && k === "r") || e.key === "F5") { e.preventDefault(); S.page && S.page.fire("Page.reload", {}); return; }
      if (e.altKey && (e.key === "ArrowLeft" || e.key === "ArrowRight")) { e.preventDefault(); history(e.key === "ArrowLeft" ? -1 : 1); return; }
      e.preventDefault();
      if (!S.page || !S.ready) return;
      const printable = e.key.length === 1 && !ctrl && !e.altKey;
      const text = printable ? e.key : e.key === "Enter" ? "\r" : "";
      S.page.fire("Input.dispatchKeyEvent", { type: text ? "keyDown" : "rawKeyDown", key: e.key, code: e.code, text, unmodifiedText: text,
        windowsVirtualKeyCode: e.keyCode, nativeVirtualKeyCode: e.keyCode, autoRepeat: e.repeat, location: e.location,
        isKeypad: e.location === 3, modifiers: mods(e) });
    });
    key.addEventListener("keyup", (e) => {
      e.stopPropagation();
      if (!S.page || !S.ready || e.isComposing) return;
      S.page.fire("Input.dispatchKeyEvent", { type: "keyUp", key: e.key, code: e.code, windowsVirtualKeyCode: e.keyCode,
        nativeVirtualKeyCode: e.keyCode, location: e.location, modifiers: mods(e) });
    });
    key.addEventListener("compositionend", (e) => { if (e.data && S.page) S.page.fire("Input.insertText", { text: e.data }); key.value = ""; });
    key.addEventListener("input", (e) => {
      if (e.isComposing) return;
      if (key.value && S.page) S.page.fire("Input.insertText", { text: key.value });
      key.value = "";
    });
    key.addEventListener("paste", (e) => {
      e.preventDefault(); e.stopPropagation();
      const text = (e.clipboardData && e.clipboardData.getData("text/plain")) || "";
      if (text && S.page) S.page.fire("Input.insertText", { text });
    });
  }

  async function evalIn(js) {
    if (!S.page) return null;
    try { return (await S.page.send("Runtime.evaluate", { expression: js, returnByValue: true })).result.value; }
    catch { return null; }
  }
  async function copySelection() {
    const text = await evalIn("String(getSelection())");
    if (text) navigator.clipboard.writeText(text).catch(() => {});
  }
  function cursorAt(e) {
    const now = Date.now();
    if (now - S.cursorT < 220) return;
    S.cursorT = now;
    const p = at(e);
    evalIn(`(() => { const e = document.elementFromPoint(${p.x}, ${p.y}); return e ? getComputedStyle(e).cursor : ""; })()`).then((c) => {
      $("#ibImg").style.cursor = c && c !== "auto" ? c : "default";
    });
  }

  // ------------------------------------------------------------------ right-click menu, download, play
  async function rightMenu(e) {
    const p = at(e);
    const info = JSON.parse(await evalIn(`(() => { const e = document.elementFromPoint(${p.x}, ${p.y});
      const a = e && e.closest("a[href]"), m = e && (e.closest("video") || e.closest("img"));
      return JSON.stringify({ href: a ? a.href : "", media: m && m.currentSrc && /^https?:/.test(m.currentSrc) && m.tagName === "IMG" ? m.currentSrc : "",
        sel: String(getSelection()).slice(0, 2000) }); })()`) || "{}");
    const items = [];
    if (info.href) {
      items.push(["dl-link", t("Download this link")], ["open-link", t("Open the link here")], ["copy-link", t("Copy the link")]);
    }
    if (info.media) items.push(["save-img", t("Save this picture")]);
    if (info.sel) items.push(["copy-text", t("Copy")]);
    items.push(["dl-page", t("Download the video on this page")], ["back", t("Back")], ["reload", t("Reload")], ["copy-page", t("Copy the address of this page")]);
    const m = $("#ibMenu");
    m.innerHTML = items.map(([k, l]) => `<button data-m="${k}">${esc(l)}</button>`).join("");
    const r = $("#ibView").getBoundingClientRect();
    m.style.left = Math.min(e.clientX - r.left, r.width - 230) + "px";
    m.style.top = Math.min(e.clientY - r.top, r.height - items.length * 34 - 10) + "px";
    menu(true);
    m.onclick = (ev) => {
      const b = ev.target.closest("[data-m]"); if (!b) return;
      menu(false);
      const act = b.dataset.m;
      if (act === "dl-link") offer(info.href, b);
      else if (act === "open-link") go(info.href);
      else if (act === "copy-link") navigator.clipboard.writeText(info.href).catch(() => {});
      else if (act === "copy-text") navigator.clipboard.writeText(info.sel).catch(() => {});
      else if (act === "copy-page") navigator.clipboard.writeText(S.url).catch(() => {});
      else if (act === "save-img") api("download", { items: [{ kind: "file", url: info.media, title: info.media.split("/").pop().split("?")[0] }] })
        .then(() => toast(t("Added to downloads"), "ok")).catch((x) => toast(x.message, "bad"));
      else if (act === "dl-page") offer(S.url, b);
      else if (act === "back") history(-1);
      else if (act === "reload") S.page && S.page.fire("Page.reload", {});
    };
  }
  function menu(on) { const m = $("#ibMenu"); if (m) m.classList.toggle("hidden", !on); }

  /** The video itself, not the playlist or mix it was opened from (a YouTube "watch" link carries both). */
  function oneVideo(url) {
    try {
      const u = new URL(url);
      if (/(^|\.)youtube\.com$/.test(u.hostname) && u.pathname === "/watch" && u.searchParams.get("v")) {
        const t0 = u.searchParams.get("t");
        return `https://www.youtube.com/watch?v=${u.searchParams.get("v")}${t0 ? "&t=" + t0 : ""}`;
      }
    } catch { /* not a link */ }
    return url;
  }

  /** Download choices for a link of the site (video, sound, or every option in Browse). */
  function offer(url, anchor) {
    if (!url || !/^https?:/.test(url)) return toast(t("Open a video first."), "bad");
    url = oneVideo(url);
    $$(".ib-pop").forEach((x) => x.remove());
    const pop = document.createElement("div");
    pop.className = "ib-pop card";
    pop.innerHTML = `<div class="u">${esc(url)}</div><div class="row">
      <button class="btn sm primary" data-o="video">${esc(t("Video"))}</button>
      <button class="btn sm primary" data-o="audio">${esc(t("Audio"))}</button>
      <button class="btn sm" data-o="more">${esc(t("More choices (quality, part, format)"))}</button>
      <button class="btn sm ghost" data-o="no">${esc(t("Close"))}</button></div>`;
    document.body.appendChild(pop);
    const r = anchor.getBoundingClientRect();
    pop.style.top = Math.min(window.innerHeight - 140, r.bottom + 6) + "px";
    pop.style.left = Math.max(8, Math.min(window.innerWidth - 440, r.left - 160)) + "px";
    const done = () => pop.remove();
    setTimeout(() => document.addEventListener("mousedown", function off(ev) { if (!pop.contains(ev.target)) { done(); document.removeEventListener("mousedown", off); } }), 0);
    pop.onclick = async (ev) => {
      const b = ev.target.closest("[data-o]"); if (!b) return;
      const a = b.dataset.o;
      done();
      if (a === "more") { showView("browse"); setKind("url"); $("#q").value = url; doSearch(); return; }
      if (a === "video" || a === "audio") {
        try {
          const r2 = await api("download", { items: [{ url, title: url }], options: barOptions({ mode: a }) });
          toast(r2.added ? t("Added to downloads") : r2.already ? t("{n} already downloaded (skipped)", { n: 1 }) : t("Already in the download list"), "ok");
        } catch (x) { toast(t(x.message), "bad"); }
      }
    };
  }

  function playHere(url) {
    if (!url || !/^https?:/.test(url)) return toast(t("Open a video first."), "bad");
    url = oneVideo(url);
    evalIn("document.querySelectorAll('video, audio').forEach((m) => m.pause())");
    Player.playRemote([{ url, title: (S.titles[S.cur] || url) }], 0, false);
    toast(t("Playing in the Rit player."), "ok");
  }

  // ------------------------------------------------------------------ keep the invisible browser while sites are open
  setInterval(() => { if (Object.keys(S.pages).length) api("accounts/ping", {}).catch(() => {}); }, 30000);

  async function closeSite(site) {
    delete S.pages[site]; delete S.popups[site];
    if (S.site === site) { if (S.page) S.page.close(); S.page = null; S.site = ""; S.cur = ""; }
    await api("accounts/closeview", { site }).catch(() => {});
  }

  return {
    build, show, hide, closeSite, fit,
    isOpen: (site) => !!S.pages[site],
    current: () => S.site,
    onState(fn) { S.onState = fn; },
  };
})();
