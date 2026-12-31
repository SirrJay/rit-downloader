/* Rit Downloader - built-in media player.
   Plays downloaded files (every format: unsupported ones are converted on the fly by the app) and online
   videos straight from search results (streamed, no download needed). One <video> element plays both audio
   and video; it keeps playing while you use the rest of the app (mini-player at the bottom). */
"use strict";
const Player = (() => {
  const LS = (k, d) => { try { const v = JSON.parse(localStorage.getItem("rit.pl." + k)); return v ?? d; } catch { return d; } };
  const SS = (k, v) => localStorage.setItem("rit.pl." + k, JSON.stringify(v));
  const P = {
    items: [], byKey: new Map(), remote: LS("remote", {}), queue: LS("queue", []), index: LS("index", -1),
    speed: LS("speed", 1), volume: LS("volume", 1), muted: false, shuffle: LS("shuffle", false), repeat: LS("repeat", "off"),
    pos: LS("pos", {}), dur: LS("dur", {}), done: LS("done", {}), sleepAt: null, sleepEnd: false, side: "queue", loaded: false,
    mode: "direct", base: 0, src: null, token: 0, lastKey: null, quality: LS("quality", 0), info: null,
    fixes: 0, fixedAt: 0, abA: null, abB: null, prog: { t: -1, at: 0 }, preloaded: null,
    sel: new Set(), selMode: false, loadedKey: null, startedAt: 0, resumeAt: 0, sound: LS("sound", ""),
  };
  const v = () => (YT.on ? YT.face : $("#plVideo"));
  // ------------------------------------------------------------------ YouTube's own player, when YouTube refuses the direct way
  // It sits in the same place and obeys the same buttons: "face" answers like a <video> element. Only messages are exchanged with
  // it, no code from YouTube runs in this page.
  const YT = {
    HOST: "https://www.youtube-nocookie.com", on: false, f: null, t: 0, at: 0, d: 0, rate: 1, state: -1, timer: 0, seen: false,
    cmd(func, ...args) { if (YT.f && YT.f.contentWindow) YT.f.contentWindow.postMessage(JSON.stringify({ event: "command", id: 1, func, args }), YT.HOST); },
    face: {
      get currentTime() { const x = YT.t + (YT.state === 1 ? (Date.now() - YT.at) / 1000 * YT.rate : 0); return YT.d ? Math.min(YT.d, x) : x; },
      set currentTime(x) { YT.t = x; YT.at = Date.now(); YT.cmd("seekTo", x, true); },
      get duration() { return YT.d || NaN; }, get paused() { return YT.state !== 1 && YT.state !== 3; }, get ended() { return YT.state === 0; },
      get playbackRate() { return YT.rate; }, set playbackRate(x) { YT.rate = x; YT.cmd("setPlaybackRate", x); },
      set volume(x) { YT.cmd("setVolume", Math.round(x * 100)); }, set muted(x) { YT.cmd(x ? "mute" : "unMute"); },
      videoWidth: 0, play() { YT.cmd("playVideo"); return Promise.resolve(); }, pause() { YT.cmd("pauseVideo"); },
      removeAttribute() {}, load() {}, getAttribute() { return ""; },
    },
    close() {
      clearInterval(YT.timer); if (YT.f) YT.f.remove();
      Object.assign(YT, { on: false, f: null, t: 0, d: 0, state: -1, seen: false });
      note("");
    },
    id(it) {
      const m = /(?:[?&]v=|youtu\.be\/|\/(?:shorts|live|embed)\/)([\w-]{11})/.exec(it.url || "");
      return /^https?:\/\/([\w-]+\.)*(youtube\.com|youtu\.be)\//.test(it.url || "") ? (m ? m[1] : "") : "";
    },
    open(it, autoplay, at, code) {
      const key = cur(), id = YT.id(it), f = document.createElement("iframe");
      const el = $("#plVideo"); el.onloadedmetadata = null; el.pause(); el.removeAttribute("src"); el.load();
      Object.assign(YT, { on: true, f, t: at || 0, at: Date.now(), d: it.duration || 0, rate: P.speed, state: -1, seen: false });
      P.mode = "direct"; P.base = 0; P.src = null; P.loadedKey = key; P.info = { remote: true, tube: true };
      f.className = "pl-yt"; f.title = "YouTube"; f.allow = "autoplay; fullscreen; encrypted-media; picture-in-picture";
      f.referrerPolicy = "strict-origin-when-cross-origin";
      f.src = `${YT.HOST}/embed/${id}?enablejsapi=1&playsinline=1&rel=0&autoplay=${autoplay ? 1 : 0}&start=${Math.floor(at || 0)}&origin=${encodeURIComponent(location.origin)}`;
      $("#plScreen").appendChild(f);
      f.onload = () => {
        let n = 0; clearInterval(YT.timer);
        YT.timer = setInterval(() => {
          if (YT.f !== f || YT.seen) return clearInterval(YT.timer);
          f.contentWindow.postMessage(JSON.stringify({ event: "listening", id: 1, channel: "widget" }), YT.HOST);
          if (++n > 60) { clearInterval(YT.timer); note(t("YouTube's player did not open. Check the internet connection."), "tube"); }
        }, 250);
      };
      if (autoplay) setTimeout(() => { if (YT.f === f && YT.state !== 1 && YT.state !== 2 && YT.state !== 0) note(t("If the video does not start here, watch it in the YouTube tab, or sign in to YouTube."), "robot"); }, 15000);
      setLoading(false);
      $("#plStage").classList.add("is-video");
      note(code === "bot" || code === "ratelimit" ? t("YouTube asks this connection for a robot check, so the video plays in YouTube's own player. Signing in to YouTube usually ends this.") : t("This video plays in YouTube's own player."), code === "bot" || code === "ratelimit" ? "robot" : "");
      renderNow(); renderList(); mediaSession(it); renderBadge(); renderResume(); tick();
    },
    hear(e) {
      if (!YT.on || e.origin !== YT.HOST || !YT.f || e.source !== YT.f.contentWindow) return;
      let m; try { m = JSON.parse(e.data); } catch { return; }
      if (!YT.seen) { YT.seen = true; YT.cmd("setPlaybackRate", P.speed); YT.cmd("setVolume", Math.round(P.volume * 100)); if (P.muted) YT.cmd("mute"); }
      if (m.event === "onError") {
        const own = [101, 150].includes(+m.info);
        return note(own ? t("The owner of this video only allows it on YouTube itself.") : t("YouTube's player could not play this video."), "tube");
      }
      const i = m.info; if (!i || typeof i !== "object") return;
      if (typeof i.currentTime === "number") { YT.t = i.currentTime; YT.at = Date.now(); }
      if (i.duration) { YT.d = i.duration; const it = item(cur()); it.duration = i.duration; P.dur[cur()] = i.duration; }
      if (typeof i.playerState === "number" && i.playerState !== YT.state) {
        const was = YT.state; YT.state = i.playerState; YT.at = Date.now();
        renderNow(); renderList();
        if (YT.state === 1 && was !== 2) { SS("dur", P.dur); if (typeof ToolPlayer !== "undefined") ToolPlayer.pause(); }
        if (YT.state === 0) return onEnded();
      }
      tick();
    },
  };
  window.addEventListener("message", (e) => YT.hear(e));
  /** A line under the picture. kind: robot = sign in or try again, tube = watch it on YouTube */
  function note(text, kind) {
    const n = $("#plNote"); n.classList.toggle("hidden", !text); if (!text) { n.innerHTML = ""; return; }
    n.innerHTML = `<span>${esc(text)}</span>${kind === "robot" ? `<button class="btn sm primary" data-pn="sign">${esc(t("Sign in to YouTube"))}</button>` : ""}
      ${kind ? `<button class="btn sm" data-pn="tube">${esc(t("Watch in the YouTube tab"))}</button><button class="btn sm" data-pn="again">${esc(t("Try again"))}</button>` : ""}
      <button class="btn ghost icon sm" data-pn="x" title="${esc(t("Close"))}">✕</button>`;
  }
  const cur = () => P.queue[P.index];
  const isRemote = (k) => String(k || "").startsWith("remote:");
  const item = (k) => P.byKey.get(k) || P.remote[k] || { key: k, path: k, title: String(k).split(/[\\/]/).pop(), channel: "",
    type: /\.(mp4|webm|mkv|mov|m4v|avi|wmv|flv|ts|3gp|mpg|mpeg)$/i.test(k) ? "video" : "audio" };
  const now = () => P.base + (v().currentTime || 0);
  const total = () => {
    const k = cur(), it = k ? item(k) : null, known = (it && it.duration) || P.dur[k] || 0;
    return P.mode === "pipe" ? known : ((isFinite(v().duration) && v().duration) || known);
  };

  async function load(force) {
    if (P.loaded && !force) return;
    try {
      const { items } = await api("player/items");
      const old = P.byKey;   // keep what the player already learned (length, type) about each file
      P.items = items.map((x) => ({ ...x, ...(old.get(x.path) ? { duration: old.get(x.path).duration, type: old.get(x.path).type } : {}), key: x.path }));
      P.byKey = new Map(P.items.map((x) => [x.key, x]));
      P.loaded = true;
      P.queue = P.queue.filter((k) => P.byKey.has(k) || P.remote[k]);
      if (P.index >= P.queue.length) P.index = P.queue.length - 1;
      fillChannels(); renderList(); renderNow();
    } catch { /* locked or restarting */ }
  }

  // ------------------------------------------------------------------ queue + playing
  function setQueue(keys, start = 0, opts = {}) {
    if (!keys.length) return;
    P.queue = keys.slice(); P.index = Math.max(0, Math.min(start, keys.length - 1));
    if (P.shuffle && !opts.keepOrder) {
      const first = P.queue[P.index]; const rest = P.queue.filter((_, i) => i !== P.index);
      for (let i = rest.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [rest[i], rest[j]] = [rest[j], rest[i]]; }
      P.queue = [first, ...rest]; P.index = 0;
    }
    save(); open(true);
    if (!opts.background) showView("player");
  }
  async function open(autoplay, startAt = null, fresh = false, retry = false) {
    if (YT.on) YT.close();
    note("");
    const key = cur(), el = v(), token = ++P.token;
    if (P.lastKey !== key) { P.fixes = 0; P.preloaded = null; P.abA = P.abB = null; renderAB(); }
    if (P.loadedKey !== key) {        // a new choice starts clean: the one before must not leave its position on it
      el.onloadedmetadata = null; el.pause(); el.removeAttribute("src"); el.load(); P.src = null; P.base = 0; P.mode = "direct";
      P.loadedKey = null;
      const was = P.pos[key] || 0;
      P.resumeAt = was > 20 ? was : 0;
    }
    P.lastKey = key; P.info = null; P.prog = { t: -1, at: Date.now() };
    if (!key) { el.removeAttribute("src"); el.load(); P.loadedKey = null; P.resumeAt = 0; renderNow(); renderResume(); return; }
    const it = item(key);
    setLoading(true);
    $("#plStage").classList.toggle("is-video", it.type === "video");
    renderNow();
    let srcFor;
    try {
      if (isRemote(key)) {
        const s = await api("stream/open", { url: it.url, audio: !!it.audioOnly, quality: P.quality || undefined, fresh, retry });
        if (token !== P.token) return;
        Object.assign(it, { type: s.type, duration: s.duration || it.duration, title: it.title || s.title,
          thumb: it.thumb || s.thumb, channel: it.channel || s.channel, vid: it.vid || s.vid });
        P.remote[key] = it; SS("remote", P.remote);
        if (s.duration) { P.dur[key] = s.duration; SS("dur", P.dur); }
        P.mode = s.kind === "proxy" ? "direct" : "pipe";
        P.info = { remote: true, height: s.height, heights: s.heights || [], audio: s.type === "audio" };
        srcFor = (tt) => `/api/stream/${s.id}` + (P.mode === "pipe" ? `?t=${tt.toFixed(1)}` : "");
      } else {
        const info = await api("play/info?path=" + encodeURIComponent(key));
        if (token !== P.token) return;
        Object.assign(it, { type: info.type, duration: info.duration || it.duration });
        if (info.duration) { P.dur[key] = info.duration; SS("dur", P.dur); }
        P.mode = info.mode === "direct" ? "direct" : "pipe";
        P.info = { mode: info.mode, encoder: info.encoder, height: info.height, vcodec: info.vcodec };
        const base = "/api/play/stream?path=" + encodeURIComponent(key);
        srcFor = (tt) => base + (P.mode === "pipe" ? `&t=${tt.toFixed(1)}` : "");
      }
    } catch (e) {
      if (token !== P.token) return;
      setLoading(false);
      const code = (e.data && e.data.code) || "";
      if (isRemote(key) && YT.id(it) && !["private", "members", "age", "upcoming", "geo", "network"].includes(code)) return YT.open(it, autoplay, startAt, code);
      renderNow(); renderBadge();
      toast((e.message && t(e.message)) || t("This file could not be played. It may have been moved or deleted."), "bad");
      return;
    }
    P.src = srcFor; P.loadedKey = key; P.startedAt = Date.now();
    const d = it.duration || P.dur[key] || 0;
    // everything you choose starts from the beginning; "Continue from ..." is one click away
    const canResume = startAt != null && startAt > 0, resume = canResume ? startAt : 0;
    if (canResume) P.resumeAt = 0;
    P.base = P.mode === "pipe" && canResume ? resume : 0;
    el.src = srcFor(P.base);
    el.playbackRate = P.speed; el.volume = P.volume; el.muted = P.muted;
    el.onloadedmetadata = () => {
      if (token !== P.token) return;
      el.onloadedmetadata = null;
      if (P.mode === "direct" && canResume) el.currentTime = resume;
      if (P.mode === "direct" && el.duration && isFinite(el.duration)) { P.dur[key] = el.duration; SS("dur", P.dur); }
      else if (d) { P.dur[key] = d; SS("dur", P.dur); }
      el.playbackRate = P.speed;
      setLoading(false); tick();
    };
    if (autoplay) el.play().catch(() => {});
    $("#plStage").classList.toggle("is-video", it.type === "video");
    renderNow(); renderList(); mediaSession(it); renderBadge(); renderResume();
  }
  function renderResume() {
    const b = $("#plResume"), d = total(), at = P.resumeAt || 0;
    const on = cur() && at && (!d || at < d - 10) && now() < at - 5;
    b.classList.toggle("hidden", !on);
    if (on) b.textContent = "↪ " + t("Continue from {t}", { t: fmtDur(at) });
  }
  // ------------------------------------------------------------------ smooth playback: stall watchdog + self-repair
  function repair(reason) {
    const key = cur(); if (!key || !P.src) return;
    if (Date.now() - P.fixedAt > 60000) P.fixes = 0;      // played fine for a minute: start counting again
    P.fixes++; P.fixedAt = Date.now();
    const at = now();
    if (P.fixes > (isRemote(key) ? 3 : 4)) {
      setLoading(false);
      if (isRemote(key) && YT.id(item(key))) return YT.open(item(key), true, at, "");
      toast(t("This file could not be played. It may have been moved or deleted."), "bad");
      if (P.queue.length > 1) setTimeout(() => next(false), 1500);
      return;
    }
    if (P.fixes > 1) toast(t("Playback stalled - reconnecting..."));
    // online links expire, and a stuck converter is best restarted: reopen at the same moment
    open(true, at, isRemote(key) && P.fixes === 2);       // looked up again once only: every look-up counts for YouTube
  }
  setInterval(() => {
    const el = v(); if (!cur() || !P.src) return;
    if (el.paused || el.ended) { P.prog = { t: now(), at: Date.now() }; return; }
    const c = now();
    if (Math.abs(c - P.prog.t) > 0.25) { P.prog = { t: c, at: Date.now() }; return; }
    if (Date.now() - P.prog.at > 20000) { P.prog = { t: c, at: Date.now() }; repair("stall"); }
  }, 1000);
  function preloadNext() {
    const k = P.queue[P.index + 1];
    if (!k || !isRemote(k) || P.preloaded === k) return;
    P.preloaded = k;
    const it = item(k);
    api("stream/preload", { url: it.url, audio: !!it.audioOnly, quality: P.quality || undefined }).catch(() => {});
  }
  function renderBadge() {
    const b = $("#plBadge"), it = cur() ? item(cur()) : null, i = P.info;
    const qs = $("#plQuality"), lo = $("#plListen"), shot = $("#plShot");
    const remoteVideo = !!(it && it.remote && !it.audioOnly);
    qs.classList.toggle("hidden", !remoteVideo || YT.on);
    lo.classList.toggle("hidden", !(it && it.remote) || YT.on);
    $("#plSound").disabled = YT.on;
    if (it && it.remote) lo.textContent = it.audioOnly ? t("Watch video") : t("Listen only (saves data)");
    shot.classList.toggle("hidden", !(it && it.type === "video") || YT.on);
    if (remoteVideo) qs.value = String(P.quality || 0);
    if (!it || !i) { b.textContent = ""; b.className = "pl-badge hidden"; return; }
    let txt;
    if (i.tube) txt = t("YouTube's own player");
    else if (i.remote) txt = t("Streaming online") + (i.height && !i.audio ? ` · ${i.height}p` : "");
    else if (i.mode === "direct") txt = t("Original file");
    else if (i.mode === "remux") txt = t("Converted on the fly") + " · " + t("no quality loss");
    else txt = t("Converted on the fly") + (i.encoder && i.encoder !== "libx264" ? " · " + t("graphics card") : "");
    b.textContent = txt; b.className = "pl-badge";
  }
  function snapshot() {
    const el = v(); if (!el.videoWidth) return;
    const c = document.createElement("canvas"); c.width = el.videoWidth; c.height = el.videoHeight;
    c.getContext("2d").drawImage(el, 0, 0);
    c.toBlob((blob) => {
      if (!blob) return;
      const it = item(cur()), a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `${(it.title || "snapshot").replace(/[\\/:*?"<>|]+/g, " ").slice(0, 80)} ${fmtDur(now()).replace(/:/g, "-")}.png`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 4000);
      toast(t("Picture saved to your Downloads folder."), "ok");
    }, "image/png");
  }
  function abRepeat() {
    if (!cur()) return;
    if (P.abA == null) { P.abA = now(); toast(t("Section start set ({t}). Press A-B again at the end.", { t: fmtDur(P.abA) })); }
    else if (P.abB == null) {
      if (now() <= P.abA + 1) { P.abA = now(); return; }
      P.abB = now(); toast(t("Repeating {a} - {b}", { a: fmtDur(P.abA), b: fmtDur(P.abB) }), "ok"); seekTo(P.abA);
    } else { P.abA = P.abB = null; toast(t("Section repeat off")); }
    renderAB();
  }
  function renderAB() { const b = $("#plAB"); if (b) { b.classList.toggle("on", P.abA != null); b.textContent = P.abA == null ? "A-B" : P.abB == null ? "A-…" : `${fmtDur(P.abA)}-${fmtDur(P.abB)}`; } }
  function switchListen() {
    const key = cur(), it = key ? item(key) : null; if (!it || !it.remote) return;
    const at = now();
    const [nk] = addRemote([it], !it.audioOnly); SS("remote", P.remote);
    P.pos[nk] = at; P.queue[P.index] = nk; save();
    open(true, at);
  }
  function seekTo(target) {
    const el = v(); if (!cur() || (!P.src && !YT.on)) return;
    const d = total();
    target = Math.max(0, d ? Math.min(d - 0.5, target) : target);
    if (P.mode === "direct") { el.currentTime = target; return; }
    // converted or online stream: restart the stream at the new position
    const wasPlaying = !el.paused;
    P.base = target; setLoading(true);
    el.src = P.src(target); el.playbackRate = P.speed;
    if (wasPlaying) el.play().catch(() => {});
    tick();
  }
  // ------------------------------------------------------------------ sound: clear speech, bass, night, louder
  const FX = { ctx: null, src: null, nodes: [] };
  const SOUND = {        // [filter type, frequency, gain dB, Q], then compressor (threshold, ratio), then make-up volume
    voice: { eq: [["highpass", 90, 0, .7], ["peaking", 250, -3, 1], ["peaking", 2800, 5, .9], ["highshelf", 7000, 2, .7]], comp: [-26, 3], up: 1.35 },
    bass: { eq: [["lowshelf", 110, 7, .7], ["peaking", 60, 3, 1]], comp: [-12, 3], up: .9 },
    night: { eq: [["lowshelf", 120, -4, .7]], comp: [-38, 8], up: 1.7 },
    loud: { eq: [], comp: [-30, 6], up: 2.4 },
  };
  function sound() {
    const p = SOUND[P.sound];
    if (!FX.ctx) {
      if (!p) return;                      // nothing is added to the sound until it is asked for
      FX.ctx = new AudioContext({ latencyHint: "playback" });
      FX.src = FX.ctx.createMediaElementSource(v());
    }
    FX.src.disconnect(); FX.nodes.forEach((n) => n.disconnect()); FX.nodes = [];
    if (p) {
      for (const [type, f, g, q] of p.eq) { const n = FX.ctx.createBiquadFilter(); n.type = type; n.frequency.value = f; n.gain.value = g; n.Q.value = q; FX.nodes.push(n); }
      const c = FX.ctx.createDynamicsCompressor(); c.threshold.value = p.comp[0]; c.ratio.value = p.comp[1]; c.attack.value = .006; c.release.value = .2;
      const up = FX.ctx.createGain(); up.gain.value = p.up;
      const lim = FX.ctx.createDynamicsCompressor(); lim.threshold.value = -2; lim.ratio.value = 20; lim.knee.value = 0; lim.attack.value = .001; lim.release.value = .08;
      FX.nodes.push(c, up, lim);
    }
    [FX.src, ...FX.nodes].reduce((a, b) => (a.connect(b), b)).connect(FX.ctx.destination);
    FX.ctx.resume().catch(() => {});
  }
  function toggle() { const el = v(); if (!cur()) { if (P.queue.length) { P.index = 0; open(true); } return; }
    if (!P.src && !YT.on) { open(true); return; }          // it could not be opened before: try again
    el.paused ? el.play().catch(() => {}) : el.pause(); }
  function next(manual = true) {
    if (!P.queue.length) return;
    if (P.repeat === "one" && !manual) { seekTo(0); v().play().catch(() => {}); return; }
    if (P.index < P.queue.length - 1) P.index++;
    else if (P.repeat === "all") P.index = 0;
    else { v().pause(); renderNow(); return; }
    save(); open(true);
  }
  function prev() {
    if (now() > 4) { seekTo(0); return; }
    if (P.index > 0) { P.index--; save(); open(true); }
  }
  const seekBy = (s) => seekTo(now() + s);
  function stop() {
    if (YT.on) YT.close(); note("");
    const el = v(); el.pause(); el.removeAttribute("src"); el.load(); P.index = -1; P.loadedKey = null; P.resumeAt = 0; renderResume(); P.token++; P.src = null; P.info = null;
    save(); setLoading(false); renderNow(); renderBadge();
    api("player/stop", {}).catch(() => {});      // stop any converter still running
  }
  function setSpeed(x) { P.speed = +x; v().playbackRate = P.speed; SS("speed", P.speed); renderNow(); }
  function save() { SS("queue", P.queue); SS("index", P.index); }
  function setLoading(on) { $("#plLoading").classList.toggle("hidden", !on); }

  function addNext(keys) {
    if (!P.queue.length || P.index < 0) return setQueue(keys, 0, { background: true });
    P.queue.splice(P.index + 1, 0, ...keys.filter((k) => !P.queue.includes(k)));
    save(); renderList(); toast(t("Added to Up next"), "ok");
  }
  function removeAt(i) {
    if (i === P.index) { P.queue.splice(i, 1); if (P.index >= P.queue.length) P.index = P.queue.length - 1; save(); open(true); return; }
    P.queue.splice(i, 1); if (i < P.index) P.index--; save(); renderList();
  }
  function addRemote(entries, audio) {
    return entries.map((e) => {
      const key = "remote:" + (audio ? "a:" : "v:") + e.url;
      P.remote[key] = { key, url: e.url, title: e.title, thumb: e.thumb, channel: e.channel, duration: e.duration, vid: e.vid,
        type: audio ? "audio" : "video", audioOnly: !!audio, remote: true, date: e.date };
      return key;
    });
  }

  // ------------------------------------------------------------------ rendering
  function renderNow() {
    const key = cur(), it = key ? item(key) : null, el = v();
    $("#plEmpty").classList.toggle("hidden", !!it);
    $("#plTitle").textContent = it ? it.title : t("Nothing playing");
    const bits = it ? [it.channel, it.type === "audio" ? t("Audio") : t("Video"), it.remote ? t("Streaming online") : "", fmtDate(it.date)] : [];
    $("#plSub").textContent = it ? bits.filter(Boolean).join(" · ") : t("Choose something from your downloads.");
    const cover = $("#plCover");
    if (it && !YT.on && it.type === "audio" && it.thumb) { cover.src = it.thumb; cover.classList.remove("hidden"); } else cover.classList.add("hidden");
    $("#plArt").classList.toggle("hidden", !(it && !YT.on && it.type === "audio" && !it.thumb));
    $("#plDownload").classList.toggle("hidden", !it);
    const playing = it && !el.paused;
    $$(".pl-playbtn").forEach((b) => { b.innerHTML = playing ? ICON_PAUSE : ICON_PLAY; b.title = playing ? t("Pause") : t("Play"); });
    $("#plShuffle").classList.toggle("on", P.shuffle);
    $("#plRepeat").classList.toggle("on", P.repeat !== "off");
    $("#plRepeat").innerHTML = P.repeat === "one" ? ICON_REPEAT1 : ICON_REPEAT;
    $("#plRepeat").title = { off: t("Repeat: off"), all: t("Repeat: all"), one: t("Repeat: this one") }[P.repeat];
    $("#plSpeed").value = String(P.speed);
    $("#plVol").value = P.muted ? 0 : P.volume;
    $("#plPip").classList.toggle("hidden", !(it && it.type === "video" && document.pictureInPictureEnabled) || YT.on);
    const onPlayer = $("#view-player").classList.contains("on");
    $("#miniPlayer").classList.toggle("hidden", !it || onPlayer);
    if (it) {
      $("#mpTitle").textContent = it.title;
      $("#mpSub").textContent = [it.channel, it.remote ? t("Streaming online") : ""].filter(Boolean).join(" · ");
      const th = $("#mpThumb"); if (it.thumb) { th.src = it.thumb; th.classList.remove("hidden"); } else th.classList.add("hidden");
      $("#mpSpeed").textContent = P.speed + "×";
    }
    updateSleepLabel();
    if ("mediaSession" in navigator) navigator.mediaSession.playbackState = playing ? "playing" : "paused";
  }
  let seeking = false;
  function tick() {
    const el = v(), key = cur();
    if (!key || P.loadedKey !== key) return;          // still loading: this position belongs to the item before
    if (P.resumeAt && now() > P.resumeAt) { P.resumeAt = 0; renderResume(); }
    const d = total(), c = now();
    if (!seeking) $("#plSeek").value = d ? Math.round(1000 * c / d) : 0;
    $("#plCur").textContent = fmtDur(c); $("#plDur").textContent = d ? fmtDur(d) : "0:00";
    $("#mpBar").style.width = (d ? Math.min(100, 100 * c / d) : 0) + "%";
    $("#mpTime").textContent = `${fmtDur(c)} / ${d ? fmtDur(d) : "0:00"}`;
    if (d && Math.abs((P.pos[key] || 0) - c) > Math.min(4, d / 20)) {
      P.pos[key] = c > d - Math.min(15, d * 0.05) ? 0 : c; SS("pos", P.pos);
      const row = $(`#plList [data-key="${CSS.escape(key)}"] .pl-prog i`); if (row) row.style.width = (100 * c / d) + "%";
    }
    if ("mediaSession" in navigator && d && navigator.mediaSession.setPositionState) {
      try { navigator.mediaSession.setPositionState({ duration: d, playbackRate: el.playbackRate, position: Math.min(c, d) }); } catch { /* ignore */ }
    }
    // the next one is prepared after half a minute of real listening, not at once: every look-up counts for YouTube's robot check
    if (!YT.on && !el.paused && (Date.now() - P.startedAt > 30000 || (d && d - c < 25))) preloadNext();
    if (P.abB != null && c >= P.abB && !el.paused) seekTo(P.abA);
    if (P.sleepAt && Date.now() >= P.sleepAt) { el.pause(); P.sleepAt = null; $("#plSleep").value = "0"; toast(t("Sleep timer: playback stopped."), "ok"); }
    updateSleepLabel();
  }
  function updateSleepLabel() {
    const lbl = $("#plSleepLeft");
    if (P.sleepAt) lbl.textContent = fmtDur(Math.max(0, (P.sleepAt - Date.now()) / 1000));
    else lbl.textContent = P.sleepEnd ? t("end of this item") : "";
  }
  function filtered() {
    const q = ($("#plSearch").value || "").toLowerCase().trim();
    const ty = $("#plType").value, ch = $("#plChannel").value;
    return P.items.filter((x) => (!ty || x.type === ty) && (!ch || (x.channel || "") === ch)
      && (!q || (x.title + " " + x.channel).toLowerCase().includes(q)));
  }
  function fillChannels() {
    const sel = $("#plChannel"), keep = sel.value;
    const names = [...new Set(P.items.map((x) => x.channel || ""))].filter(Boolean).sort((a, b) => a.localeCompare(b));
    sel.innerHTML = `<option value="">${esc(t("All channels"))}</option>` + names.map((n) => `<option>${esc(n)}</option>`).join("");
    sel.value = names.includes(keep) ? keep : "";
  }
  function rowHtml(it, i, inQueue) {
    const key = it.key || it.path, on = key === cur();
    const d = P.dur[key] || it.duration, p = P.pos[key] || 0, done = P.done[key];
    const pct = done ? 100 : (d ? Math.min(100, 100 * p / d) : 0);
    const sym = it.type === "audio" ? "♪" : "▶";
    const pic = it.thumb ? `<img loading="lazy" src="${esc(it.thumb)}" alt="" referrerpolicy="no-referrer" onerror="this.replaceWith(Object.assign(document.createElement('span'),{className:'pl-ph',textContent:'${sym}'}))">`
      : `<span class="pl-ph">${sym}</span>`;
    const chk = P.selMode ? `<span class="pl-chk${P.sel.has(key) ? " on" : ""}">${ICON.check}</span>` : "";
    return `<div class="pl-row${on ? " on" : ""}${done ? " done" : ""}${P.selMode && P.sel.has(key) ? " picked" : ""}" data-key="${esc(key)}" data-i="${i}">
      ${chk}<div class="pl-pic">${pic}${on && !v().paused ? '<span class="eq"><i></i><i></i><i></i></span>' : ""}${it.remote ? '<span class="pl-live" title="' + esc(t("Streaming online")) + '">🌐</span>' : ""}</div>
      <div class="pl-txt"><div class="pl-t" title="${esc(it.title)}">${esc(it.title)}</div>
        <div class="pl-m">${esc(it.channel || "")}${it.channel ? " · " : ""}${it.type === "audio" ? esc(t("Audio")) : esc(t("Video"))}${d ? " · " + fmtDur(d) : ""}${done ? " · ✓ " + esc(t("Played")) : (p > 5 ? " · " + esc(t("{t} played", { t: fmtDur(p) })) : "")}</div>
        <div class="pl-prog"><i style="width:${pct}%"></i></div></div>
      <div class="pl-acts"><button class="btn ghost icon sm" data-pa="get" title="${esc(t("Download as audio or video"))}">⬇</button>${inQueue ? `<button class="btn ghost icon sm" data-pa="rm" title="${esc(t("Remove from Up next"))}">✕</button>` :
        `<button class="btn ghost icon sm" data-pa="next" title="${esc(t("Play next"))}">＋</button>`}</div></div>`;
  }
  function renderList() {
    const box = $("#plList"); if (!box) return;
    $$("#plSideTabs button").forEach((b) => b.classList.toggle("on", b.dataset.pl === P.side));
    $("#plFilters").classList.toggle("hidden", P.side !== "library");
    $("#plQueueTools").classList.toggle("hidden", P.side !== "queue");
    if (P.side === "queue") {
      box.innerHTML = P.queue.length ? P.queue.map((k, i) => rowHtml(item(k), i, true)).join("")
        : `<div class="pl-emptylist">${esc(t("Up next is empty. Open All media and click a file, or use Play in Downloads and Library."))}</div>`;
      $("#plQCount").textContent = P.queue.length ? t("{n} items", { n: P.queue.length }) : "";
    } else {
      const list = filtered();
      box.innerHTML = list.length ? list.map((it, i) => rowHtml(it, i, false)).join("")
        : `<div class="pl-emptylist">${esc(P.items.length ? t("Nothing matches.") : t("No audio or video downloaded yet."))}</div>`;
      $("#plLibCount").textContent = t("{n} items", { n: list.length });
    }
    renderSelBar();
  }
  // ------------------------------------------------------------------ choose several items, then download them
  const visibleKeys = () => (P.side === "queue" ? P.queue.slice() : filtered().map((x) => x.key));
  function renderSelBar() {
    const bar = $("#plSelBar"); if (!bar) return;
    bar.classList.toggle("hidden", !P.selMode);
    $("#plSelMode").classList.toggle("on", P.selMode);
    const keys = [...P.sel], remote = keys.filter(isRemote).length;
    $("#plSelCount").textContent = keys.length ? t("{n} selected", { n: keys.length }) + (remote ? " · " + t("{n} online", { n: remote }) : "") : t("Click items to select them");
    $("#plGetGo").disabled = !keys.length;
    const audio = $("#plGetMode").value === "audio";
    ["#plGetVq", "#plGetVc"].forEach((s) => $(s).classList.toggle("hidden", audio));
    ["#plGetAf", "#plGetAq"].forEach((s) => $(s).classList.toggle("hidden", !audio));
  }
  async function downloadSelected() {
    const keys = [...P.sel]; if (!keys.length) return;
    await getItems(keys, { audio: $("#plGetMode").value === "audio", vq: $("#plGetVq").value, vc: $("#plGetVc").value, af: $("#plGetAf").value, aq: $("#plGetAq").value });
    P.sel.clear(); renderList();
  }
  /** The ⬇ button: this item as audio or video, or a copy of the file in a folder of your choice. */
  function getMenu(key, anchor) {
    const it = item(key), ext = fileExt(it.path || "");
    $$(".ib-pop").forEach((x) => x.remove());
    const pop = document.createElement("div"); pop.className = "ib-pop card pl-get";
    const F = [["mp3", "MP3"], ["m4a", "M4A"], ["opus", "Opus"], ["flac", "FLAC"], ["wav", "WAV"]];
    pop.innerHTML = `<b>${esc(it.title)}</b>
      <div class="muted small">${esc(t("As audio"))}</div>
      <div class="row">${F.map(([k, n]) => `<button class="btn sm${k === "mp3" ? " primary" : ""}" data-g="a:${k}">${n}</button>`).join("")}</div>
      ${it.remote || it.vid || it.type === "video" ? `<div class="muted small">${esc(t("As video"))}</div><div class="row"><button class="btn sm" data-g="v:mp4">MP4</button><button class="btn sm" data-g="v:mkv">MKV</button></div>` : ""}
      <div class="row">${it.remote ? "" : `<button class="btn sm" data-g="copy">${esc(t("Save a copy of this file to..."))} (${esc(ext.toUpperCase())})</button>`}
        <button class="btn sm ghost" data-g="no">${esc(t("Close"))}</button></div>`;
    document.body.appendChild(pop);
    const r = anchor.getBoundingClientRect(), h = pop.offsetHeight, w = pop.offsetWidth;
    pop.style.top = Math.max(8, r.bottom + 6 + h > innerHeight ? r.top - h - 6 : r.bottom + 6) + "px";
    pop.style.left = Math.max(8, Math.min(innerWidth - w - 8, r.left - w / 2)) + "px";
    const off = (e) => { if (!pop.contains(e.target)) done(); };
    const done = () => { pop.remove(); document.removeEventListener("mousedown", off); };
    setTimeout(() => document.addEventListener("mousedown", off), 0);
    pop.onclick = async (e) => {
      const b = e.target.closest("[data-g]"); if (!b) return;
      const [a, f] = b.dataset.g.split(":"); done();
      try {
        if (a === "a") await getItems([key], { audio: true, af: f, aq: "0" });
        else if (a === "v") await getItems([key], { audio: false, vq: "best", vc: f });
        else if (a === "copy") {
          toast(t("A folder picker opened. It may be behind this window."));
          const d = await api("tools/folder", {}); if (!d.path) return;
          const s = await api("files/savecopy", { path: it.path, folder: d.path });
          toast(t("Saved: {name}", { name: s.path }), "ok");
        }
      } catch (x) { toast(t(x.message), "bad"); }
    };
  }
  async function getItems(keys, { audio, vq = "best", vc = "mp4", af = "mp3", aq = "0" }) {
    const opts = audio ? { mode: "audio", audio_format: af, audio_quality: aq } : { mode: "video", video_quality: vq, video_container: vc };
    const remote = [], made = { dl: 0, local: 0, have: 0, fail: 0 }, conv = { audio: [], video: [] };
    for (const k of keys) {
      const it = item(k);
      if (it.remote) { remote.push({ url: it.url, title: it.title, thumb: it.thumb, channel: it.channel, vid: it.vid, duration: it.duration }); continue; }
      const ext = fileExt(it.path);
      if (audio) {
        if (it.type === "audio") { if (ext === af || (af === "m4a" && ext === "aac")) made.have++; else conv.audio.push(it.path); continue; }
        const r = await api("library/companion", { path: it.path, want: "audio", vid: it.vid, options: { audio_format: af } }).catch(() => ({}));
        if (r.ok) made.local++; else conv.audio.push(it.path);          // not in the library: take the sound out anyway
      } else if (it.type === "video") {
        if (ext === vc && vq === "best") made.have++; else conv.video.push(it.path);
      } else {
        const r = await api("library/companion", { path: it.path, want: "video", vid: it.vid,
          options: { video_quality: vq, video_container: vc } }).catch((e) => ({ error: e.message }));
        if (r.ok) made.dl += r.added || 0; else { made.fail++; if (r.error) toast(t(r.error), "bad"); }
      }
    }
    if (conv.audio.length) {
      const r = await api("tools/add", { kind: "audio", files: conv.audio, opts: { target: af, quality: "best" } });
      made.local += (r.ids || []).length;
    }
    if (conv.video.length) {
      const r = await api("tools/add", { kind: "convert", files: conv.video, opts: { targets: [vc], height: vq === "best" ? 0 : +vq, quality: "best" } });
      made.local += (r.ids || []).length;
    }
    if (remote.length) {
      const r = await api("download", { items: remote, options: barOptions(opts) });
      made.dl += r.added || 0; made.have += r.already || 0;
    }
    const parts = [];
    if (made.dl) parts.push(t("{n} added to downloads", { n: made.dl }));
    if (made.local) parts.push(t("{n} being made on this computer (see Tools)", { n: made.local }));
    if (made.have) parts.push(t("{n} already in that format", { n: made.have }));
    toast(parts.join(" · ") || t("Nothing to do."), made.dl || made.local ? "ok" : "");
    if (made.dl) pollJobs();
  }
  function mediaSession(it) {
    if (!("mediaSession" in navigator)) return;
    try {
      navigator.mediaSession.metadata = new MediaMetadata({ title: it.title, artist: it.channel || "Rit Downloader", album: "Rit Downloader",
        artwork: it.thumb ? [{ src: it.thumb, sizes: "320x180", type: "image/jpeg" }] : [] });
      const h = { play: () => v().play(), pause: () => v().pause(), previoustrack: prev, nexttrack: () => next(true),
        seekbackward: () => seekBy(-10), seekforward: () => seekBy(30), seekto: (d) => seekTo(d.seekTime) };
      for (const [k, fn] of Object.entries(h)) { try { navigator.mediaSession.setActionHandler(k, fn); } catch { /* unsupported */ } }
    } catch { /* ignore */ }
  }

  function onEnded() {
    // a converted / online stream that ends early lost its connection: carry on instead of skipping ahead
    const d = total(); if (cur() && d && now() < d - 8 && !YT.on && (P.mode === "pipe" || isRemote(cur()))) { repair("ended"); return; }
    const key = cur(); if (key) { P.done[key] = true; P.pos[key] = 0; SS("done", P.done); SS("pos", P.pos); }
    if (P.sleepEnd) { P.sleepEnd = false; $("#plSleep").value = "0"; renderNow(); toast(t("Sleep timer: playback stopped."), "ok"); return; }
    next(false);
  }

  // ------------------------------------------------------------------ events
  function bind() {
    const el = $("#plVideo");
    el.addEventListener("timeupdate", tick);
    el.addEventListener("playing", () => setLoading(false));
    el.addEventListener("waiting", () => setLoading(true));
    el.addEventListener("canplay", () => setLoading(false));
    el.addEventListener("play", () => {
      if (typeof ToolPlayer !== "undefined") ToolPlayer.pause();
      if (P.sound || FX.ctx) { if (FX.ctx) FX.ctx.resume().catch(() => {}); else sound(); }
      renderNow(); renderList();
    });
    el.addEventListener("pause", () => { renderNow(); renderList(); tick(); });
    el.addEventListener("ended", onEnded);
    $("#plNote").addEventListener("click", (e) => {
      const b = e.target.closest("[data-pn]"); if (!b) return;
      const a = b.dataset.pn, it = cur() ? item(cur()) : {};
      if (a === "x") note("");
      if (a === "again") open(true, now(), true, true);
      if (a === "tube") { v().pause(); Tools.openSite("youtube", it.url); }
      if (a === "sign") { v().pause(); Tools.openSite("youtube", "https://accounts.google.com/ServiceLogin?service=youtube&continue=https%3A%2F%2Fwww.youtube.com%2F"); }
    });
    el.addEventListener("error", () => {
      const key = cur(); if (!key || !el.getAttribute("src")) return;
      repair("error");      // expired online link, dropped connection, stopped converter: pick up where it stopped
    });
    el.addEventListener("dblclick", fullscreen);
    el.addEventListener("click", toggle);
    $("#plSeek").addEventListener("input", () => { seeking = true; $("#plCur").textContent = fmtDur(total() * $("#plSeek").value / 1000); });
    $("#plSeek").addEventListener("change", () => { seeking = false; seekTo(total() * $("#plSeek").value / 1000); });
    $("#mpProgress").addEventListener("click", (e) => { const r = e.currentTarget.getBoundingClientRect(); seekTo(total() * (e.clientX - r.left) / r.width); });
    $$(".pl-playbtn").forEach((b) => b.addEventListener("click", toggle));
    $$("[data-plc]").forEach((b) => b.addEventListener("click", () => {
      const a = b.dataset.plc;
      if (a === "prev") prev(); if (a === "next") next(true);
      if (a === "back") seekBy(-10); if (a === "fwd") seekBy(30);
      if (a === "expand") showView("player");
      if (a === "stop") stop();
      if (a === "speed") { const sp = [0.75, 1, 1.25, 1.5, 1.75, 2]; setSpeed(sp[(sp.indexOf(P.speed) + 1) % sp.length]); }
    }));
    $("#plShuffle").addEventListener("click", () => { P.shuffle = !P.shuffle; SS("shuffle", P.shuffle); renderNow(); toast(P.shuffle ? t("Shuffle on") : t("Shuffle off")); });
    $("#plRepeat").addEventListener("click", () => { P.repeat = { off: "all", all: "one", one: "off" }[P.repeat]; SS("repeat", P.repeat); renderNow(); });
    $("#plSpeed").addEventListener("change", (e) => setSpeed(e.target.value));
    $("#plVol").addEventListener("input", (e) => { P.volume = +e.target.value; P.muted = P.volume === 0; v().volume = P.volume; v().muted = P.muted; SS("volume", P.volume); });
    $("#plMute").addEventListener("click", () => { P.muted = !P.muted; v().muted = P.muted; renderNow(); });
    $("#plFull").addEventListener("click", fullscreen);
    $("#plPip").addEventListener("click", () => { if (document.pictureInPictureElement) document.exitPictureInPicture(); else el.requestPictureInPicture().catch(() => {}); });
    $("#plQuality").addEventListener("change", (e) => {
      P.quality = +e.target.value; SS("quality", P.quality);
      if (cur() && isRemote(cur())) open(!v().paused, now());
    });
    $("#plListen").addEventListener("click", switchListen);
    $("#plShot").addEventListener("click", snapshot);
    $("#plAB").addEventListener("click", abRepeat);
    $("#plDownload").addEventListener("click", (e) => { if (cur()) getMenu(cur(), e.currentTarget); });
    $("#plResume").addEventListener("click", () => { const at = P.resumeAt; P.resumeAt = 0; if (at) { seekTo(at); v().play().catch(() => {}); } renderResume(); });
    $("#plSound").value = P.sound || "";
    $("#plSound").addEventListener("change", (e) => { P.sound = e.target.value; SS("sound", P.sound); sound(); });
    $("#plSleep").addEventListener("change", (e) => {
      const m = e.target.value; P.sleepAt = null; P.sleepEnd = false;
      if (m === "end") P.sleepEnd = true; else if (+m) P.sleepAt = Date.now() + (+m) * 60000;
      if (m !== "0") toast(t("Sleep timer set."), "ok");
      updateSleepLabel();
    });
    $("#plSideTabs").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; P.side = b.dataset.pl; renderList(); });
    ["#plSearch", "#plType", "#plChannel"].forEach((s) => $(s).addEventListener("input", renderList));
    $("#plPlayAll").addEventListener("click", () => { const l = filtered(); if (l.length) setQueue(l.map((x) => x.key), 0, { keepOrder: !P.shuffle }); });
    $("#plClearQ").addEventListener("click", () => { P.queue = cur() ? [cur()] : []; P.index = P.queue.length ? 0 : -1; save(); renderList(); });
    $("#plRefresh").addEventListener("click", () => load(true));
    $("#plSelMode").addEventListener("click", () => { P.selMode = !P.selMode; if (!P.selMode) P.sel.clear(); renderList(); });
    $("#plSelAll").addEventListener("click", () => { visibleKeys().forEach((k) => P.sel.add(k)); renderList(); });
    $("#plSelNone").addEventListener("click", () => { P.sel.clear(); renderList(); });
    $("#plGetMode").addEventListener("change", renderSelBar);
    $("#plGetGo").addEventListener("click", (e) => { e.currentTarget.disabled = true; downloadSelected().catch((x) => toast(x.message, "bad")).finally(renderSelBar); });
    $("#plList").addEventListener("click", (e) => {
      const row = e.target.closest(".pl-row"); if (!row) return;
      const btn = e.target.closest("[data-pa]");
      const i = +row.dataset.i, key = row.dataset.key;
      if (P.selMode && !btn) { P.sel.has(key) ? P.sel.delete(key) : P.sel.add(key); return renderList(); }
      if (btn && btn.dataset.pa === "rm") return removeAt(i);
      if (btn && btn.dataset.pa === "next") return addNext([key]);
      if (btn && btn.dataset.pa === "get") return getMenu(key, btn);
      if (P.side === "queue") { P.index = i; save(); open(true); }
      else { const l = filtered(); setQueue(l.map((x) => x.key), i, { keepOrder: true }); }
    });
    document.addEventListener("keydown", (e) => {
      if (!cur() || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.target.closest("input, textarea, select, [contenteditable]")) return;
      if (!$("#authScreen").classList.contains("hidden")) return;
      const k = e.key, onPlayer = $("#view-player").classList.contains("on");
      if (k === " " || k === "k" || k === "K") { e.preventDefault(); toggle(); }
      else if (k === "ArrowRight" || k === "l") { e.preventDefault(); e.shiftKey ? next(true) : seekBy(k === "l" ? 30 : 10); }
      else if (k === "ArrowLeft" || k === "j") { e.preventDefault(); e.shiftKey ? prev() : seekBy(-10); }
      else if (k === "ArrowUp" && onPlayer) { e.preventDefault(); v().volume = P.volume = Math.min(1, P.volume + 0.1); SS("volume", P.volume); renderNow(); }
      else if (k === "ArrowDown" && onPlayer) { e.preventDefault(); v().volume = P.volume = Math.max(0, P.volume - 0.1); SS("volume", P.volume); renderNow(); }
      else if (k === "m" || k === "M") { P.muted = !P.muted; v().muted = P.muted; renderNow(); }
      else if ((k === "f" || k === "F") && onPlayer) fullscreen();
      else if (k === "n" || k === "N") next(true);
      else if (k === "p" || k === "P") prev();
      else if (k === "s" || k === "S") snapshot();
      else if (k === ">" || k === "<") { const sp = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2]; const i = sp.indexOf(P.speed); setSpeed(sp[Math.max(0, Math.min(sp.length - 1, (i < 0 ? 2 : i) + (k === ">" ? 1 : -1)))]); toast(P.speed + "×"); }
      else if (/^[0-9]$/.test(k) && total()) { e.preventDefault(); seekTo(total() * (+k) / 10); }
    });
    document.addEventListener("langchange", () => { fillChannels(); renderList(); renderNow(); renderBadge(); renderResume(); });
  }
  function fullscreen() {
    const st = $("#plScreen");
    if (document.fullscreenElement) document.exitFullscreen(); else st.requestFullscreen().catch(() => {});
  }
  const ICON_PLAY = '<svg class="ico" viewBox="0 0 24 24"><path d="M7 4v16l13-8z" fill="currentColor"/></svg>';
  const ICON_PAUSE = '<svg class="ico" viewBox="0 0 24 24"><rect x="6" y="4" width="4" height="16" fill="currentColor"/><rect x="14" y="4" width="4" height="16" fill="currentColor"/></svg>';
  const ICON_REPEAT = '<svg class="ico" viewBox="0 0 24 24"><path d="M17 2l4 4-4 4"/><path d="M3 11V9a3 3 0 0 1 3-3h15M7 22l-4-4 4-4"/><path d="M21 13v2a3 3 0 0 1-3 3H3"/></svg>';
  const ICON_REPEAT1 = ICON_REPEAT.replace("</svg>", '<text x="10" y="15" font-size="7" fill="currentColor" stroke="none">1</text></svg>');

  return {
    init() { bind(); renderNow(); if (P.index >= 0 && P.queue[P.index]) load().then(() => open(false)); },
    load, addNext, renderNow, item,
    pause() { if (!v().paused) v().pause(); },
    /** play downloaded files (paths); queue = the given list */
    play(path, list) { const keys = list && list.length ? list : [path]; setQueue(keys, Math.max(0, keys.indexOf(path)), { keepOrder: true }); },
    /** play online videos from search results without downloading; audio=true streams the sound only */
    playRemote(entries, start = 0, audio = false) { const keys = addRemote(entries, audio); SS("remote", P.remote); setQueue(keys, start, { keepOrder: true }); },
    queueRemote(entries, audio = false) { const keys = addRemote(entries, audio); SS("remote", P.remote); addNext(keys); },
    async playVideo(vid, mode) {
      await load(true);
      const it = P.items.find((x) => x.vid === vid && x.type === (mode === "video" ? "video" : "audio")) || P.items.find((x) => x.vid === vid);
      if (it) setQueue([it.key], 0); else toast(t("This file could not be played. It may have been moved or deleted."), "bad");
    },
    onView(view) { if (view === "player") load(true); renderNow(); },
  };
})();
