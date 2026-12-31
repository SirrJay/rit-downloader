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
              shown: false, ready: false, box: null, onState: null, cursorT: 0, name: "", logo: "",
              news: {}, onNews: null, left: {}, usedAt: Date.now(), zoom: {}, max: false, fixed: {}, sent: {}, tell: false, winT: 0, signedIn: false };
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
        <button class="btn ghost icon sm" data-ib="tab" title="${esc(t("New tab"))}">＋</button>
        <button class="btn ghost icon sm" data-ib="more" title="${esc(t("More: zoom, save the page, repair"))}">⋯</button>
        <button class="btn ghost icon sm" data-ib="max" id="ibMax" title="${esc(t("Fill the screen (Esc to go back)"))}">⛶</button>
      </div>
      <div class="ib-err hidden" id="ibErr"></div>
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
         home: () => go(S.info.url), dl: () => offer(S.url, b), play: () => playHere(S.url),
         tab: newTab, max: () => maximize(!S.max), more: () => moreMenu(b) }[b.dataset.ib] || (() => {}))();
    });
    $("#ibUrl").addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      const v = e.target.value.trim(); if (!v) return;
      go(address(v));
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
    document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement && S.max) maximize(false); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && S.max && !document.fullscreenElement) maximize(false); }, true);
  }
  /** What was typed in an address or search box: an address, or words to search on Google. */
  function address(v) {
    return /^https?:\/\//i.test(v) ? v : !/\s/.test(v) && /^[^\s/]+\.[a-z]{2,}(:\d+)?([/?#].*)?$/i.test(v) ? "https://" + v
      : "https://www.google.com/search?q=" + encodeURIComponent(v);
  }
  // ------------------------------------------------------------------ fill the screen
  function maximize(on) {
    if (!S.box) return;
    S.max = !!on;
    document.body.classList.toggle("ib-maxed", S.max);
    const b = $("#ibMax"); if (b) b.classList.toggle("on", S.max);
    if (S.max && !document.fullscreenElement) document.documentElement.requestFullscreen().catch(() => {});     // whole screen when allowed, else the whole window
    if (!S.max && document.fullscreenElement) document.exitFullscreen().catch(() => {});
    fit(true); $("#ibKey").focus({ preventScroll: true });
  }
  async function newTab() {
    if (!S.br || !S.site) return;
    const url = "https://www.google.com/";
    try {
      const { targetId } = await S.br.send("Target.createTarget", { url });
      (S.popups[S.site] = S.popups[S.site] || []).push(targetId); S.titles[targetId] = t("New tab");
      await attach(targetId); $("#ibUrl").focus(); $("#ibUrl").select();
    } catch { toast(t("The browser could not be started."), "bad"); }
  }
  // ------------------------------------------------------------------ a site that answers with an error
  function problem(status, response) {
    const box = $("#ibErr");
    if (!status) {
      if (S.tell) { S.tell = false; toast(t("Repaired. Sign in again if the site asks."), "ok"); }        // only said once the site really opens
      box.classList.add("hidden"); return;
    }
    // 400 and 431: first start clean (old or oversized sign-in data), then try the site's other doors, when nothing is lost by it
    const step = S.fixed[S.site] || 0, others = S.info.others || [];
    if ((status === 400 || status === 431) && !S.signedIn && step <= others.length) {
      S.fixed[S.site] = step + 1;
      if (!step) return repair(true);
      wait(true, t("Trying another way in...")); setTimeout(settle, 6000);
      return go(others[step - 1]);
    }
    S.tell = false; wait(false);
    bar(`⚠ ${t("{name} answered with an error ({n}).", { name: S.name, n: status })} ${t("It often works in an ordinary window.")}`, status < 500, () => details(response));
  }
  function bar(text, canRepair, more) {
    const box = $("#ibErr");
    box.innerHTML = `<span>${esc(text)}</span>
      <button class="btn sm primary" data-fix="window">${esc(t("Open in its own window"))}</button>
      <button class="btn sm" data-fix="again">${esc(t("Try again"))}</button>
      ${canRepair ? `<button class="btn sm" data-fix="repair">${esc(t("Repair this site"))}</button>` : ""}
      ${more ? `<button class="btn sm ghost" data-fix="more">${esc(t("Details"))}</button><pre class="ib-more hidden"></pre>` : ""}`;
    box.classList.remove("hidden");
    box.onclick = (e) => {
      const b = e.target.closest("[data-fix]"); if (!b) return;
      if (b.dataset.fix === "more") { const p = $(".ib-more", box); p.textContent = more(); p.classList.toggle("hidden"); }
      else if (b.dataset.fix === "window") ownWindow();
      else if (b.dataset.fix === "again") { box.classList.add("hidden"); go(S.info.url); }
      else if (confirmInline(t("Repair {name}? It forgets what the site saved here, so you sign in again.", { name: S.name }))) repair(false);
    };
  }
  /** What was asked and answered, for a screenshot. Cookies only by name and size, never what is in them. */
  function details(r) {
    if (!r) return "";
    const pick = (h, skip) => Object.entries(h || {}).filter(([k]) => !skip.test(k)).map(([k, x]) => `  ${k}: ${String(x).slice(0, 140)}`).join("\n");
    const req = S.sent[r.rid] || {}, ck = Object.entries(req).find(([k]) => /^cookie$/i.test(k));
    const names = ck ? ck[1].split("; ").map((c) => { const i = c.indexOf("="); return `${c.slice(0, i)}(${c.length - i - 1})`; }).join(" ") : "none";
    return `Rit Downloader · ${new Date().toISOString()}\n${r.status} ${r.url.split("?")[0]}\n${S.info.browser} · ${r.protocol || ""} · ${r.remoteIPAddress || ""}\nCookies: ${names}\nSent:\n${pick(req, /^(cookie|authorization|x-client-data)$/i)}\nAnswered:\n${pick(r.headers, /^(set-cookie|content-security-policy.*|report-to|nel|permissions-policy)$/i)}`;
  }
  // ------------------------------------------------------------------ an ordinary window, for sites that refuse anything else
  async function ownWindow(url) {
    const site = S.site;
    try { await api("accounts/window", { site, url: url || S.url }); } catch (e) { return toast(t(e.message), "bad"); }
    if (S.max) maximize(false);
    if (S.page) S.page.close(); if (S.br) S.br.close();
    S.page = S.br = null; S.ready = false; S.pages = {}; S.popups = {}; S.titles = {}; S.cur = ""; renderPages();
    $("#ibErr").classList.add("hidden"); $("#ibImg").removeAttribute("src");
    waitWindow();
  }
  const settle = () => { if (!S.winT) wait(false); };          // a page that sends no picture must not wait forever
  function waitWindow() {
    clearInterval(S.winT);
    wait(true, t("The site is open in its own window. Sign in or look around there, then close that window: everything stays signed in here."), true);
    S.winT = setInterval(async () => {
      const r = await api("accounts/window").catch(() => null);
      if (!r || r.open) return;
      clearInterval(S.winT); S.winT = 0; wait(true, t("Opening...")); S.fixed = {};
      if (S.shown) reopen(); else S.site = "";
    }, 1500);
  }
  async function repair(auto) {
    const site = S.site; $("#ibErr").classList.add("hidden");
    S.fixed[site] = 1; S.tell = !auto;
    wait(true, t("Repairing the site..."));
    try { await api("accounts/repair", { site }); } catch (e) { wait(false); return toast(t(e.message), "bad"); }
    if (S.site !== site) return;
    go(S.info.url);
    setTimeout(settle, 4000);
  }
  // ------------------------------------------------------------------ news and fresh pages
  function news(tid, title) {              // "(3) WhatsApp": the number of new messages or notifications
    const site = Object.keys(S.pages).find((k) => S.pages[k] === tid); if (!site) return;
    const m = /^\s*[([](\d+)\+?[)\]]/.exec(title || ""), n = m ? +m[1] : 0, old = S.news[site] || 0;
    if (n === old) return;
    S.news[site] = n;
    if (S.onNews) S.onNews(site, n > old && !(S.shown && S.site === site) ? n - old : 0);
  }
  const BUSY = `(() => { const e = document.activeElement, ed = e && (e.isContentEditable || /^(INPUT|TEXTAREA)$/.test(e.tagName)) && (e.value || e.textContent || "").trim();
    return !!ed || [...document.querySelectorAll("video, audio")].some((m) => !m.paused && !m.muted) || [...document.querySelectorAll("textarea")].some((x) => x.offsetParent && x.value.trim()); })()`;
  const LIVE = ["whatsapp"];               // keeps itself up to date: never reloaded
  const age = () => (window.ritSettings().accounts_refresh ?? 15) * 60000;       // Accounts > "Refresh open sites by themselves"
  async function freshen() {               // the page in view, not used for a while: show what is new
    if (!age() || !S.page || !S.ready || LIVE.includes(S.site) || Date.now() - S.usedAt < age()) return;
    if (S.cur !== S.pages[S.site] || !(() => { try { return new URL(S.url).origin === new URL(S.info.url).origin; } catch { return false; } })()) return;
    if ((await evalIn(BUSY)) !== false) return;
    S.usedAt = Date.now(); S.page.fire("Page.reload", {});
  }
  setInterval(() => { if (S.shown) freshen(); }, 30000);
  /** Reload every open site (the button in Accounts). */
  async function refreshAll() {
    for (const [site, tid] of Object.entries(S.pages)) {
      if (LIVE.includes(site)) continue;
      const c = new Cdp(wsFor(tid));
      try {
        await c.open();
        const r = await c.send("Runtime.evaluate", { expression: BUSY, returnByValue: true });
        if (!r.result.value) await c.send("Page.reload", {});
      } catch { /* closed meanwhile */ } finally { c.close(); }
    }
  }

  function wait(on, text, done) {
    const w = $("#ibWait"); if (!w) return;
    let b = w.querySelector("button");
    if (done && !b) { b = document.createElement("button"); b.className = "btn sm"; w.appendChild(b); b.onclick = () => api("accounts/window", { close: true }).catch(() => {}); }
    if (b) { b.textContent = t("Close that window and go on"); b.classList.toggle("hidden", !done); }
    w.classList.toggle("hidden", !on);
    if (text) w.querySelector("span").textContent = text;
  }

  // ------------------------------------------------------------------ open a site / switch page
  async function show(site, name, logo, o = {}) {
    S.shown = true; S.signedIn = !!o.signedIn; $("#ibErr").classList.add("hidden");
    if (S.news[site] && S.onNews) setTimeout(() => S.onNews(site, 0), 0);
    S.name = name || S.name; S.logo = logo || S.logo;
    $("#ibSite").innerHTML = `<span class="acc-logo">${logo || ""}</span><b>${esc(name)}</b>`;
    if (S.site === site && S.page && !S.page.closed) {
      await fit(true); if (o.url) go(o.url); else freshen();
      return;
    }
    if (S.site) S.left[S.site] = S.usedAt;
    if (S.site && S.page) S.page.fire("Runtime.evaluate", { expression: "document.querySelectorAll('video, audio').forEach((m) => m.pause())" });
    S.site = site;
    wait(true, t("Opening..."));
    $("#ibImg").removeAttribute("src");
    let info;
    try { info = await api("accounts/view", { site }); }
    catch (e) { if (e.data && e.data.window) waitWindow(); else wait(true, t(e.message)); return; }
    if (S.site !== site) return;
    S.info = info;
    S.pages[site] = info.target;
    await connectBrowser(info);
    await attach(info.target, o.url || (info.fresh ? info.url : ""));
    S.usedAt = info.fresh || o.url ? Date.now() : (S.left[site] || Date.now());
    if (!info.fresh && !o.url) setTimeout(() => { if (S.site === site) freshen(); }, 1500);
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
      if (S.titles[ti.targetId] !== undefined || Object.values(S.pages).includes(ti.targetId)) { S.titles[ti.targetId] = ti.title || ti.url; renderPages(); news(ti.targetId, ti.title); }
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
    page.on["Network.requestWillBeSentExtraInfo"] = ({ requestId, headers }) => {
      const ids = Object.keys(S.sent); if (ids.length > 60) ids.slice(0, 40).forEach((k) => delete S.sent[k]);
      S.sent[requestId] = headers;
    };
    page.on["Network.responseReceived"] = ({ requestId, type, frameId, response }) => {       // the page itself, not its parts
      if (type !== "Document" || frameId !== tid || S.page !== page) return;
      response.rid = requestId;
      if (/^https?:/.test(response.url)) problem([400, 431, 500, 502, 503, 504].includes(response.status) ? response.status : 0, response);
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
    page.fire("Network.enable", { maxTotalBufferSize: 100000, maxResourceBufferSize: 50000 });
    if (S.info.rename) page.fire("Emulation.setUserAgentOverride", { userAgent: S.info.ua, userAgentMetadata: S.info.meta });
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
    if (/^https:\/\/accounts\.google\.com\/.*signin\/rejected/.test(u)) bar("⚠ " + t("Google only allows this sign-in in an ordinary window."), false, "");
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
      const top = view.getBoundingClientRect().top, bottom = S.max ? window.innerHeight : main.getBoundingClientRect().bottom - 16;
      view.style.height = Math.max(300, Math.floor(bottom - top)) + "px";
    }
    const z = zoomOf(), w = Math.max(200, Math.floor(view.clientWidth / z)), h = Math.max(200, Math.floor(view.clientHeight / z));
    if (!S.page || !S.ready || (!force && w === S.w && h === S.h)) return;
    S.w = w; S.h = h;
    const dpr = density();
    S.page.fire("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: dpr, mobile: false,
      screenWidth: w, screenHeight: h });
    start(dpr);
  }
  // On a narrow window the page is drawn a little smaller, so that the menus sites hide on narrow screens stay visible.
  const zoomOf = () => S.zoom[S.site] || Math.max(.7, Math.min(1, ($("#ibView").clientWidth || 1100) / 1100));
  const density = () => Math.min(2, window.devicePixelRatio || 1) * zoomOf();
  function setZoom(z) { S.zoom[S.site] = z ? Math.max(.4, Math.min(2, Math.round(z * 10) / 10)) : 0; fit(true); toast(Math.round(zoomOf() * 100) + "%"); }
  function start(dpr = density()) {
    if (!S.page || !S.ready || !S.shown) return;
    S.page.fire("Page.stopScreencast", {});
    S.page.fire("Page.startScreencast", { format: "jpeg", quality: 82, maxWidth: Math.round(S.w * dpr), maxHeight: Math.round(S.h * dpr), everyNthFrame: 1 });
  }
  function hide() {
    if (S.max) maximize(false);
    S.shown = false; S.left[S.site] = S.usedAt;
    if (S.page) S.page.fire("Page.stopScreencast", {});
  }

  // ------------------------------------------------------------------ mouse, keyboard, paste
  const mods = (e) => (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.metaKey ? 4 : 0) | (e.shiftKey ? 8 : 0);
  const BTN = ["left", "middle", "right"];
  function at(e) { const r = $("#ibImg").getBoundingClientRect(); const z = zoomOf(); return { x: Math.round((e.clientX - r.left) / z), y: Math.round((e.clientY - r.top) / z) }; }
  function mouse(type, e, extra = {}) {
    if (!S.page || !S.ready) return;
    S.page.fire("Input.dispatchMouseEvent", { type, ...at(e), modifiers: mods(e), buttons: e.buttons, ...extra });
  }
  function bindInput() {
    const view = $("#ibView"), key = $("#ibKey");
    let down = false, moveQ = null;
    view.addEventListener("mousedown", (e) => {
      if (e.target.closest("#ibMenu")) return;
      e.preventDefault(); menu(false); S.usedAt = Date.now();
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
      if (e.target.closest("#ibMenu")) return;
      e.preventDefault(); S.usedAt = Date.now();
      if (e.ctrlKey) { if (Date.now() - (S.zoomT || 0) > 120) { S.zoomT = Date.now(); setZoom(zoomOf() + (e.deltaY < 0 ? .1 : -.1)); } return; }
      const k = e.deltaMode === 1 ? 40 : e.deltaMode === 2 ? S.h : 1;
      mouse("mouseWheel", e, { button: "none", deltaX: e.deltaX * k, deltaY: e.deltaY * k });
    }, { passive: false });
    view.addEventListener("contextmenu", (e) => { e.preventDefault(); if (!e.target.closest("#ibMenu")) rightMenu(e); });
    view.addEventListener("dblclick", (e) => e.preventDefault());

    key.addEventListener("keydown", (e) => {
      e.stopPropagation(); S.usedAt = Date.now();
      if (e.isComposing || e.keyCode === 229) return;            // typing with an input method (Chinese, Hindi...)
      const ctrl = e.ctrlKey || e.metaKey, k = e.key.toLowerCase();
      if (ctrl && k === "v") return;                             // the paste event below sends the text
      if (ctrl && (k === "c" || k === "x")) setTimeout(copySelection, 80);
      if (ctrl && ["=", "+", "-", "0"].includes(k)) { e.preventDefault(); setZoom(k === "0" ? 0 : zoomOf() + (k === "-" ? -.1 : .1)); return; }
      if (ctrl && k === "t") { e.preventDefault(); newTab(); return; }
      if (e.key === "Escape" && S.max && !document.fullscreenElement) { e.preventDefault(); maximize(false); return; }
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
    m.style.right = "auto";
    m.style.left = Math.max(0, Math.min(e.clientX - r.left, r.width - 230)) + "px";
    m.style.top = Math.max(0, Math.min(e.clientY - r.top, r.height - items.length * 34 - 10)) + "px";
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
  /** The ⋯ button. */
  function moreMenu() {
    const m = $("#ibMenu");
    if (!m.classList.contains("hidden")) return menu(false);
    const items = [["zin", "＋ " + t("Bigger")], ["zout", "－ " + t("Smaller: see more of the page")], ["z0", t("Normal size")],
      ["pdf", "📄 " + t("Save this page as PDF")], ["png", "🖼 " + t("Save this page as a picture")], ["window", "🗗 " + t("Open in its own window")], ["repair", "🛠 " + t("Repair this site")]];
    m.innerHTML = items.map(([k, l]) => `<button data-m="${k}">${esc(l)}</button>`).join("");
    m.style.left = "auto"; m.style.right = "8px"; m.style.top = "6px";
    menu(true);
    m.onclick = async (ev) => {
      const b = ev.target.closest("[data-m]"); if (!b) return;
      const a = b.dataset.m;
      if (a === "zin") return setZoom(zoomOf() + .1);
      if (a === "zout") return setZoom(zoomOf() - .1);
      if (a === "z0") return setZoom(0);
      if (a === "window") { menu(false); return ownWindow(); }
      if (a === "repair") { if (confirmInline(t("Repair {name}? It forgets what the site saved here, so you sign in again.", { name: S.name }))) { menu(false); repair(false); } return; }
      menu(false); toast(t("Saving the page..."));
      try { await api("accounts/savepage", { target: S.cur, kind: a }); toast(t("Saved in the “Rit Accounts” folder of your download folder."), "ok"); }
      catch (x) { toast(t(x.message), "bad"); }
      fit(true);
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
    if (S.max && S.site === site) maximize(false);
    for (const p of S.popups[site] || []) if (S.br) S.br.fire("Target.closeTarget", { targetId: p });
    delete S.pages[site]; delete S.popups[site]; delete S.news[site]; delete S.left[site];
    if (S.site === site) { if (S.page) S.page.close(); S.page = null; S.site = ""; S.cur = ""; }
    await api("accounts/closeview", { site }).catch(() => {});
  }

  return {
    build, show, hide, closeSite, fit, maximize, refreshAll, address,
    badge: (site) => S.news[site] || 0,
    signedIn(on) { S.signedIn = on; },
    onNews(fn) { S.onNews = fn; },
    isOpen: (site) => !!S.pages[site],
    current: () => S.site,
    onState(fn) { S.onState = fn; },
  };
})();
