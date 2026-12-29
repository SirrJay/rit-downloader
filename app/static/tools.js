/* Rit Downloader - Tools (convert, compress to a size, resize pictures, take out the sound) and Accounts
   (sign in to social sites, each in its own tab, in the app's own private browser profile).
   Also routes files that are dropped or pasted on the window: pictures to "search by picture" in Browse,
   any file to Tools while the Tools tab is open. */
"use strict";
const Tools = (() => {
  const T = { mode: "convert", files: [], fmts: new Set(), outDir: "", jobs: [], pollT: null, view: "" };
  const KIND_ICON = { video: "🎬", audio: "🎵", image: "🖼", document: "📄", other: "📦" };
  const MODES = ["convert", "compress", "resize", "audio", "pdf", "stems", "studio"];
  const E = { st: null, t: null };          // the separation engine (add-on)
  const HELP = {
    convert: "Change videos, songs, pictures and documents to other formats, many at once: PDF to Word, Word to PDF, pictures to PDF and more. Nothing is lost when the new format can hold the original as it is.",
    pdf: "Join PDFs and pictures into one PDF, split a PDF into parts, or add or remove a password.",
    stems: "Split songs into their parts: the voice, the instrumental (for karaoke), drums, bass, guitar, piano. AI separation, in full quality, on this computer.",
    studio: "Change the key or the speed of songs and videos, make them all equally loud, and clean up background noise.",
    compress: "Make videos, songs, pictures and other files smaller, to the size you choose, for WhatsApp, email or a phone.",
    resize: "Make pictures bigger or smaller without losing sharpness. Many at once.",
    audio: "Save the sound of videos as audio files, in the best quality.",
  };
  const NAME = { convert: "🔄 Convert", compress: "🗜 Compress to a size", resize: "🖼 Resize pictures", audio: "🎵 Take out the sound", pdf: "📑 PDF tools", stems: "🎤 Separate music", studio: "🎚 Audio studio" };
  const DROP = {          // what each tool takes, said in the drop area
    convert: ["Drop videos, songs, pictures or documents to convert", "MP4, MKV, MOV, MP3, WAV, FLAC, JPG, PNG, HEIC, PDF, Word, Excel, PowerPoint and more. As many as you like."],
    pdf: ["Drop PDF files (and pictures to join)", "To join, put them in the order you want with the ▲ ▼ buttons."],
    stems: ["Drop the songs or videos to separate", "MP3, M4A, FLAC, WAV, OGG, MP4, MKV and more. Songs you downloaded work too."],
    studio: ["Drop the songs, recordings or videos to change", "MP3, M4A, FLAC, WAV, MP4, MKV and more. As many as you like."],
    compress: ["Drop the files you want to make smaller", "Videos, songs, pictures, documents or any other file. As many as you like."],
    resize: ["Drop the pictures you want to resize", "JPG, PNG, WebP, AVIF, HEIC (iPhone), GIF, BMP and TIFF. Animated GIFs keep moving."],
    audio: ["Drop the videos to take the sound from", "MP4, MKV, MOV, WebM, AVI and other videos, or songs to save in another format."],
  };
  const fmtB = (b) => fmtBytes(b) || "0 B";

  // ------------------------------------------------------------------ the file list
  function addFiles(list) {
    const known = new Set(T.files.map((f) => f.path));
    let n = 0;
    for (const f of list || []) if (f && f.path && !known.has(f.path)) { T.files.push(f); known.add(f.path); n++; }
    renderFiles();
    return n;
  }
  async function upload(files) {
    if (!files.length) return;
    const bar = $("#tlCount");
    let done = 0;
    for (const f of files) {
      bar.textContent = t("Adding {n} of {total}...", { n: done + 1, total: files.length });
      try {
        const r = await fetch("/api/tools/upload?name=" + encodeURIComponent(f.name || "file"),
          { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: f });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(j.error || (r.status === 413 ? t("This file is too big.") : r.statusText));
        addFiles(j.files);
      } catch (e) { toast(`${f.name}: ${e.message}`, "bad"); }
      done++;
    }
    renderFiles();
  }
  function suits(f) {
    if (T.mode === "resize") return f.kind === "image";
    if (["audio", "stems", "studio"].includes(T.mode)) return f.kind === "video" || f.kind === "audio";
    if (T.mode === "convert") return f.kind !== "other";
    if (T.mode === "pdf") return /\.pdf$/i.test(f.name) || ($("#tlPdfAct").value === "merge" && f.kind === "image");
    return true;
  }
  function renderFiles() {
    const box = $("#tlFiles");
    const total = T.files.reduce((a, f) => a + (f.size || 0), 0);
    const ok = T.files.filter(suits).length;
    $("#tlCount").textContent = T.files.length ? (T.files.length === 1 ? t("1 file") : t("{n} files", { n: T.files.length })) + " · " + fmtB(total)
      + (ok < T.files.length ? " · " + t("{n} can't be used here", { n: T.files.length - ok }) : "") : t("No files yet");
    box.innerHTML = T.files.map((f, i) => `<div class="tl-file${suits(f) ? "" : " off"}" title="${esc(f.path)}">
      <span class="tl-fi">${KIND_ICON[f.kind] || "📄"}</span><span class="tl-fn">${esc(f.name)}</span>
      <span class="tl-fs muted small">${esc(fmtB(f.size))}</span>
      ${T.mode === "pdf" && T.files.length > 1 ? `<button class="btn ghost icon sm" data-up="${i}" title="${esc(t("Move up"))}"${i ? "" : " disabled"}>▲</button>
      <button class="btn ghost icon sm" data-dn="${i}" title="${esc(t("Move down"))}"${i < T.files.length - 1 ? "" : " disabled"}>▼</button>` : ""}
      <button class="btn ghost icon sm" data-rm="${i}" title="${esc(t("Remove from the list"))}">✕</button></div>`).join("");
    $("#tlClearFiles").classList.toggle("hidden", !T.files.length);
    updateStart();
  }

  // ------------------------------------------------------------------ options
  function setMode(m) {
    T.mode = m;
    $$("#tlMode button").forEach((b) => { b.classList.toggle("on", b.dataset.tm === m); b.setAttribute("aria-selected", b.dataset.tm === m); });
    MODES.forEach((k) => $("#tlOpt" + k[0].toUpperCase() + k.slice(1)).classList.toggle("hidden", k !== m));
    $("#tlOptTitle").textContent = t(NAME[m]);
    $("#tlHelp").textContent = t(HELP[m]);
    $("#tlDropTitle").textContent = t(DROP[m][0]);
    $("#tlDropSub").textContent = t(DROP[m][1]);
    pdfAct();
    if (m === "stems") engine();
  }
  // ------------------------------------------------------------------ separation engine (add-on)
  async function engine() {
    clearTimeout(E.t);
    try { E.st = await api("stems/status"); } catch { return; }
    const s = E.st, box = $("#tlEngine");
    const gb = (x) => x == null ? "" : (x >= 10 ? Math.round(x) : x.toFixed(1)) + " GB";
    box.classList.toggle("ok", !!s.installed);
    if (s.installing) {
      box.innerHTML = `<b>${esc(t("Installing the separation engine..."))}</b>
        <div class="muted small">${esc(t(s.stage || ""))} ${Math.round(s.percent || 0)}%</div>
        <div class="prog"><i style="width:${Math.round(s.percent || 0)}%"></i></div>
        <div class="inline"><button class="btn sm ghost" data-eng="cancel">${esc(t("Cancel"))}</button></div>`;
    } else if (s.installed) {
      box.innerHTML = `<b>✓ ${esc(t("The separation engine is ready"))}</b>
        <div class="muted small">${esc(t("It works offline. The first separation in each quality also downloads its model once (80 to 320 MB)."))}</div>
        <div class="inline"><code>${esc(s.folder)}</code><span class="lp-space"></span>
        <button class="btn sm ghost" data-eng="remove">${esc(t("Remove the engine"))}</button></div>`;
    } else {
      const low = s.free_gb != null && s.free_gb < s.need_gb + 0.5;
      box.innerHTML = `<b>${esc(t("Install the separation engine (once)"))}</b>
        <div class="muted small">${esc(t("Separating music needs an AI engine that is not part of the app, because of its size: about 1.6 GB, downloaded once from PyTorch and Python's official sources. It runs only on this computer and can be removed at any time."))}</div>
        ${s.error ? `<div class="jerr">${esc(t(s.error))}</div>` : ""}
        <div class="muted small">${esc(t("Install to"))}: <code>${esc(s.folder)}</code> · ${esc(t("{n} free", { n: gb(s.free_gb) }))}</div>
        ${low ? `<div class="jerr">${esc(t("There is not enough free space here. Choose a folder on another drive."))}</div>` : ""}
        <div class="inline"><button class="btn sm primary" data-eng="install"${low ? " disabled" : ""}>${esc(t("Install the engine"))}</button>
        <button class="btn sm" data-eng="folder">${esc(t("Choose another folder..."))}</button></div>`;
    }
    updateStart();
    if (s.installing && T.mode === "stems") E.t = setTimeout(engine, 1000);
  }
  async function engineAct(a) {
    if (a === "install") {
      await api("stems/install", { folder: E.folder || E.st.folder }).catch((e) => toast(e.message, "bad"));
    } else if (a === "cancel") await api("stems/cancel", {});
    else if (a === "folder") {
      toast(t("A folder picker opened. It may be behind this window."));
      const r = await api("tools/folder", {}).catch(() => ({}));
      if (r.path) { E.folder = r.path.replace(/[\\/]+$/, "") + (/[\\/]Rit Separation$/i.test(r.path) ? "" : (r.path.includes("\\") ? "\\" : "/") + "Rit Separation");
        await api("stems/folder", { folder: E.folder }).catch((e) => toast(e.message, "bad")); }
    } else if (a === "remove") {
      if (!confirm(t("Remove the separation engine? Its folder goes to the Recycle Bin. You can install it again later."))) return;
      await api("stems/remove", {}).catch((e) => toast(e.message, "bad"));
    }
    engine();
  }
  function studioLabels() {
    const k = +$("#tlSdKey").value;
    $("#tlSdKeyV").textContent = k === 0 ? t("Same key") : t("{n} semitones", { n: (k > 0 ? "+" : "") + k });
    $("#tlSdTempoV").textContent = $("#tlSdTempo").value + "%";
  }
  const PDF_NOTE = {
    merge: "PDFs and pictures are joined in the order of the list. Each picture becomes a page.",
    split: "Your PDF stays as it is. The parts are saved in a new folder.",
    protect: "The PDF opens only with this password (AES-256 encryption). Keep the password safe: it cannot be recovered.",
    unlock: "Type the PDF's password. A copy without the password is made.",
  };
  function pdfAct() {
    const a = $("#tlPdfAct").value;
    $("#tlPdfRangesRow").classList.toggle("hidden", a !== "split");
    $("#tlPdfPwRow").classList.toggle("hidden", a !== "protect" && a !== "unlock");
    $("#tlPdfNote").textContent = t(PDF_NOTE[a]);
    renderFiles();
  }
  function rzMode() {
    const m = $("#tlRzMode").value;
    $("#tlRzPctRow").classList.toggle("hidden", m !== "percent");
    $("#tlRzWHRow").classList.toggle("hidden", m === "percent");
    $("#tlRzWBox").classList.toggle("hidden", m === "height");
    $("#tlRzHBox").classList.toggle("hidden", m === "width");
  }
  function cmpBy() {
    const pct = $("#tlCmpBy").value === "percent";
    $("#tlCmpSizeRow").classList.toggle("hidden", pct);
    $("#tlCmpPctRow").classList.toggle("hidden", !pct);
  }
  function chosenTargets(kind) { return [...T.fmts].filter((x) => x.startsWith(kind + ":")).map((x) => x.split(":")[1]); }
  function updateStart() {
    const ok = T.files.filter(suits);
    let can = ok.length > 0;
    if (T.mode === "convert") can = ok.some((f) => chosenTargets(f.kind).length);
    if (T.mode === "pdf" && $("#tlPdfAct").value === "merge") can = ok.length >= 2;
    if (T.mode === "stems") can = can && !!(E.st && E.st.installed);
    $("#tlStart").disabled = !can;
    $("#tlStart").textContent = !ok.length ? t("Start") : {
      convert: t("Convert {n} files", { n: ok.length }), compress: t("Compress {n} files", { n: ok.length }),
      resize: t("Resize {n} pictures", { n: ok.length }), audio: t("Take out the sound of {n} files", { n: ok.length }),
      pdf: { merge: t("Join {n} files into one PDF", { n: ok.length }), split: t("Split {n} PDFs", { n: ok.length }),
        protect: t("Add a password to {n} PDFs", { n: ok.length }), unlock: t("Remove the password from {n} PDFs", { n: ok.length }) }[$("#tlPdfAct").value],
      stems: t("Separate {n} files", { n: ok.length }), studio: t("Change {n} files", { n: ok.length }) }[T.mode];
  }
  async function start() {
    const ok = T.files.filter(suits);
    if (!ok.length) return;
    const base = { out_dir: T.outDir || undefined };
    let added = 0;
    try {
      if (T.mode === "convert") {
        const common = { ...base, height: +$("#tlHeight").value || 0, quality: $("#tlQuality").value };
        for (const kind of ["video", "audio", "image", "document"]) {
          const files = ok.filter((f) => f.kind === kind).map((f) => f.path), targets = chosenTargets(kind);
          if (!files.length || !targets.length) continue;
          const r = await api("tools/add", { kind: "convert", files, opts: { ...common, targets } });
          added += r.added || 0;
        }
      } else if (T.mode === "compress") {
        const opts = { ...base };
        if ($("#tlCmpBy").value === "percent") opts.percent = +$("#tlCmpPct").value;
        else {
          opts.size_mb = +$("#tlCmpMb").value;
          if (!(opts.size_mb > 0)) { toast(t("Type the size you want, in MB."), "bad"); return; }
        }
        added = (await api("tools/add", { kind: "compress", files: ok.map((f) => f.path), opts })).added || 0;
      } else if (T.mode === "resize") {
        const opts = { ...base, mode: $("#tlRzMode").value, percent: +$("#tlRzPct").value, width: +$("#tlRzW").value || 0,
          height: +$("#tlRzH").value || 0, target: $("#tlRzFmt").value, sharpen: $("#tlRzSharp").checked };
        added = (await api("tools/add", { kind: "resize", files: ok.map((f) => f.path), opts })).added || 0;
      } else if (T.mode === "stems") {
        const opts = { ...base, stems: $("#tlStMode").value, quality: $("#tlStQuality").value, fmt: $("#tlStFmt").value,
          video: $("#tlStVideo").checked };
        added = (await api("tools/add", { kind: "stems", files: ok.map((f) => f.path), opts })).added || 0;
      } else if (T.mode === "studio") {
        const opts = { ...base, semitones: +$("#tlSdKey").value, tempo: +$("#tlSdTempo").value, voice: $("#tlSdVoice").checked,
          loudness: $("#tlSdLoud").value, denoise: $("#tlSdNoise").value, fmt: $("#tlSdFmt").value };
        if (!opts.semitones && opts.tempo === 100 && !opts.loudness && !opts.denoise) { toast(t("Choose at least one change."), "bad"); return; }
        added = (await api("tools/add", { kind: "studio", files: ok.map((f) => f.path), opts })).added || 0;
      } else if (T.mode === "pdf") {
        const action = $("#tlPdfAct").value, opts = { ...base, action };
        if (action === "split") opts.ranges = $("#tlPdfRanges").value.trim();
        if (action === "protect" || action === "unlock") {
          opts.password = $("#tlPdfPw").value;
          if (!opts.password) { toast(t("Type the password to use."), "bad"); $("#tlPdfPw").focus(); return; }
        }
        added = (await api("tools/add", { kind: "pdf", files: ok.map((f) => f.path), opts })).added || 0;
        if (added && action === "protect") $("#tlPdfPw").value = "";
      } else {
        added = (await api("tools/add", { kind: "audio", files: ok.map((f) => f.path), opts: { ...base, target: $("#tlAuFmt").value, quality: "best" } })).added || 0;
      }
    } catch (e) { toast(e.message, "bad"); return; }
    toast(added ? t("{n} started. The results appear below.", { n: added }) : t("Nothing to do for these files."), added ? "ok" : "");
    poll();
  }

  // ------------------------------------------------------------------ results
  const ST = { queued: "Waiting", running: "Working", done: "Done", error: "Failed", canceled: "Canceled" };
  const STEM = { "Vocals": "Vocals", "Instrumental (no vocals)": "Instrumental", "Drums": "Drums", "Bass": "Bass",
    "Other instruments": "Other instruments", "Guitar": "Guitar", "Piano": "Piano" };
  function stemName(p, j) {
    const n = p.split(/[\\/]/).pop().replace(/\.[^.]+$/, "").replace(/ \(\d+\)$/, "");
    if (/\(karaoke\)$/.test(n)) return t("Karaoke video");
    const stem = j.name.replace(/\.[^.]+$/, "");
    const part = n.startsWith(stem + " - ") ? n.slice(stem.length + 3) : n;
    return t(STEM[part] || part);
  }
  function jobHtml(j) {
    const pct = j.status === "done" ? 100 : Math.round(j.percent || 0);
    const PDFW = { merge: "Join", split: "Split", protect: "Password", unlock: "Unlock" };
    const what = j.kind === "compress" ? t("Compress") : j.kind === "resize" ? t("Resize") : j.kind === "audio" ? t("Sound")
      : j.kind === "pdf" ? "PDF · " + t(PDFW[(j.opts || {}).action] || "") : j.kind === "stems" ? t("Separate")
      : j.kind === "studio" ? t("Studio") : t("Convert");
    const to = ["pdf", "stems", "studio"].includes(j.kind) ? "" : j.target ? " → " + (/^pages-/.test(j.target) ? t("{f} pages", { f: j.target.slice(6).toUpperCase() }) : String(j.target).toUpperCase()) : "";
    const sizes = j.size_out ? `${fmtB(j.size_in)} → <b>${fmtB(j.size_out)}</b>${j.size_in ? ` (${Math.round(100 * j.size_out / j.size_in)}%)` : ""}` : (j.size_in ? fmtB(j.size_in) : "");
    const dest = j.dest ? j.dest.split(/[\\/]/).pop() : "";
    const playable = j.status === "done" && j.dest && MEDIA_EXT.has(fileExt(j.dest));
    return `<div class="tl-job ${j.status}" data-id="${esc(j.id)}">
      <div class="tl-jmain"><div class="tl-jt"><span class="tag">${esc(what)}${esc(to)}</span> ${esc(j.name)}</div>
        <div class="muted small">${esc(t(ST[j.status] || j.status))}${j.status === "running" ? " · " + esc(t(j.stage || "")) + " " + pct + "%" : ""}
          ${sizes ? " · " + sizes : ""}${j.note ? " · " + esc(t(j.note)) : ""}${dest && j.status === "done" ? " · " + esc(dest) : ""}</div>
        ${j.error ? `<div class="jerr">${esc(t(j.error))}</div>` : ""}
        ${j.status === "done" && (j.outputs || []).length ? `<div class="tl-outs">${j.outputs.map((p, i) => `<button class="btn sm" data-ja="playout" data-i="${i}" title="${esc(p)}">▶ ${esc(stemName(p, j))}</button>`).join("")}</div>` : ""}
        ${j.status === "running" || j.status === "queued" ? `<div class="prog"><i style="width:${pct}%"></i></div>` : ""}</div>
      <div class="acts2">${j.status === "done" ? `${playable ? `<button class="btn sm" data-ja="play">${esc(t("Play"))}</button>` : ""}
          <button class="btn sm" data-ja="open">${esc(t("Open"))}</button><button class="btn sm ghost" data-ja="folder">${esc(t("Show in folder"))}</button>` : ""}
        ${j.status === "running" || j.status === "queued" ? `<button class="btn sm ghost" data-ja="cancel">${esc(t("Cancel"))}</button>` : ""}</div></div>`;
  }
  async function poll() {
    clearTimeout(T.pollT);
    try { T.jobs = (await api("tools/jobs")).jobs || []; } catch { T.jobs = []; }
    const box = $("#tlJobs");
    const list = T.jobs.slice().reverse();
    box.innerHTML = list.length ? list.map(jobHtml).join("") : `<p class="muted small">${esc(t("Nothing yet. Add files above, choose what to do, then press Start."))}</p>`;
    const busy = T.jobs.some((j) => j.status === "running" || j.status === "queued");
    $("#tlCancelAll").classList.toggle("hidden", !busy);
    $("#tlClearDone").classList.toggle("hidden", !T.jobs.some((j) => !(j.status === "running" || j.status === "queued")));
    const tab = $('#tabs [data-view="tools"]');
    if (tab) tab.classList.toggle("busy", busy);
    if (busy || T.view === "tools") T.pollT = setTimeout(poll, busy ? 1000 : 5000);
  }

  // ------------------------------------------------------------------ pick from my downloads
  async function fromLibrary() {
    await Player.load(true);
    const { items } = await api("player/items");
    const m = $("#filesModal"), body = $("#filesBody");
    m.classList.remove("hidden");
    body.innerHTML = `<div class="fhead2"><h3>${esc(t("From my downloads"))}</h3>
        <input id="tlLibQ" placeholder="${esc(t("Search your media"))}" spellcheck="false">
        <button class="btn sm primary" id="tlLibAdd" disabled>${esc(t("Add selected"))}</button></div>
      <table class="flist"><tr><th><input type="checkbox" data-fall></th><th>${esc(t("Title"))}</th><th>${esc(t("Channel"))}</th></tr>
      ${items.map((x, i) => `<tr data-row="${i}"><td><input type="checkbox" data-fi="${i}"></td><td class="t" title="${esc(x.path)}">${x.type === "audio" ? ICON.audio : ICON.video} ${esc(x.title)}</td><td>${esc(x.channel || "")}</td></tr>`).join("")}</table>`;
    const sel = () => $$("[data-fi]:checked", body).map((c) => items[+c.dataset.fi].path);
    body.onchange = (ev) => {
      if (ev.target.dataset.fall !== undefined) $$("tr:not(.hidden) [data-fi]", body).forEach((c) => { c.checked = ev.target.checked; });
      $("#tlLibAdd").disabled = !sel().length;
    };
    $("#tlLibQ").oninput = (ev) => {
      const q = ev.target.value.toLowerCase().trim();
      $$("[data-row]", body).forEach((r) => { const x = items[+r.dataset.row]; r.classList.toggle("hidden", !!q && !(x.title + " " + x.channel).toLowerCase().includes(q)); });
    };
    $("#tlLibAdd").onclick = async () => {
      const r = await api("tools/info", { files: sel() });
      const n = addFiles(r.files); m.classList.add("hidden");
      toast(t("{n} files added", { n }), "ok");
    };
  }

  // ------------------------------------------------------------------ accounts
  const LOGO = {
    youtube: '<svg viewBox="0 0 48 48"><rect x="3" y="10" width="42" height="28" rx="9" fill="#FF0000"/><path d="M20 17v14l12-7z" fill="#fff"/></svg>',
    facebook: '<svg viewBox="0 0 48 48"><circle cx="24" cy="24" r="21" fill="#1877F2"/><path d="M26.5 39V27h4l.6-4.7h-4.6v-3c0-1.4.4-2.3 2.4-2.3h2.5v-4.2a33 33 0 0 0-3.6-.2c-3.6 0-6 2.2-6 6.2v3.5h-4V27h4v12z" fill="#fff"/></svg>',
    instagram: '<svg viewBox="0 0 48 48"><defs><linearGradient id="igG" x1="0" y1="1" x2="1" y2="0"><stop offset="0" stop-color="#FEDA75"/><stop offset=".35" stop-color="#FA7E1E"/><stop offset=".6" stop-color="#D62976"/><stop offset=".85" stop-color="#962FBF"/><stop offset="1" stop-color="#4F5BD5"/></linearGradient></defs><rect x="4" y="4" width="40" height="40" rx="11" fill="url(#igG)"/><rect x="12" y="12" width="24" height="24" rx="7" fill="none" stroke="#fff" stroke-width="3"/><circle cx="24" cy="24" r="5.5" fill="none" stroke="#fff" stroke-width="3"/><circle cx="31.5" cy="16.5" r="1.8" fill="#fff"/></svg>',
    x: '<svg viewBox="0 0 48 48"><rect x="4" y="4" width="40" height="40" rx="10" fill="#000"/><path d="M14 13h6.5l14 22H28zM34 13 26.2 22M14 35l8-9" stroke="#fff" stroke-width="2.6" fill="none" stroke-linecap="round"/></svg>',
    tiktok: '<svg viewBox="0 0 48 48"><rect x="4" y="4" width="40" height="40" rx="10" fill="#000"/><path d="M27 11v17.5a5 5 0 1 1-5-5" stroke="#25F4EE" stroke-width="3.2" fill="none" transform="translate(-1 -1)"/><path d="M27 11v17.5a5 5 0 1 1-5-5" stroke="#FE2C55" stroke-width="3.2" fill="none" transform="translate(1 1)"/><path d="M27 11v17.5a5 5 0 1 1-5-5M27 11c.5 3.6 2.8 5.8 6.5 6" stroke="#fff" stroke-width="3.2" fill="none" stroke-linecap="round"/></svg>',
    threads: '<svg viewBox="0 0 48 48"><rect x="4" y="4" width="40" height="40" rx="10" fill="#000"/><path d="M30.5 22.5c-.7-4-3.4-6-7-6-4.3 0-7.3 3.3-7.3 8.2 0 5 3 8.3 7.6 8.3 3.7 0 6.8-2.2 6.8-5.6 0-3-2.5-4.6-5.6-4.6-2.6 0-4.4 1.3-4.4 3.2 0 1.7 1.4 2.8 3.3 2.8 3.4 0 5-3 4.8-7.8" stroke="#fff" stroke-width="2.4" fill="none" stroke-linecap="round"/></svg>',
    whatsapp: '<svg viewBox="0 0 48 48"><circle cx="24" cy="24" r="21" fill="#25D366"/><path d="M12.5 35.5 14.4 29A12 12 0 1 1 19 33.6z" fill="none" stroke="#fff" stroke-width="2.4" stroke-linejoin="round"/><path d="M19.5 18.5c.4-.9 1-1 1.6-1 .4 0 .8 1 1.3 2.3.2.5-.6 1.3-.8 1.6.8 1.7 2.2 3 3.9 3.8.4-.3 1.1-1.2 1.6-1 1.2.5 2.3 1 2.3 1.4 0 .9-.5 2.2-2 2.4-3.3.5-8.6-4.6-8-8.4" fill="#fff"/></svg>',
    snapchat: '<svg viewBox="0 0 48 48"><rect x="4" y="4" width="40" height="40" rx="10" fill="#FFFC00"/><path d="M24 11c4.6 0 7.4 3.4 7.4 7.4v3.3c.9.1 2 0 2.7-.4.6.2.7 1 0 1.4-.9.6-2.3.9-2.8 1.3.4 2 2.6 4.4 5 5.1.3.6-.2 1-.9 1.2-1 .3-2 .4-2.4.8-.2.6-.1 1.4-.7 1.5-1 .2-2.4-.3-3.9.4C27 33 26 35 24 35s-3-2-4.4-2.6c-1.5-.7-2.9-.2-3.9-.4-.6-.1-.5-.9-.7-1.5-.4-.4-1.4-.5-2.4-.8-.7-.2-1.2-.6-.9-1.2 2.4-.7 4.6-3.1 5-5.1-.5-.4-1.9-.7-2.8-1.3-.7-.4-.6-1.2 0-1.4.7.4 1.8.5 2.7.4v-3.3c0-4 2.8-7.4 7.4-7.4z" fill="#fff" stroke="#000" stroke-width="1.4" stroke-linejoin="round"/></svg>',
    vimeo: '<svg viewBox="0 0 48 48"><rect x="4" y="4" width="40" height="40" rx="10" fill="#1AB7EA"/><path d="M11 19.5c3-2.6 4.4-3.6 5.4-3.6 2.8 0 2.8 9.7 4.5 13 .6 1.2 1.4 1.4 2.3.6 2.6-2.4 7.2-9 6.4-11.3-.6-1.6-3.6-1.3-4.4-.9 1.5-5 5-7.3 8.9-7.1 3.6.2 4.2 3.6 2.9 7-2.6 6.7-9.3 15.5-13.4 15.5-3.4 0-4.7-8.7-6.5-13.6-.7-1.8-1.5-1.6-4.6.4z" fill="#fff"/></svg>',
  };
  const TIPS = {
    youtube: "Private, members-only and age-restricted YouTube videos download once you are signed in.",
    facebook: "Videos and reels from your friends, private groups and pages you follow.",
    instagram: "Posts, reels and stories from private accounts you follow. Threads uses the same sign-in.",
    x: "Videos from protected accounts you follow, and sensitive videos that need a sign-in.",
    tiktok: "Videos from private accounts you follow, and age-restricted videos.",
    threads: "Videos in Threads posts. Signing in to Instagram also signs you in here.",
    whatsapp: "WhatsApp Web opens here, separate from your phone's browser. Scan the code with WhatsApp on your phone (Linked devices). Videos sent to you can be saved from the chat.",
    snapchat: "Spotlight and public stories, and stories from friends.",
    vimeo: "Private and paid Vimeo videos you have access to.",
  };
  const A = { st: {}, sites: {}, browser: true, used: [], tab: "all", t: null, error: "", shown: "" };
  async function loadAccounts() {
    clearTimeout(A.t);
    try { const r = await api("accounts"); Object.assign(A, { st: r.status, sites: r.sites, browser: r.browser, used: r.used, error: r.error || "" }); } catch { /* locked */ }
    renderAccounts();
    if (T.view === "accounts") A.t = setTimeout(loadAccounts, 8000);
  }
  const stateText = (k) => (A.st[k] ? (k === "whatsapp" ? t("Opened") : t("Signed in")) : t("Not signed in"));
  function renderAccounts() {
    $("#accNoBrowser").classList.toggle("hidden", A.browser);
    const ORDER = ["youtube", "facebook", "instagram", "tiktok", "x", "threads", "whatsapp", "snapchat", "vimeo"];
    const keys = Object.keys(A.sites).sort((a, b) => (ORDER.indexOf(a) + 1 || 99) - (ORDER.indexOf(b) + 1 || 99));
    $("#accTabs").innerHTML = `<button class="acc-tab${A.tab === "all" ? " on" : ""}" data-acc="all"><span class="acc-logo all">▦</span><span>${esc(t("All accounts"))}</span></button>`
      + keys.map((k) => `<button class="acc-tab${A.tab === k ? " on" : ""}" data-acc="${k}" title="${esc(A.sites[k].name)} · ${esc(stateText(k))}">
        <span class="acc-logo">${LOGO[k] || ""}</span><span>${esc(A.sites[k].name)}</span><i class="dot${A.st[k] ? " on" : ""}"></i>${InBrowser.isOpen(k) ? `<b class="acc-x" data-aclose="${k}" title="${esc(t("Close {name}", { name: A.sites[k].name }))}">✕</b>` : ""}</button>`).join("");
    const p = $("#accPanel"), site = A.tab !== "all" && A.sites[A.tab] ? A.tab : "";
    $("#view-accounts").classList.toggle("site-open", !!site);
    p.classList.toggle("hidden", !!site);
    $("#accView").classList.toggle("hidden", !site);
    if (site) return renderSite(site);
    if (A.shown) { InBrowser.hide(); A.shown = ""; }
    const problem = A.error && A.browser ? `<div class="acc-err"><span>⚠ ${esc(t(A.error))} ${esc(t("Try again. If it keeps failing, restart Rit Downloader."))}</span>
        <button class="btn sm" data-aretry>${esc(t("Try again"))}</button></div>` : "";
    if (A.tab === "all" || !A.sites[A.tab]) {
      p.innerHTML = problem + `<div class="acc-grid">${keys.map((k) => `<div class="acc-card${A.st[k] ? " on" : ""}" data-acc="${k}">
          <span class="acc-logo big">${LOGO[k] || ""}</span><b>${esc(A.sites[k].name)}</b>
          <span class="acc-state">${esc(stateText(k))}</span>
          <button class="btn sm${A.st[k] ? "" : " primary"}" data-ao="${k}">${esc(A.st[k] ? t("Open") : t("Sign in"))}</button>
          ${InBrowser.isOpen(k) ? `<span class="acc-open">● ${esc(t("Open in the app"))}</span>` : ""}</div>`).join("")}</div>
        <p class="muted small">${esc(t("Tip: open a site, find a video and press ⬇ Download, or right-click any link."))}</p>`;
      return;
    }
  }
  $("#accTabs").addEventListener("click", (e) => {
    const x = e.target.closest("[data-aclose]");
    if (x) { e.stopPropagation(); InBrowser.closeSite(x.dataset.aclose).then(() => { if (A.tab === x.dataset.aclose) A.tab = "all"; A.shown = ""; renderAccounts(); }); return; }
    const b = e.target.closest("[data-acc]"); if (b) { A.tab = b.dataset.acc; renderAccounts(); }
  });
  /** A site tab: the site itself, inside the app. Built once; later refreshes only update the sign-in state. */
  function renderSite(k) {
    const box = $("#accView");
    if (!box.firstChild) InBrowser.build(box);
    const s = A.sites[k];
    if (A.shown !== k) { A.shown = k; InBrowser.show(k, s.name, LOGO[k]); }
    else InBrowser.fit();
    $("#ibAcct").innerHTML = `<span class="acc-state${A.st[k] ? " on" : ""}" title="${esc(t(TIPS[k] || ""))}">● ${esc(stateText(k))}</span>
      ${A.st[k] && k !== "whatsapp" ? `<button class="btn sm ghost" data-aso="${k}">${esc(t("Sign out"))}</button>` : ""}`;
  }
  $("#accView").addEventListener("click", async (e) => {
    const so = e.target.closest("[data-aso]"); if (!so) return;
    if (!confirmInline(t("Sign out of {name} in Rit Downloader?", { name: A.sites[so.dataset.aso].name }))) return;
    try { await api("accounts/signout", { site: so.dataset.aso }); toast(t("Signed out"), "ok"); }
    catch (x) { toast(t(x.message), "bad"); }
    loadAccounts();
  });
  $("#accPanel").addEventListener("click", async (e) => {
    const o = e.target.closest("[data-ao]"), so = e.target.closest("[data-aso]"), c = e.target.closest(".acc-card");
    if (e.target.closest("[data-aretry]")) { A.error = ""; renderAccounts(); return loadAccounts(); }
    if (o) { A.tab = o.dataset.ao; renderAccounts(); return; }
    if (so) {
      if (!confirmInline(t("Sign out of {name} in Rit Downloader?", { name: A.sites[so.dataset.aso].name }))) return;
      try { await api("accounts/signout", { site: so.dataset.aso }); toast(t("Signed out"), "ok"); }
      catch (x) { toast(t(x.message), "bad"); }
      return loadAccounts();
    }
    if (c) { A.tab = c.dataset.acc; renderAccounts(); }
  });
  window.addEventListener("focus", () => { if (T.view === "accounts") loadAccounts(); });

  // ------------------------------------------------------------------ events
  function bind() {
    $("#tlMode").addEventListener("click", (e) => { const b = e.target.closest("[data-tm]"); if (b) setMode(b.dataset.tm); });
    $$(".tl-fmts").forEach((g) => g.addEventListener("click", (e) => {
      const c = e.target.closest("[data-f]"); if (!c) return;
      const k = g.dataset.group + ":" + c.dataset.f;
      T.fmts.has(k) ? T.fmts.delete(k) : T.fmts.add(k);
      c.classList.toggle("on", T.fmts.has(k)); updateStart();
    }));
    $("#tlChoose").addEventListener("click", async () => {
      toast(t("A file picker opened. It may be behind this window."));
      const r = await api("tools/pick", {}).catch((e) => { toast(e.message, "bad"); return {}; });
      addFiles(r.files);
    });
    $("#tlFromLib").addEventListener("click", () => fromLibrary().catch((e) => toast(e.message, "bad")));
    $("#tlClearFiles").addEventListener("click", () => { T.files = []; renderFiles(); });
    $("#tlFiles").addEventListener("click", (e) => {
      const b = e.target.closest("[data-rm],[data-up],[data-dn]"); if (!b) return;
      if (b.dataset.rm != null) T.files.splice(+b.dataset.rm, 1);
      else {
        const i = +(b.dataset.up ?? b.dataset.dn), j = b.dataset.up != null ? i - 1 : i + 1;
        if (j < 0 || j >= T.files.length) return;
        [T.files[i], T.files[j]] = [T.files[j], T.files[i]];
      }
      renderFiles();
    });
    $("#tlPdfAct").addEventListener("change", pdfAct);
    $("#tlEngine").addEventListener("click", (e) => { const b = e.target.closest("[data-eng]"); if (b) engineAct(b.dataset.eng).catch((x) => toast(x.message, "bad")); });
    $("#tlSdKey").addEventListener("input", studioLabels);
    $("#tlSdTempo").addEventListener("input", studioLabels);
    $("#tlSdPresets").addEventListener("click", (e) => {
      const c = e.target.closest("[data-key]"); if (!c) return;
      $("#tlSdKey").value = c.dataset.key; $("#tlSdTempo").value = c.dataset.tempo; studioLabels();
    });
    $("#tlStMode").addEventListener("change", () => $("#tlStVideoRow").classList.toggle("hidden", !["vocals", "karaoke"].includes($("#tlStMode").value)));
    $("#tlPdfPw").addEventListener("keydown", (e) => { if (e.key === "Enter" && !$("#tlStart").disabled) start(); });
    $("#tlStart").addEventListener("click", start);
    $("#tlRzMode").addEventListener("change", rzMode);
    $("#tlRzPct").addEventListener("input", (e) => { $("#tlRzPctV").textContent = e.target.value + "%"; });
    $("#tlCmpPct").addEventListener("input", (e) => { $("#tlCmpPctV").textContent = e.target.value + "%"; });
    $("#tlCmpBy").addEventListener("change", cmpBy);
    $("#tlCmpPresets").addEventListener("click", (e) => { const c = e.target.closest("[data-mb]"); if (c) $("#tlCmpMb").value = c.dataset.mb; });
    $("#tlRzPresets").addEventListener("click", (e) => {
      const c = e.target.closest("[data-wh]"); if (!c) return;
      const [w, h] = c.dataset.wh.split("x"); $("#tlRzW").value = w; $("#tlRzH").value = h;
      if ($("#tlRzMode").value === "percent") { $("#tlRzMode").value = "fit"; rzMode(); }
    });
    $("#tlDest").addEventListener("change", async (e) => {
      if (e.target.value !== "pick") { T.outDir = ""; $("#tlDestPath").classList.add("hidden"); return; }
      toast(t("A folder picker opened. It may be behind this window."));
      const r = await api("tools/folder", {}).catch(() => ({}));
      if (r.path) { T.outDir = r.path; $("#tlDestPath").textContent = r.path; $("#tlDestPath").classList.remove("hidden"); }
      else if (!T.outDir) e.target.value = "";
    });
    $("#tlJobs").addEventListener("click", async (e) => {
      const b = e.target.closest("[data-ja]"); if (!b) return;
      const j = T.jobs.find((x) => x.id === b.closest("[data-id]").dataset.id); if (!j) return;
      const a = b.dataset.ja;
      if (a === "play") return playFile(j.dest);
      if (a === "playout") return playFile(j.outputs[+b.dataset.i]);
      if (a === "open") return api("open", { path: j.dest });
      if (a === "folder") return api("open", { path: j.dest, select: true });
      if (a === "cancel") { await api("tools/action", { ids: [j.id], action: "cancel" }); return poll(); }
    });
    $("#tlCancelAll").addEventListener("click", async () => { await api("tools/action", { ids: "all", action: "cancel" }); poll(); });
    $("#tlClearDone").addEventListener("click", async () => { await api("tools/action", { ids: "all", action: "clear" }); poll(); });
    // pasted files: into Tools while it is open, otherwise a picture searches for its video
    document.addEventListener("paste", (e) => {
      const files = [...((e.clipboardData && e.clipboardData.files) || [])];
      if (!files.length || !$("#authScreen").classList.contains("hidden")) return;
      if (takeDrop(files)) e.preventDefault();
    });
    document.addEventListener("langchange", () => { setMode(T.mode); studioLabels(); poll(); renderAccounts(); });
    setMode("convert"); rzMode(); cmpBy(); studioLabels();
    $$(".tl-fmts .chip").forEach((c) => c.classList.toggle("on", T.fmts.has(c.closest(".tl-fmts").dataset.group + ":" + c.dataset.f)));
  }
  T.fmts = new Set(["video:mp4", "audio:mp3", "image:jpg", "document:docx", "document:pdf"]);
  bind();
  poll();      // shows if tools are still working after the window was reloaded

  /** Files dropped or pasted on the window. Returns true when handled here. */
  function takeDrop(files) {
    if (T.view === "tools") { upload(files); return true; }
    const pics = files.filter((f) => /^image\//.test(f.type || ""));
    if (pics.length === 1 && files.length === 1) { Picture.take(pics[0]); return true; }
    return false;
  }
  return {
    takeDrop,
    onView(v) {
      T.view = v;
      if (v === "tools") poll();
      if (v === "accounts") loadAccounts();
      else { clearTimeout(A.t); if (A.shown) { InBrowser.hide(); A.shown = ""; } }
    },
  };
})();
