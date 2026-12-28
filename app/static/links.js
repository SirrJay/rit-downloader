/* Rit Downloader - "Many links": paste, drop or open a file with any number of links and download them in bulk.
   A line may end with a part of the video and / or a format:   https://youtu.be/xxxx 0:10:00-1:05:00 mp3 */
"use strict";
const Links = (() => {
  const SITES = "youtu\\.be|(?:www\\.|m\\.|music\\.)?youtube\\.com|(?:www\\.|vm\\.|vt\\.)?tiktok\\.com|(?:www\\.|web\\.|m\\.)?facebook\\.com|fb\\.watch|" +
    "(?:www\\.)?instagram\\.com|(?:www\\.)?vimeo\\.com|(?:www\\.|on\\.)?soundcloud\\.com|(?:www\\.)?rumble\\.com|(?:www\\.)?dailymotion\\.com";
  const FIND = new RegExp(`(?:https?:\\/\\/|www\\.)[^\\s"'<>\`|\\\\^{}]+|(?<![\\w./@-])(?:${SITES})\\/[^\\s"'<>\`|\\\\^{}]+`, "gi");
  const TIME = "\\d{1,3}(?::[0-5]?\\d){1,2}";
  const SPEC = new RegExp(`^(?:(${TIME})\\s*(?:-|–|—|to)\\s*(${TIME}))?[\\s,;|]*(audio|mp3|video|mp4)?$`, "i");
  const YT = /^https?:\/\/(?:(?:www\.|m\.|music\.)?youtube\.com\/(?:watch\?(?:[^#]*&)?v=|shorts\/|live\/|embed\/)|youtu\.be\/)([\w-]{11})(?![\w-])/i;
  const MAX = 1000;

  function tidy(u) {
    u = u.replace(/[.,;:!?*]+$/, "");
    for (const [a, b] of [["(", ")"], ["[", "]"]]) {       // "(see https://...)": drop a bracket that was never opened
      while (u.endsWith(b) && u.split(a).length < u.split(b).length) u = u.slice(0, -1).replace(/[.,;:!?*]+$/, "");
    }
    return /^https?:\/\//i.test(u) ? u : "https://" + u;
  }
  const keyOf = (u) => { const m = u.match(YT); return m ? "yt:" + m[1] : u.replace(/^https?:\/\/(www\.)?/i, "").replace(/#.*$/, "").replace(/\/$/, ""); };

  /** every link in any text (chat, e-mail, list, spreadsheet, web page) -> {links, dupes, over} */
  function parse(text) {
    const seen = new Set(), links = []; let dupes = 0;
    const html = /<a\s|<html/i.test(text);
    if (html) text = text.replace(/&amp;/g, "&");
    for (let line of text.split(/\r?\n/)) {
      // links glued together, or separated by commas only
      line = line.replace(/([\w/])[,;](?=https?:\/\/)/gi, "$1 ").replace(/(\w)(?=https?:\/\/)/gi, "$1 ");
      const hits = [...line.matchAll(FIND)];
      hits.forEach((m, i) => {
        const url = tidy(m[0]);
        try { if (!new URL(url).hostname.includes(".")) return; } catch { return; }
        const tail = line.slice(m.index + m[0].length, i + 1 < hits.length ? hits[i + 1].index : undefined).replace(/^[\s,;|"]+|[\s,;|"]+$/g, "");
        const sp = !html && tail ? tail.match(SPEC) : null;
        const l = { url };
        if (sp && sp[1]) {
          const a = parseTime(sp[1]), b = parseTime(sp[2]);
          if (b > a) l.section = `${hms(a)}-${hms(b)}`;
        }
        if (sp && sp[3]) l.mode = /audio|mp3/i.test(sp[3]) ? "audio" : "video";
        const k = `${keyOf(url)}|${l.section || ""}|${l.mode || ""}`;
        if (seen.has(k)) { dupes++; return; }
        seen.add(k); links.push(l);
      });
    }
    return { links: links.slice(0, MAX), dupes, over: Math.max(0, links.length - MAX) };
  }
  const isWhole = (u) => !YT.test(u) && (/[?&]list=/.test(u) || /youtube\.com\/(@|channel\/|c\/|user\/|playlist)/i.test(u));

  const box = () => $("#linksText");
  function count() {
    const { links, dupes, over } = parse(box().value);
    const bits = [box().value.trim() ? (links.length === 1 ? t("1 link found") : t("{n} links found", { n: links.length.toLocaleString() })) : ""];
    if (dupes) bits.push(t("Repeated links ignored: {n}", { n: dupes }));
    if (over) bits.push(t("only the first {n} are used", { n: MAX.toLocaleString() }));
    const parts = links.filter((l) => l.section).length; if (parts) bits.push(t("With a chosen part: {n}", { n: parts }));
    $("#linksCount").textContent = bits.filter(Boolean).join(" · ");
    ["#linksLoad", "#linksAll", "#linksLater"].forEach((s) => { $(s).disabled = !links.length; });
    try { localStorage.setItem("rit.links", box().value.slice(0, 300000)); } catch { /* storage full */ }
    return links;
  }
  /** put text into the box (below what is already there) and open the tab */
  function fill(text, replace = false) {
    showView("browse"); setKind("links");
    const old = box().value.trim();
    box().value = replace || !old ? text.trim() : old + "\n" + text.trim();
    const n = count().length;
    box().scrollTop = box().scrollHeight;
    if (!n) toast(t("No links were found in this text."), "bad");
    return n;
  }
  async function go(download, scheduleAt) {
    const links = count(); if (!links.length) return;
    const per = +$("#linksPer").value;
    const whole = links.filter((l) => isWhole(l.url)).length;
    if (download && !per && whole && !scheduleAt &&
      !confirmInline(t("Whole channels or playlists in your list: {n}. Every video in them will be downloaded.", { n: whole }))) return;
    const req = { kind: "links", links, per_link: per, tabs: ["videos", "streams"] };
    if (download) req.download = { options: barOptions(), schedule_at: scheduleAt || undefined };
    await startBrowse(req, true);
  }

  const STATE = { waiting: "Waiting", loading: "Loading...", ok: "Found", error: "Failed", stopped: "Stopped" };
  let open = false;
  function report() {
    const el = $("#linksReport"), r = S.kind === "links" ? S.links : null;
    el.classList.toggle("hidden", !r);
    if (!r) { el.innerHTML = ""; return; }
    const n = (s) => r.rows.filter((x) => x.state === s).length;
    const bad = n("error"), done = n("ok") + bad, total = r.rows.length;
    const bits = [t("{done} of {total} links checked", { done, total })];
    if (r.auto) {
      bits.push(t("{n} added to downloads", { n: r.auto.added }));
      if (r.auto.already) bits.push(t("{n} already downloaded (skipped)", { n: r.auto.already }));
      if (r.auto.queued) bits.push(t("({n} already in the list)", { n: r.auto.queued }));
    }
    const top = $(".lr-rows", el) ? $(".lr-rows", el).scrollTop : 0;
    el.innerHTML = `<div class="lr-head"><div class="lr-sum">${esc(bits.join(" · "))}${bad ? ` · <b class="bad">${esc(t("Failed links: {n}", { n: bad }))}</b>` : ""}
        <div class="bar"><i style="width:${total ? Math.round(100 * done / total) : 0}%"></i></div></div>
      <button class="btn ghost sm" data-lr="show">${esc(open ? t("Hide details") : t("Show details"))}</button>
      ${bad ? `<button class="btn sm" data-lr="retry">${esc(t("Try failed links again"))}</button><button class="btn ghost sm" data-lr="copy">${esc(t("Copy failed links"))}</button>` : ""}
      ${r.auto ? `<button class="btn sm primary" data-lr="dl">${esc(t("Open Downloads"))}</button>` : ""}</div>
      ${open ? `<div class="lr-rows">${r.rows.map((x) => `<div class="lr-row ${x.state}"><span class="st">${esc(t(STATE[x.state]))}</span>
        <div><div class="u" title="${esc(x.url)}">${esc(x.title || x.url)}</div>${x.title ? `<div class="muted small u">${esc(x.url)}</div>` : ""}${x.error ? `<div class="jerr">${esc(t(x.error))}</div>` : ""}</div>
        <span class="muted small">${x.count > 1 ? esc(t("{n} items", { n: x.count.toLocaleString() })) : ""}</span></div>`).join("")}</div>` : ""}`;
    if (open) $(".lr-rows", el).scrollTop = top;
  }
  const failed = () => {
    const bad = new Set(S.links.rows.filter((x) => x.state === "error").map((x) => x.url));
    return ((S.req && S.req.links) || []).filter((l) => bad.has(l.url));
  };

  async function files(list) {
    let text = "";
    for (const f of list) {
      if (f.size > 20 * 1024 * 1024 || /^(image|video|audio)\//.test(f.type)) { toast(t("{name} is not a list of links.", { name: f.name }), "bad"); continue; }
      const raw = new Uint8Array(await f.arrayBuffer());
      const enc = raw[0] === 0xff && raw[1] === 0xfe ? "utf-16le" : "utf-8";     // Windows "Unicode" text files
      const { links } = parse(new TextDecoder(enc).decode(raw));
      if (!links.length) { toast(t("No links were found in {name}.", { name: f.name }), "bad"); continue; }
      text += links.map((l) => [l.url, l.section, l.mode].filter(Boolean).join(" ")).join("\n") + "\n";
    }
    if (text) fill(text);
  }

  function bind() {
    box().value = localStorage.getItem("rit.links") || "";
    box().addEventListener("input", count);
    box().addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); go(false); } });
    $("#linksLoad").addEventListener("click", () => go(false));
    $("#linksAll").addEventListener("click", () => go(true));
    $("#linksLater").addEventListener("click", () => {
      const links = count(); if (links.length) openSchedule(t("{n} links found", { n: links.length }), (ts) => go(true, ts));
    });
    $("#linksClear").addEventListener("click", () => { box().value = ""; count(); box().focus(); });
    $("#linksFile").addEventListener("click", () => $("#linksPick").click());
    $("#linksPick").addEventListener("change", async (e) => { await files([...e.target.files]); e.target.value = ""; });
    $("#heroLinks").addEventListener("click", () => { setKind("links"); $("main").scrollTop = 0; });
    $("#linksReport").addEventListener("click", (e) => {
      const b = e.target.closest("[data-lr]"); if (!b) return;
      const a = b.dataset.lr;
      if (a === "show") { open = !open; report(); }
      if (a === "dl") showView("downloads");
      if (a === "copy") navigator.clipboard.writeText(failed().map((l) => l.url).join("\n")).then(() => toast(t("Copied"), "ok"));
      if (a === "retry") startBrowse({ ...S.req, links: failed() }, true);
    });
    // pasting several links into the normal search box opens them here
    $("#q").addEventListener("paste", (e) => {
      const text = e.clipboardData ? e.clipboardData.getData("text") : "";
      if (parse(text).links.length > 1) { e.preventDefault(); fill(text, true); }
    });
    // drop links or a list file anywhere on the window
    const types = (e) => [...((e.dataTransfer && e.dataTransfer.types) || [])];
    const usable = (e) => types(e).some((x) => x === "Files" || x === "text/uri-list" || x === "text/plain");
    const typing = (e) => !types(e).includes("Files") && e.target.closest && e.target.closest("input, textarea");
    const locked = () => !$("#authScreen").classList.contains("hidden");
    const mark = (on) => document.body.classList.toggle("dropping", on);
    document.addEventListener("dragover", (e) => { if (usable(e) && !typing(e)) { e.preventDefault(); mark(!locked()); } });
    document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) mark(false); });
    document.addEventListener("dragend", () => mark(false));
    document.addEventListener("drop", (e) => {
      mark(false);
      if (!usable(e) || typing(e)) return;
      e.preventDefault();
      if (locked()) return;
      if (e.dataTransfer.files.length && window.Tools && Tools.takeDrop([...e.dataTransfer.files])) return;   // Tools view, or pictures
      if (e.dataTransfer.files.length) { files([...e.dataTransfer.files]); return; }
      const text = e.dataTransfer.getData("text/uri-list") || e.dataTransfer.getData("text/plain");
      if (parse(text).links.length) fill(text);
    });
    document.addEventListener("langchange", () => { count(); report(); });
    count();
  }
  bind();
  return { parse, fill, report, isWhole };
})();
