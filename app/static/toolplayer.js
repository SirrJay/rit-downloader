/* Rit Downloader - the player inside Tools.
   Plays the results right where they were made (play, pause, back, forward, repeat, section repeat, speed), compares a
   result with its original, and mixes the separated parts of a song: every part has its own volume, mute and solo,
   all in perfect time, and the mix can be saved. */
"use strict";
const ToolPlayer = (() => {
  const LS = (k, d) => { try { return JSON.parse(localStorage.getItem("rit.tp." + k)) ?? d; } catch { return d; } };
  const SS = (k, v) => localStorage.setItem("rit.tp." + k, JSON.stringify(v));
  const X = { list: [], i: -1, title: "", src: "", mode: "", repeat: LS("repeat", "off"), vol: LS("vol", 1), speed: 1, token: 0,
              pipe: false, base: 0, dur: 0, orig: false, a: null, b: null, folder: "", drag: false };
  const M = { ctx: null, parts: [], from: 0, at: 0, on: false, dur: 0, raf: 0 };        // the mixer
  const el = () => $("#tpMedia");
  const streamUrl = (p, at) => "/api/play/stream?path=" + encodeURIComponent(p) + (at != null ? "&t=" + at.toFixed(1) : "");
  const mixing = () => X.mode === "mix";
  const path = () => (X.orig ? X.src : (X.list[X.i] || {}).path);

  // ------------------------------------------------------------------ one clock for both ways of playing
  const now = () => mixing() ? (M.on ? Math.min(M.dur, M.at + M.ctx.currentTime - M.from) : M.at) : X.base + (el().currentTime || 0);
  const total = () => mixing() ? M.dur : (!X.pipe && isFinite(el().duration) && el().duration) || X.dur || 0;
  const playing = () => mixing() ? M.on : !el().paused && !el().ended;
  function play() {
    if (typeof Player !== "undefined") Player.pause();                 // never two sounds at once
    if (mixing()) mixPlay(now() >= M.dur - 0.05 ? 0 : now()); else el().play().catch(() => {});
    render();
  }
  function pause() { if (mixing()) mixStop(); else el().pause(); render(); }
  const toggle = () => (playing() ? pause() : play());
  function seek(s) {
    const d = total(); s = Math.max(0, d ? Math.min(d - 0.05, s) : s);
    if (mixing()) { const on = M.on; mixStop(); M.at = s; if (on) mixPlay(s); }
    else if (X.pipe) { const on = !el().paused; X.base = s; el().src = streamUrl(path(), s); el().playbackRate = X.speed; if (on) el().play().catch(() => {}); }
    else el().currentTime = s;
    tick();
  }
  function ended() {
    if (X.repeat === "one" || (X.repeat === "all" && (mixing() || X.list.length < 2))) { seek(0); return play(); }
    if (!mixing() && !X.orig && X.i < X.list.length - 1) return load(X.i + 1, 0, true);
    if (!mixing() && !X.orig && X.repeat === "all") return load(0, 0, true);
    if (mixing()) { mixStop(); M.at = 0; }
    render(); tick();
  }

  // ------------------------------------------------------------------ open results
  /** list: [{path, name}], start: which one; src: the original it was made from; mixable: parts of one song */
  function open(list, start, o = {}) {
    mixStop(); M.parts = []; M.dur = 0; M.at = 0;
    Object.assign(X, { list, i: -1, title: o.title || "", src: o.src || "", compare: !!o.compare, mixable: !!o.mixable && list.length > 1, orig: false, mode: "one" });
    $("#tpBox").classList.remove("hidden");
    if (o.mix) return mixOpen();
    return load(start, 0, true);
  }
  async function load(i, at = 0, auto = true) {
    const token = ++X.token, v = el();
    if (mixing()) mixStop();
    if (typeof Player !== "undefined" && auto) Player.pause();
    X.mode = "one"; X.i = i; X.a = X.b = null;
    v.pause(); v.removeAttribute("src"); v.load();
    X.base = 0; X.dur = 0;
    render(); wave(path());
    let info;
    try { info = await api("play/info?path=" + encodeURIComponent(path())); }
    catch { if (token === X.token) toast(t("This file could not be played. It may have been moved or deleted."), "bad"); return; }
    if (token !== X.token) return;
    X.pipe = info.mode !== "direct"; X.dur = info.duration || 0; X.base = X.pipe ? at : 0;
    v.classList.toggle("hidden", info.type !== "video");
    v.src = streamUrl(path(), X.pipe ? at : null);
    v.volume = X.vol; v.playbackRate = X.speed;
    if (!X.pipe && at) v.onloadedmetadata = () => { v.onloadedmetadata = null; v.currentTime = at; };
    if (auto) v.play().catch(() => {});
    render();
  }
  function wave(p) {
    const box = $("#tpShape");
    box.style.webkitMaskImage = box.style.maskImage = `url("/api/play/wave?path=${encodeURIComponent(p)}")`;
  }
  /** Same moment, original or result: hear exactly what the tool changed. */
  function compare() {
    const share = total() ? now() / total() : 0, on = playing(), was = total();
    X.orig = !X.orig;
    load(X.i, 0, on).then(() => {
      const go = () => { const d = total() || was; if (share) seek(share * d); };
      if (total()) go(); else el().addEventListener("loadedmetadata", go, { once: true });
    });
  }
  function step(n) {
    if (now() > 4 && n < 0) return seek(0);
    const j = X.i + n; if (j >= 0 && j < X.list.length) load(j, 0, true); else if (n < 0) seek(0);
  }

  // ------------------------------------------------------------------ the mixer
  async function mixOpen() {
    const token = ++X.token, list = X.list;
    el().pause(); X.mode = "mix"; X.orig = false; X.a = X.b = null;
    el().classList.add("hidden");
    render();
    if (M.parts.length) { wave(X.src || list[0].path); return play(); }
    $("#tpMix").innerHTML = `<p class="muted small">${esc(t("Loading the parts..."))}</p>`;
    try {
      const info = await api("play/info?path=" + encodeURIComponent(list[0].path));
      const room = (navigator.deviceMemory || 8) >= 8 ? 3000 : 1200;        // seconds of sound this computer can hold at once
      if ((info.duration || 0) * list.length > room) throw new Error(t("This song is too long for the mixer. Play its parts one by one."));
      M.ctx = M.ctx || new AudioContext({ latencyHint: "playback" });
      const parts = [];
      for (const p of list) {
        const r = await fetch(streamUrl(p.path)); if (!r.ok) throw new Error(t("This file could not be played. It may have been moved or deleted."));
        parts.push({ ...p, buf: await M.ctx.decodeAudioData(await r.arrayBuffer()), vol: 1, mute: false, solo: false, gain: M.ctx.createGain() });
        if (token !== X.token) return;
      }
      M.out = M.out || M.ctx.createGain(); M.out.connect(M.ctx.destination);
      parts.forEach((p) => p.gain.connect(M.out));
      M.parts = parts; M.dur = Math.max(...parts.map((p) => p.buf.duration)); M.at = 0;
    } catch (e) {
      if (token !== X.token) return;
      toast(e.message, "bad"); return load(Math.max(0, X.i), 0, false);
    }
    wave(X.src || list[0].path); renderMix(); play();
  }
  const level = (p) => (p.mute || (M.parts.some((q) => q.solo) && !p.solo) ? 0 : p.vol);
  function levels() {
    M.parts.forEach((p) => p.gain.gain.setTargetAtTime(level(p), M.ctx.currentTime, 0.015));
    if (M.out) M.out.gain.setTargetAtTime(X.vol, M.ctx.currentTime, 0.015);
  }
  async function mixPlay(at) {
    if (!M.parts.length) return;
    await M.ctx.resume();
    mixStop();
    M.from = M.ctx.currentTime + 0.06; M.at = at; M.on = true;         // every part starts on the same sample
    for (const p of M.parts) {
      p.node = M.ctx.createBufferSource(); p.node.buffer = p.buf; p.node.connect(p.gain);
      if (at < p.buf.duration) p.node.start(M.from, at);
    }
    levels(); render();
    const beat = () => { if (!M.on) return; if (now() >= M.dur - 0.01) return ended(); tick(); M.raf = requestAnimationFrame(beat); };
    cancelAnimationFrame(M.raf); M.raf = requestAnimationFrame(beat);
  }
  function mixStop() {
    if (M.on) M.at = Math.max(0, now());
    M.on = false; cancelAnimationFrame(M.raf);
    M.parts.forEach((p) => { if (p.node) { try { p.node.stop(); } catch { /* not started */ } p.node.disconnect(); p.node = null; } });
  }
  function renderMix() {
    $("#tpMix").innerHTML = `<div class="tp-presets">
        <button class="btn sm" data-mx="all">${esc(t("Everything"))}</button>
        ${M.parts.some((p) => p.voice) ? `<button class="btn sm" data-mx="karaoke">${esc(t("Without the voice"))}</button><button class="btn sm" data-mx="voice">${esc(t("Voice only"))}</button>` : ""}
        <span class="lp-space"></span><button class="btn sm primary" data-mx="save">💾 ${esc(t("Save this mix"))}</button></div>`
      + M.parts.map((p, i) => `<div class="tp-row${level(p) ? "" : " off"}"><b>${esc(p.name)}</b>
        <button class="btn sm${p.mute ? " on" : ""}" data-mm="${i}" title="${esc(t("Silence this part"))}">${esc(t("Mute"))}</button>
        <button class="btn sm${p.solo ? " on" : ""}" data-ms="${i}" title="${esc(t("Hear only this part"))}">${esc(t("Solo"))}</button>
        <input type="range" min="0" max="150" value="${Math.round(p.vol * 100)}" data-mv="${i}" title="${esc(t("Volume"))}"><span class="small" data-mvt>${Math.round(p.vol * 100)}%</span></div>`).join("");
  }
  async function mixAct(a) {
    const P = M.parts;
    if (a === "save") {
      const gains = P.map((p) => +(level(p)).toFixed(3));
      if (!gains.some((g) => g > 0)) return toast(t("Every part is silent. Turn at least one up."), "bad");
      const fmt = fileExt(P[0].path);
      await api("tools/add", { kind: "mix", files: P.map((p) => p.path), opts: { gains, fmt: ["flac", "wav", "mp3", "m4a"].includes(fmt) ? fmt : "flac" } });
      toast(t("Saving your mix. It appears in the results below."), "ok");
      return document.dispatchEvent(new CustomEvent("toolschanged"));
    }
    P.forEach((p) => { p.solo = false; p.vol = a === "all" ? 1 : p.vol; p.mute = a === "karaoke" ? p.voice : a === "voice" ? !p.voice : false; });
    levels(); renderMix();
  }

  // ------------------------------------------------------------------ drawing
  const REP = { off: "↻", all: "🔁", one: "🔂" };
  function render() {
    const box = $("#tpBox"); if (box.classList.contains("hidden")) return;
    const it = X.list[X.i];
    $("#tpTitle").textContent = X.title;
    $("#tpNow").textContent = mixing() ? t("Mixer") : X.orig ? t("Original") : it ? it.name : "";
    $("#tpParts").innerHTML = (X.list.length > 1 ? X.list.map((p, i) => `<button class="btn sm${!mixing() && !X.orig && i === X.i ? " on" : ""}" data-tpi="${i}">${esc(p.name)}</button>`).join("") : "")
      + (X.mixable ? `<button class="btn sm${mixing() ? " on" : ""}" data-tpmix>🎛 ${esc(t("Mixer"))}</button>` : "");
    $("#tpPlay").textContent = playing() ? "⏸" : "▶";
    $("#tpPlay").title = playing() ? t("Pause") : t("Play");
    $("#tpRep").textContent = REP[X.repeat]; $("#tpRep").classList.toggle("on", X.repeat !== "off");
    $("#tpRep").title = { off: t("Repeat: off"), all: t("Repeat: all"), one: t("Repeat: this one") }[X.repeat];
    $("#tpAB").textContent = X.a == null ? "A-B" : X.b == null ? "A-…" : `${fmtDur(X.a)}-${fmtDur(X.b)}`;
    $("#tpAB").classList.toggle("on", X.a != null);
    $("#tpCmp").classList.toggle("hidden", !X.compare || mixing());
    $("#tpCmp").textContent = X.orig ? t("Hear the result") : t("Hear the original"); $("#tpCmp").classList.toggle("on", X.orig);
    $("#tpSpeed").classList.toggle("hidden", mixing()); $("#tpSpeed").value = String(X.speed);
    $("#tpVol").value = X.vol;
    $("#tpMix").classList.toggle("hidden", !mixing());
    $$("#tpBox [data-tp=prev], #tpBox [data-tp=next]").forEach((b) => b.classList.toggle("hidden", mixing() || X.list.length < 2));
    $("#tpFull").classList.toggle("hidden", mixing() || X.orig);
  }
  function tick() {
    const d = total(), c = now();
    if (X.b != null && c >= X.b && playing()) return seek(X.a);
    $("#tpTime").textContent = `${fmtDur(Math.floor(c))} / ${fmtDur(d) || "0:00"}`;
    if (!X.drag) $("#tpPos").value = d ? 1000 * c / d : 0;
    $("#tpWave").style.setProperty("--p", (d ? 100 * c / d : 0) + "%");
  }
  function close() {
    X.token++; mixStop(); M.parts = [];
    const v = el(); v.pause(); v.removeAttribute("src"); v.load();
    $("#tpBox").classList.add("hidden"); X.i = -1; X.list = []; X.mode = "";
  }

  // ------------------------------------------------------------------ events
  const v = el();
  v.addEventListener("timeupdate", () => { if (!mixing()) tick(); });
  ["play", "pause", "loadedmetadata"].forEach((n) => v.addEventListener(n, () => { render(); tick(); }));
  v.addEventListener("ended", () => { if (!mixing()) ended(); });
  v.addEventListener("click", toggle);
  $("#tpPos").addEventListener("input", (e) => { X.drag = true; $("#tpTime").textContent = `${fmtDur(total() * e.target.value / 1000)} / ${fmtDur(total())}`; $("#tpWave").style.setProperty("--p", e.target.value / 10 + "%"); });
  $("#tpPos").addEventListener("change", (e) => { X.drag = false; seek(total() * e.target.value / 1000); });
  $("#tpVol").addEventListener("input", (e) => { X.vol = +e.target.value; SS("vol", X.vol); el().volume = X.vol; if (M.parts.length) levels(); });
  $("#tpSpeed").addEventListener("change", (e) => { X.speed = +e.target.value; el().playbackRate = X.speed; });
  $("#tpBox").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.tpi != null) return load(+b.dataset.tpi, 0, true);
    if (b.dataset.tpmix != null) return mixing() ? toggle() : mixOpen();
    if (b.dataset.mm != null || b.dataset.ms != null) {
      const p = M.parts[b.dataset.mm ?? b.dataset.ms]; const k = b.dataset.mm != null ? "mute" : "solo";
      p[k] = !p[k]; levels(); return renderMix();
    }
    if (b.dataset.mx) return mixAct(b.dataset.mx).catch((x) => toast(t(x.message), "bad"));
    ({ play: toggle, back: () => seek(now() - 10), fwd: () => seek(now() + 10), prev: () => step(-1), next: () => step(1), close, compare,
       stop: () => { pause(); seek(0); render(); },
       repeat: () => { X.repeat = { off: "all", all: "one", one: "off" }[X.repeat]; SS("repeat", X.repeat); render(); },
       ab: () => { if (X.a == null) X.a = now(); else if (X.b == null && now() > X.a + 0.5) { X.b = now(); seek(X.a); } else X.a = X.b = null; render(); },
       full: () => { const p = path(); close(); playFile(p); } }[b.dataset.tp] || (() => {}))();
  });
  $("#tpMix").addEventListener("input", (e) => {
    const i = e.target.dataset.mv; if (i == null) return;
    M.parts[i].vol = e.target.value / 100; e.target.parentElement.querySelector("[data-mvt]").textContent = e.target.value + "%"; levels();
  });
  // the usual keys work on this player while Tools is open (before the main player sees them)
  document.addEventListener("keydown", (e) => {
    if (X.i < 0 && !mixing()) return;
    if (!$("#view-tools").classList.contains("on") || e.ctrlKey || e.metaKey || e.altKey || !$("#authScreen").classList.contains("hidden")) return;
    if (e.target.closest("input:not([type=range]), textarea, select, [contenteditable]")) return;
    const act = { " ": toggle, k: toggle, ArrowLeft: () => seek(now() - 10), ArrowRight: () => seek(now() + 10), r: () => $("#tpRep").click() }[e.key];
    if (act) { e.preventDefault(); e.stopImmediatePropagation(); act(); }
  }, true);
  document.addEventListener("langchange", () => { render(); if (mixing() && M.parts.length) renderMix(); });

  return { open, close, pause, active: () => X.i >= 0 || mixing() };
})();
