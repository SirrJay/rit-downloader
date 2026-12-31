"""Core engine: searching / listing media and a threaded download queue built on yt-dlp."""
import json
import re
import os
import shutil
import string
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timezone

import fileget
import browserctl
import library
import partget
import paths
import picsearch
import sites
from paths import DATA, IS_MAC, IS_WIN

import yt_dlp
from yt_dlp.utils import DownloadCancelled

partget.install()
sites.install()

# bundled tools first on PATH (ffmpeg, ffprobe, deno)
for _d in (paths.USER_BIN, paths.BUNDLED_BIN):
    if os.path.isdir(_d):
        os.environ["PATH"] = _d + os.pathsep + os.environ.get("PATH", "")

SETTINGS_FILE = os.path.join(DATA, "settings.json")
JOBS_FILE = os.path.join(DATA, "jobs.json")
NOWINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# --------------------------------------------------------------------------- utils


def _usage(root, label=None):
    u = shutil.disk_usage(root)
    return {"drive": root, "label": label or root, "free_gb": round(u.free / 2**30, 1),
            "total_gb": round(u.total / 2**30, 1)}


def fixed_drives():
    """Local disks with free space (GB). Windows: fixed drive letters. macOS: mounted volumes."""
    out = []
    if IS_WIN:
        import ctypes
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            try:
                if ctypes.windll.kernel32.GetDriveTypeW(root) != 3:
                    continue
                out.append(_usage(root))
            except Exception:
                pass
    else:
        try:
            out.append(_usage(os.path.expanduser("~") + "/", "Home"))
        except Exception:
            pass
        vols = "/Volumes" if IS_MAC else "/media"
        try:
            for v in sorted(os.listdir(vols)):
                p = os.path.join(vols, v)
                if os.path.ismount(p) and os.path.realpath(p) != "/":
                    try:
                        out.append(_usage(p + "/", v))
                    except Exception:
                        pass
        except Exception:
            pass
    return out


def default_download_dir():
    home_dl = os.path.join(os.path.expanduser("~"), "Downloads", "Rit Downloads")
    if IS_WIN:
        drives = fixed_drives()
        sysdrive = (os.environ.get("SystemDrive", "C:") + "\\").upper()
        sysfree = next((d["free_gb"] for d in drives if d["drive"].upper() == sysdrive), 999)
        others = [d for d in drives if d["drive"].upper() != sysdrive]
        # If the system drive is getting full, prefer the roomiest other drive.
        if sysfree < 30 and others:
            best = max(others, key=lambda d: d["free_gb"])
            if best["free_gb"] > sysfree * 2:
                return os.path.join(best["drive"], "Rit Downloads")
    return home_dl


def free_space_gb(path):
    p = os.path.abspath(path)
    while p and not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    try:
        return round(shutil.disk_usage(p).free / 2**30, 1)
    except Exception:
        return None


def have_ffmpeg():
    return bool(paths.ffmpeg_dir())


def js_runtime_args():
    """yt-dlp needs a JavaScript runtime for YouTube. Prefer the bundled Deno, else Node."""
    for name in ("deno", "node"):
        p = paths.tool(name)
        if p:
            return ["--js-runtimes", f"{name}:{p}"]
    return []


# --------------------------------------------------------------------------- settings

DEFAULTS = {
    "download_dir": None,
    "concurrency": 2,
    "fragments": 4,
    "rate_limit": "",
    "sleep_interval": 1,
    "mode": "video",
    "video_quality": "1080",
    "video_container": "mp4",
    "video_codec": "compatible",
    "audio_format": "mp3",
    "audio_quality": "0",
    "embed_thumbnail": True,
    "embed_metadata": True,
    "embed_chapters": True,
    "subtitles": False,
    "auto_subs": False,
    "sub_langs": "en.*",
    "organize": "channel",
    "date_prefix": True,
    "archive": True,
    "redownload_deleted": False,
    "sync_hours": 12,
    "cookies_browser": "",
    "cookies_file": "",
    "proxy": "",
    "auto_retry": True,
    "min_free_gb": 2,
    "schedule_enabled": False,
    "schedule_start": "00:00",
    "schedule_end": "06:00",
    "after_done": "nothing",
    "notify_done": True,
    "normalize_audio": False,
    "min_minutes_sync": 0,
    "history_limit": 3000,
    "files_folder": "Software",
    "file_connections": 4,
    "watch_clipboard": False,
    "stream_quality": 720,
    "player_hwaccel": True,
    "resume_on_start": False,
    "wait_live": True,
    "watermark": "remove",         # TikTok and others: "remove" = the clean copy, "keep" = the copy with the logo
    "use_accounts": True,          # use the sign-ins made in the Accounts tab for those sites
    "accounts_refresh": 15,        # minutes: open sites reload by themselves when unused for this long (0 = never)
    "accounts_seen": [],           # sites signed in through Accounts (checked before a download needs them)
    "search_limit": 50,
    "theme": "dark",
    "language": "",
}


class Settings:
    def __init__(self):
        self.lock = threading.Lock()
        self.data = dict(DEFAULTS)
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                self.data.update(json.load(f))
        except Exception:
            pass
        if not self.data.get("download_dir"):
            self.data["download_dir"] = default_download_dir()
            self.save()

    def get(self):
        with self.lock:
            return dict(self.data)

    def update(self, changes):
        with self.lock:
            for k, v in changes.items():
                if k in DEFAULTS:
                    self.data[k] = v
        self.save()
        return self.get()

    def save(self):
        with self.lock:
            tmp = SETTINGS_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2)
            os.replace(tmp, SETTINGS_FILE)


settings = Settings()

# --------------------------------------------------------------------------- yt-dlp option building


_cookie_cache = {}
_cookie_lock = threading.Lock()
BROWSER_NAMES = {"chrome": "Chrome", "edge": "Microsoft Edge", "firefox": "Firefox", "brave": "Brave",
                 "opera": "Opera", "vivaldi": "Vivaldi", "chromium": "Chromium", "safari": "Safari"}


def cookie_source(s):
    if s.get("cookies_file"):
        return ("file", s["cookies_file"])
    if s.get("cookies_browser"):
        return ("browser", s["cookies_browser"])
    return None


def cookie_check(s, force=False):
    """Can the chosen sign-in source actually be read? Cached for 10 minutes.
    Returns None when sign-in is off, else {"ok", "kind", "name", "count", "youtube", "error"}."""
    src = cookie_source(s)
    if not src:
        return None
    with _cookie_lock:
        c = _cookie_cache.get(src)
        if c and not force and time.time() - c["ts"] < 600:
            return c
        kind, val = src
        name = os.path.basename(val) if kind == "file" else BROWSER_NAMES.get(val, val.title())
        res = {"ok": False, "kind": kind, "name": name, "count": 0, "youtube": 0, "error": "", "ts": time.time()}
        try:
            from yt_dlp.cookies import load_cookies
            if kind == "file" and not os.path.isfile(val):
                raise FileNotFoundError(val)
            ydl = yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "logger": _QuietLogger()})
            jar = load_cookies(val if kind == "file" else None, (val, None, None, None) if kind == "browser" else None, ydl)
            res["count"] = len(jar)
            res["youtube"] = sum(1 for ck in jar if "youtube" in (ck.domain or "") or "google" in (ck.domain or ""))
            res["ok"] = True
        except FileNotFoundError:
            res["error"] = "file_missing"
        except Exception as ex:
            m = str(ex).lower()
            res["error"] = "locked" if ("could not copy" in m or "locked" in m or "permission" in m) else \
                ("decrypt" if "decrypt" in m or "dpapi" in m or "app-bound" in m else "unreadable")
        _cookie_cache[src] = res
        return res


def cookie_failed(s):
    """Called when a download hit a cookie error mid-way: remember it so later downloads skip the sign-in."""
    src = cookie_source(s)
    if src:
        with _cookie_lock:
            c = _cookie_cache.get(src) or {"kind": src[0], "name": src[1], "count": 0, "youtube": 0}
            c.update({"ok": False, "error": c.get("error") or "locked", "ts": time.time()})
            _cookie_cache[src] = c


def is_cookie_error(msg):
    m = str(msg or "").lower()
    return "cookie" in m and ("could not copy" in m or "failed to load" in m or "decrypt" in m
                              or "database" in m or "could not find" in m)


def cookie_args(s, no_cookies=False):
    if no_cookies:
        return []
    st = cookie_check(s)
    if not st or not st["ok"]:
        return []                      # unreadable sign-in: continue without it instead of failing
    kind, val = cookie_source(s)
    return ["--cookies", val] if kind == "file" else ["--cookies-from-browser", val]


def base_args(s, no_cookies=False):
    # --remote-components lets yt-dlp fetch a newer YouTube challenge solver from GitHub
    # if the bundled one is out of date.
    a = js_runtime_args() + ["--remote-components", "ejs:github", "--no-color"]
    ff = paths.ffmpeg_dir()
    if ff:
        a += ["--ffmpeg-location", ff]
    if s.get("proxy"):
        a += ["--proxy", str(s["proxy"]).strip()]
    return a + cookie_args(s, no_cookies)


def file_name_template(s, section=None):
    if section:
        tag = re.sub(r"[^0-9.-]", ".", section)
        name = f"%(title).140B [%(id)s] (part {tag}).%(ext)s"   # never mistaken for the full video
    else:
        name = "%(title).150B [%(id)s].%(ext)s"
    if s.get("date_prefix"):
        name = "%(upload_date>%Y-%m-%d&{} - |)s" + name
    return name


def build_download_args(s, group=None, format_id=None, no_cookies=False, section=None):
    a = base_args(s, no_cookies)
    if section:
        a += ["--download-sections", "*" + section]
    a += ["--no-playlist", "--retries", "10", "--fragment-retries", "10",
          "--concurrent-fragments", str(int(s.get("fragments") or 1))]
    if s.get("rate_limit"):
        a += ["--limit-rate", str(s["rate_limit"])]

    # ---- output location / naming (the folder is chosen per video in Manager._run)
    a += ["-P", s["download_dir"], "-o", file_name_template(s)]

    meta_ok = True
    if s.get("mode") == "audio":
        fmt = s.get("audio_format") or "mp3"
        sort = {"m4a": "acodec:m4a", "aac": "acodec:m4a", "opus": "acodec:opus",
                "ogg": "acodec:opus"}.get(fmt)
        a += ["-f", format_id or "ba/b"]
        if sort and not format_id:
            a += ["-S", sort]
        a += ["-x", "--audio-format", "best" if fmt == "original" else
              ("vorbis" if fmt == "ogg" else fmt)]
        q = str(s.get("audio_quality") or "0")
        a += ["--audio-quality", q if q == "0" else q + "K"]
        if s.get("normalize_audio") and fmt != "original":
            # even out loud / quiet parts (great for sermons recorded live)
            a += ["--postprocessor-args", "ExtractAudio+ffmpeg_o:-af loudnorm=I=-16:TP=-1.5:LRA=11"]
        thumb_ok = fmt not in ("wav", "aac")
        if s.get("subtitles"):
            a += ["--write-subs", "--sub-langs", s.get("sub_langs") or "en.*", "--convert-subs", "srt"]
            if s.get("auto_subs"):
                a += ["--write-auto-subs"]
    else:
        q = str(s.get("video_quality") or "best")
        cont = s.get("video_container") or "mp4"
        sort = []
        if q != "best":
            sort.append(f"res:{q}")
        if cont == "webm":
            sort += ["vcodec:vp9", "res", "fps", "acodec:opus"]
        elif s.get("video_codec") == "compatible":
            # picture size before sound format: otherwise a small ready-made 360p file with AAC sound beats 1080p
            sort += ["vcodec:h264", "res", "fps", "acodec:m4a"]
        if format_id:
            a += ["-f", f"{format_id}+ba/{format_id}"]
        elif s.get("video_codec") == "compatible" and cont != "webm":
            # never HEVC/H.265 in "most compatible" mode - it does not play on many PCs, phones and TVs
            nohevc = "[vcodec!^=hev][vcodec!^=hvc][vcodec!^=h265]"
            a += ["-f", f"bv*{nohevc}+ba/b{nohevc}/bv*+ba/b"]
        else:
            a += ["-f", "bv*+ba/b"]
        if sort:
            a += ["-S", ",".join(sort)]
        if cont in ("mp4", "mkv"):
            a += ["--merge-output-format", cont, "--remux-video", cont]
        elif cont == "webm":
            a += ["--merge-output-format", "webm/mkv"]
        else:  # mov / avi need re-encoding
            a += ["--merge-output-format", "mkv", "--recode-video", cont]
        thumb_ok = cont in ("mp4", "mkv", "mov")
        if s.get("subtitles"):
            a += ["--write-subs", "--sub-langs", s.get("sub_langs") or "en.*"]
            if s.get("auto_subs"):
                a += ["--write-auto-subs"]
            if cont in ("mp4", "mkv", "webm", "mov"):
                a += ["--embed-subs"]
        if s.get("embed_chapters"):
            a += ["--embed-chapters"]
    if s.get("watermark") == "keep" and s.get("mode") != "audio" and not format_id:
        i = a.index("-f")
        a[i + 1] = "b[format_note*=atermark]/" + a[i + 1]     # the site's copy with its logo, when it offers one
    if s.get("embed_thumbnail") and thumb_ok:
        a += ["--embed-thumbnail"]
    if s.get("embed_metadata") and meta_ok:
        a += ["--embed-metadata"]
    return a


def ydl_opts_from_args(args):
    opts = yt_dlp.parse_options(args).ydl_opts
    opts["ignoreerrors"] = False  # surface real errors instead of returning None
    return opts


# --------------------------------------------------------------------------- browsing / search

SEARCH_PREFIX = {
    "youtube": "ytsearch",
    "youtube_new": "ytsearchdate",
    "soundcloud": "scsearch",
    "bilibili": "bilisearch",
    "niconico": "nicosearch",
}
YT_FILTER = {"channels": "EgIQAg%3D%3D", "playlists": "EgIQAw%3D%3D"}
YT_TABS = {"videos": "/videos", "streams": "/streams", "shorts": "/shorts", "podcasts": "/podcasts"}


def _thumb(e):
    if (e.get("ie_key") == "Youtube" or e.get("extractor_key") == "Youtube") and e.get("id"):
        return f"https://i.ytimg.com/vi/{e['id']}/mqdefault.jpg"
    if e.get("thumbnail"):
        t = e["thumbnail"]
    else:
        ths = [t for t in (e.get("thumbnails") or []) if t.get("url")]
        if not ths:
            return ""
        mid = [t for t in ths if 200 <= (t.get("width") or 0) <= 720]
        t = (mid or ths)[-1]["url"]
    return "https:" + t if t.startswith("//") else t


def _date(e):
    d = e.get("upload_date") or e.get("release_date")
    if not d and e.get("timestamp"):
        try:
            d = datetime.fromtimestamp(e["timestamp"], timezone.utc).strftime("%Y%m%d")
        except Exception:
            d = None
    return d


def normalize(e, tab=None):
    ie = e.get("ie_key") or e.get("extractor_key") or ""
    url = e.get("webpage_url") or e.get("url") or ""
    eid = e.get("id") or url
    kind = "video"
    if e.get("_type") == "playlist" or ie in ("YoutubeTab",):
        if "/channel/" in url or "/@" in url or (eid or "").startswith("UC"):
            kind = "channel"
        else:
            kind = "playlist"
    if ie == "Youtube" and e.get("id") and not url.startswith("http"):
        url = f"https://www.youtube.com/watch?v={e['id']}"
    title = e.get("title") or e.get("fulltitle") or url
    return {
        "id": f"{ie}:{eid}",
        "vid": e.get("id"),
        "url": url,
        "title": title,
        "duration": e.get("duration"),
        "channel": e.get("channel") or e.get("uploader") or "",
        "channel_id": e.get("channel_id") or (e.get("uploader_id") if str(e.get("uploader_id") or "").startswith("UC") else None),
        "channel_url": e.get("channel_url") or e.get("uploader_url") or "",
        "views": e.get("view_count"),
        "date": _date(e),
        "kind": kind,
        "followers": e.get("channel_follower_count"),
        "count": e.get("playlist_count"),
        "live": e.get("live_status"),
        "thumb": _thumb(e),
        "desc": (e.get("description") or "")[:240],
        "tab": tab,
        "site": ie,
    }


def is_yt_channel(url):
    u = url.lower()
    if "youtube.com" not in u:
        return False
    if "/playlist" in u or "watch?" in u or "/shorts/" in u:
        return False
    return any(p in u for p in ("/@", "/channel/", "/c/", "/user/"))


def channel_base(url):
    u = url.split("?")[0].rstrip("/")
    for t in ("/videos", "/streams", "/shorts", "/podcasts", "/featured", "/playlists", "/live", "/releases"):
        if u.lower().endswith(t):
            return u[: -len(t)]
    return u


def _avatar(info):
    ths = [t for t in (info.get("thumbnails") or []) if t.get("url")]
    sq = [t for t in ths if t.get("id") == "avatar_uncropped" or (t.get("width") and t.get("width") == t.get("height"))]
    t = (sq or [None])[-1]
    if not t:
        return ""
    u = t["url"]
    return "https:" + u if u.startswith("//") else u


def annotate(entries):
    """Mark entries the library already has: e['dl'] = {'audio': bool, 'video': bool}."""
    vids = [e.get("vid") for e in entries if e.get("kind") == "video" and e.get("vid")]
    if not vids:
        return entries
    st = library.status_map(vids, settings.get().get("redownload_deleted"))
    for e in entries:
        if e.get("kind") == "video":
            e["dl"] = st.get(e.get("vid"), {"audio": False, "video": False})
    return entries


def channel_info(ch):
    """Browse-header info for a channel being listed, merged with what the library knows."""
    known = library.get_channel(ch["id"]) or library.get_channel("name:" + (ch.get("name") or "")) or {}
    if known and (not known.get("url") or known["channel_id"].startswith("name:")):
        library.upsert_channel(ch["id"], ch["name"], url=ch["url"], thumb=ch.get("thumb") or None)
        known = library.get_channel(ch["id"]) or known
    return {**ch, "tracked": bool(known.get("tracked")), "auto": bool(known.get("auto")),
            "folder": known.get("folder"), "key": ch["id"]}


class Browse:
    def __init__(self, req):
        self.id = uuid.uuid4().hex[:10]
        self.req = req
        self.title = ""
        self.entries = []
        self.seen = set()
        self.done = False
        self.error = None
        self.cancel = False
        self.status = "Starting..."
        self.max = int(req.get("max") or 0)
        self.links = None        # bulk links: one report line per pasted link
        self.auto = None         # bulk links, "Download all now": how many were added / skipped so far
        self.channel = None      # set when listing a channel: {id, name, url, thumb}
        self.lock = threading.Lock()

    def add(self, item):
        with self.lock:
            if item["id"] in self.seen:
                return False
            self.seen.add(item["id"])
            self.entries.append(item)
            return True

    def snapshot(self, since):
        with self.lock:
            new = self.entries[since:]
            snap = {"id": self.id, "title": self.title, "entries": new,
                    "total": len(self.entries), "done": self.done, "error": self.error,
                    "status": self.status}
            if getattr(self, "picture", None):
                snap["picture"] = self.picture
            if self.links is not None:
                snap["links"] = [dict(x) for x in self.links]
                snap["auto"] = dict(self.auto) if self.auto else None
        annotate(new)
        if self.channel:
            snap["channel"] = channel_info(self.channel)
        return snap


browses = {}


def start_browse(req):
    b = Browse(req)
    browses[b.id] = b
    # keep memory bounded
    if len(browses) > 20:
        for k in [k for k in list(browses)[:-20] if browses[k].done]:   # never one that is still loading
            browses.pop(k, None)
    threading.Thread(target=_run_browse, args=(b,), daemon=True).start()
    return b.id


def _iter_entries(b, ydl, url, tab=None, depth=0):
    info = ydl.extract_info(url, download=False, process=False)
    hops = 0
    while info.get("_type") == "url" and hops < 3:
        info = ydl.extract_info(info["url"], download=False, process=False,
                                ie_key=info.get("ie_key"))
        hops += 1
    if not b.title:
        b.title = info.get("title") or info.get("channel") or ""
    if b.req.get("kind") == "url" and info.get("channel_id") and not b.channel and is_yt_channel(url):
        b.channel = {"id": info.get("channel_id"), "name": info.get("channel") or info.get("uploader") or "",
                     "url": channel_base(info.get("channel_url") or url), "thumb": _avatar(info)}
    if info.get("_type") in ("playlist", "multi_video"):
        for e in info.get("entries") or []:
            if b.cancel:
                return
            if e is None:
                continue
            if b.max and len(b.entries) >= b.max:
                return
            item = normalize(e, tab)
            if info.get("_type") == "playlist" and b.req.get("kind") == "url" and b.channel:
                item["channel"] = item["channel"] or b.channel["name"]
                item["channel_id"] = item["channel_id"] or b.channel["id"]
                item["channel_url"] = item["channel_url"] or b.channel["url"]
            # A channel's home page lists its tabs as nested playlists -> expand once
            if item["kind"] != "video" and depth == 0 and b.req.get("kind") == "url" \
                    and any(item["url"].rstrip("/").endswith(t) for t in YT_TABS.values()):
                _iter_entries(b, ydl, item["url"], item["url"].rstrip("/").rsplit("/", 1)[-1], depth + 1)
                continue
            b.add(item)
            b.status = f"Loaded {len(b.entries)}..."
    else:
        b.add(normalize(info, tab))


_MEDIA_IE = None


def has_media_extractor(url):
    """True if a specific yt-dlp extractor (not the generic one) handles this link."""
    global _MEDIA_IE
    if _MEDIA_IE is None:
        from yt_dlp.extractor import gen_extractor_classes
        _MEDIA_IE = []
        for ie in gen_extractor_classes():
            try:
                if ie.ie_key() != "Generic" and ie.working():
                    _MEDIA_IE.append(ie)
            except Exception:
                continue
    for ie in _MEDIA_IE:
        try:
            if ie.suitable(url):
                return True
        except Exception:
            continue
    return False


def file_entry(info, text=""):
    name = info.get("name") or "download"
    return {"id": "file:" + info["url"], "kind": "file", "url": info["url"], "title": name, "vid": None,
            "size": info.get("size"), "mime": info.get("mime", ""), "ext": info.get("ext") or fileget.ext_of(name),
            "executable": bool(info.get("executable")), "host": info.get("host", ""), "text": text,
            "channel": info.get("host", ""), "thumb": "", "duration": None, "date": None}


def browse_file_link(b, url):
    """Handle a pasted non-video link. Returns True when it was handled as a file / page with files."""
    try:
        info = fileget.probe(url)
    except Exception:
        return False
    if info["is_file"]:
        b.title = info["name"]
        b.add(file_entry(info))
        b.status = "1 file"
        return True
    if info["html"]:
        try:
            page = fileget.scan_page(info["final_url"] or url)
        except Exception:
            return False
        if page["links"]:
            b.title = page["title"]
            b.page_url = page["final_url"]
            for l in page["links"]:
                b.add(file_entry({"url": l["url"], "name": l["name"], "ext": l["ext"], "executable": l["executable"],
                                  "host": l["host"]}, l["text"]))
            b.status = f"{len(page['links'])} files"
            # the page might also contain videos: let yt-dlp try as well (failures are ignored)
            return not looks_like_video_page(page)
    return False


def looks_like_video_page(page):
    return False


MAX_LINKS = 1000
_YT_VIDEO = re.compile(r"^https?://(?:(?:www\.|m\.|music\.)?youtube\.com/(?:watch\?(?:[^#]*&)?v=|shorts/|live/|embed/)|youtu\.be/)"
                       r"([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])", re.I)


def yt_video_id(url):
    m = _YT_VIDEO.match(url or "")
    return m.group(1) if m else None


def quick_lookup(vid):
    """Title and channel of a YouTube video in one small request (no length). None if YouTube refuses."""
    url = f"https://www.youtube.com/watch?v={vid}"
    try:
        with _urlopen("https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe=""), 12) as r:
            d = json.load(r)
    except Exception:
        return None
    return normalize({"ie_key": "Youtube", "id": vid, "url": url, "title": d.get("title"),
                      "channel": d.get("author_name"), "channel_url": d.get("author_url")})


def job_item(e):
    """Turn a listed entry into a download request (the same fields the interface sends)."""
    if e.get("kind") == "file":
        return {"kind": "file", "url": e["url"], "title": e["title"], "host": e.get("host"), "referrer": e.get("link")}
    return {k: e.get(k) for k in ("url", "title", "thumb", "channel", "duration", "vid", "site", "channel_id",
                                  "section", "mode", "group")}


def _run_links(b):
    """Bulk links: look up every pasted link (a few at a time) and list the results in the pasted order.
    req: links [{url, section?, mode?}], per_link (0 = everything in channels / playlists),
         download {options, schedule_at}: also queue everything as soon as it is found."""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as Waiting
    links = []
    for x in (b.req.get("links") or [])[:MAX_LINKS]:
        x = {"url": x} if isinstance(x, str) else x
        u = str(x.get("url") or "").strip()
        if re.match(r"^https?://", u, re.I):
            links.append({**x, "url": u})
    b.links = [{"url": x["url"], "state": "waiting", "count": 0, "title": "", "error": None} for x in links]
    b.title = "Links"
    dl = b.req.get("download")
    if dl:
        b.auto = {"added": 0, "already": 0, "queued": 0}
    batch, subs = time.time(), {}
    # many full look-ups in a row make YouTube ask "are you a robot?", so longer lists use the light one
    quick = sum(1 for x in links if yt_video_id(x["url"])) > 5
    seen_vids, vid_locks = {}, {}
    for x in links:
        vid_locks.setdefault(yt_video_id(x["url"]), threading.Lock())

    def look(i):
        if b.cancel:
            return None
        b.links[i]["state"] = "loading"
        url, vid = links[i]["url"], yt_video_id(links[i]["url"])
        sub = subs[i] = Browse({"kind": "url", "query": url, "tabs": b.req.get("tabs") or ["videos", "streams"],
                                "max": int(b.req.get("per_link") or 0)})
        if vid:
            # a video link that also names a playlist (&list=...) means just that video here
            sub.req["query"] = f"https://www.youtube.com/watch?v={vid}"
            with vid_locks[vid]:             # the same video on several lines is looked up once
                e = seen_vids.get(vid) or (quick_lookup(vid) if quick else None)
                if not e:
                    _run_browse(sub)
                    if not sub.entries and sub.error in BUSY_ERRORS:
                        e = quick_lookup(vid)     # robot check or limit: the title is enough to list and queue it
                    elif sub.entries:
                        seen_vids[vid] = dict(sub.entries[0])
                if e:
                    seen_vids[vid] = e
                    sub.error = None
                    sub.add(dict(e))
            return sub
        _run_browse(sub)
        return sub

    pool = ThreadPoolExecutor(max_workers=4)
    try:
        futures = [pool.submit(look, i) for i in range(len(links))]
        for i, fut in enumerate(futures):
            sub = None
            while not b.cancel:
                try:
                    sub = fut.result(timeout=0.5)
                    break
                except Waiting:
                    continue
                except Exception as ex:
                    b.links[i].update(state="error", error=clean_error(ex))
                    break
            if b.cancel:
                break
            if sub is None:
                continue
            spec, row = links[i], b.links[i]
            entries = list(sub.entries)
            single = len(entries) == 1 and entries[0].get("kind") == "video"
            fresh = []
            for e in entries:
                e = {**e, "link": spec["url"]}
                if spec.get("mode") in ("audio", "video") and e.get("kind") == "video":
                    e["mode"] = spec["mode"]
                if spec.get("section") and single:
                    e["section"] = spec["section"]
                if e.get("mode") or e.get("section"):
                    e["id"] += f"#{e.get('mode') or ''}#{e.get('section') or ''}"
                if not single and sub.title and e.get("kind") == "video":
                    e["group"] = sub.title
                if b.add(e):
                    fresh.append(e)
            row.update(count=len(entries), title=entries[0]["title"] if len(entries) == 1 else sub.title)
            if not entries:
                row.update(state="error", error=sub.error or "No videos or downloadable files were found at this link.")
            else:
                row["state"] = "ok"
            if dl and fresh:
                items = [job_item(e) for e in fresh if e.get("kind") in ("video", "file")]
                r = manager.add(items, dl.get("options"), schedule_at=dl.get("schedule_at"), batch=batch)
                for k in b.auto:
                    b.auto[k] += r[k]
            b.status = f"{i + 1} / {len(links)}"
        if b.cancel:
            for sub in list(subs.values()):
                sub.cancel = True
            for row in b.links:
                if row["state"] in ("waiting", "loading"):
                    row["state"] = "stopped"
            b.status = "Stopped"
        if not links:
            b.error = "No links were found in this text."
    except Exception as ex:
        b.error = clean_error(ex)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        b.done = True


def _run_browse(b):
    s = settings.get()
    req = b.req
    kind = req.get("kind", "search")
    if kind == "links":
        return _run_links(b)
    if kind == "picture":
        return _run_picture(b)
    q = (req.get("query") or "").strip()
    limit = int(req.get("limit") or s.get("search_limit") or 50)
    platform = req.get("platform", "youtube")
    opts = ydl_opts_from_args(base_args(s) + [
        "--flat-playlist", "--extractor-args", "youtubetab:approximate_date"])
    opts.update({"quiet": True, "no_warnings": True, "skip_download": True,
                 "extract_flat": "in_playlist", "logger": _QuietLogger()})
    if kind == "url":
        account_cookies(s, q, opts)
    try:
        urls = []
        if kind == "search":
            prefix = SEARCH_PREFIX.get(platform, "ytsearch")
            urls = [(f"{prefix}{limit}:{q}", None)]
            b.title = f'Search: "{q}"'
        elif kind in ("channels", "playlists"):
            from urllib.parse import quote_plus
            urls = [(f"https://www.youtube.com/results?search_query={quote_plus(q)}&sp={YT_FILTER[kind]}", None)]
            b.title = f'{kind.title()} matching "{q}"'
            b.max = limit
        else:  # url / channel listing
            b.max = int(req.get("max") or 0)
            if re.search(r"[?&]list=RD", q) and not b.max:
                b.max = 200          # YouTube "Mix" lists never end
            if is_yt_channel(q):
                base = channel_base(q)
                tabs = req.get("tabs") or ["videos"]
                if "all" in tabs:
                    tabs = ["videos", "streams"]
                urls = [(base + YT_TABS[t], t) for t in tabs if t in YT_TABS]
            else:
                urls = [(q, None)]
                if not has_media_extractor(q):
                    # not a known video site: it may be a direct file link or a software download page
                    if browse_file_link(b, q):
                        return
        with yt_dlp.YoutubeDL(opts) as ydl:
            for u, tab in urls:
                if b.cancel:
                    break
                b.status = f"Loading {tab or ''}..."
                try:
                    _iter_entries(b, ydl, u, tab)
                except Exception as ex:
                    # a missing tab (e.g. channel without live streams) shouldn't kill the whole load
                    if len(urls) > 1:
                        continue
                    raise ex
        if kind == "url" and len(urls) and is_yt_channel(q) and b.title:
            b.title = b.title.replace(" - Videos", "").replace(" - Live", "")
        b.status = "Stopped" if b.cancel else f"{len(b.entries)} items"
    except Exception as ex:
        if b.entries and any(e.get("kind") == "file" for e in b.entries):
            b.status = f"{len(b.entries)} files"
        else:
            b.error = clean_error(ex)
            b.status = "Error"
    finally:
        b.done = True


def account_cookies(s, url, opts, no_cookies=False):
    """Use the sign-in made in the Accounts tab for this site, unless the user chose another sign-in in Settings."""
    if no_cookies or not s.get("use_accounts", True) or opts.get("cookiefile") or opts.get("cookiesfrombrowser"):
        return
    site = browserctl.site_for(url)
    if not site or site not in (s.get("accounts_seen") or []):
        return
    try:
        path = os.path.join(browserctl.PROFILE, f"cookies-{site}.txt")
        dom = browserctl.SITES[site][2]
        if browserctl.cookies_file(path, [dom] + (["twitter.com"] if site == "x" else ["google.com"] if site == "youtube" else [])):
            opts["cookiefile"] = path
    except Exception as ex:
        print("account sign-in:", ex, file=sys.stderr)


def _run_picture(b):
    """Search by picture: read its text, search, then put the videos whose thumbnail matches the picture first."""
    b.title = "Results for your picture"
    try:
        path = picsearch.path_of(b.req.get("image"))
        if not path:
            raise RuntimeError("The picture could not be read. Try another one.")
        b.status = "Reading the text in the picture..."
        lines = picsearch.read_text(path)
        q, links, handle = picsearch.build_query(lines)
        if (b.req.get("query") or "").strip():        # the words were changed by the user: search for those
            q, links = b.req["query"].strip()[:200], []
        b.picture = {"query": q, "links": links, "text": [x["t"] for x in lines][:40], "image": b.req.get("image")}
        if b.cancel:
            return
        if links and not q:
            sub = Browse({"kind": "links", "links": [{"url": u} for u in links[:20]]})
        elif q:
            sub = Browse({"kind": "search", "query": q, "platform": b.req.get("platform") or "youtube",
                          "limit": int(b.req.get("limit") or 30)})
        else:
            b.error = "No text was found in this picture. Try Google Lens, or a picture that shows the title."
            return
        b.status = "Searching..."
        _run_browse(sub)
        entries = list(sub.entries)
        if links and q:                      # a link in the picture: that video first
            lb = Browse({"kind": "links", "links": [{"url": u} for u in links[:5]]})
            _run_browse(lb)
            entries = [{**e, "match": 1.0} for e in lb.entries if e.get("kind") == "video"] + entries
        b.status = "Comparing the pictures..."
        sims = picsearch.similarity(path, [e.get("thumb") for e in entries if e.get("kind") == "video" and "match" not in e])
        for e in entries:
            if "match" not in e:
                e["match"] = round(sims.get(e.get("thumb"), 0.0), 2)
        order = sorted(range(len(entries)), key=lambda i: (-(entries[i]["match"] >= 0.45) * entries[i]["match"], i))
        for i in order:
            b.add(entries[i])
        if not entries:
            b.error = sub.error or "Nothing was found for the text in this picture."
    except Exception as ex:
        b.error = clean_error(ex)
    finally:
        b.done = True


class _QuietLogger:
    def debug(self, msg):
        pass

    info = debug
    warning = debug

    def error(self, msg):
        pass


def clean_error(ex):
    msg = str(ex)
    msg = msg.replace("\x1b[0;31mERROR:\x1b[0m ", "").replace("ERROR: ", "")
    code, friendly = classify_error(msg)
    return friendly if code != "other" else msg.strip()[:600]


# (code, friendly message) - the messages are translated in the interface
WHOLE = ("This link is a whole channel or playlist. Open it in Browse (Paste a link) and choose the videos you want, "
         "so nothing is downloaded that you did not choose.")
ERROR_RULES = [
    ("whole", (WHOLE,), WHOLE),
    ("incomplete", (partget.INCOMPLETE,),
     "The video site stopped sending this part before it was complete. The app will try again automatically."),
    ("part", ("starts after the end",), "The chosen part starts after the end of this video."),
    ("cookies", ("could not copy chrome cookie", "could not copy", "failed to load cookies", "failed to decrypt"),
     "Your browser sign-in could not be read. Downloads now continue without it. See Settings > Sign-in."),
    ("bot", ("not a bot", "confirm you're not", "confirm you’re not"),
     "YouTube asked to confirm you're not a robot. The app will try again later. A longer pause between downloads, or a sign-in, helps."),
    ("ratelimit", ("http error 429", "too many requests", "rate-limit", "rate limit"),
     "YouTube is limiting downloads for now. The app will try again automatically."),
    ("format", ("requested format is not available", "format is not available"),
     "The chosen quality is not available for this video. Pick another quality."),
    ("private", ("private video", "video is private"), "This video is private."),
    ("members", ("members-only", "join this channel", "members only"),
     "This video is only for channel members. It needs a sign-in from an account with access."),
    ("age", ("confirm your age", "age-restricted", "age restricted", "inappropriate for some users"),
     "This video is age-restricted. It needs a sign-in (Settings > Sign-in)."),
    ("upcoming", ("premieres in", "will begin in", "live event will begin", "is_upcoming", "this live event"),
     "This live stream has not started yet."),
    ("live", ("is live now", "currently live"), "This video is live right now. Try again after the stream ends."),
    ("geo", ("not available in your country", "geo restrict", "geo-restrict", "blocked it in your country"),
     "This video is not available in your country."),
    ("unavailable", ("video unavailable", "video is unavailable", "has been removed", "not available", "does not exist", "account associated"),
     "This video is unavailable or was removed."),
    ("disk", ("no space left", "errno 28", "disk full", "not enough space"), "The disk is full."),
    ("blocked", ("403 client error", "forbidden for url", "http error 403"),
     "This website blocks automatic downloads. Open it in your browser, right-click the download button, choose Copy link, and paste that link here."),
    ("unsupported", ("unsupported url", "no video formats found", "no video could be found"),
     "No videos or downloadable files were found at this link."),
    ("ffmpeg", ("ffmpeg not found", "ffprobe not found", "ffmpeg is not installed"),
     "Video tools (ffmpeg) are missing. Use Settings > Repair."),
    ("network", ("getaddrinfo", "timed out", "timeout", "connection reset", "connection aborted", "errno 11001",
                 "remote end closed", "network is unreachable", "temporary failure", "unable to download webpage",
                 "connection refused", "ssl", "incompleteread", "read error"),
     "Network problem. The app will try again automatically."),
]
RETRYABLE = {"incomplete": 20, "network": 30, "ratelimit": 180, "bot": 600}
BUSY_ERRORS = {friendly for code, _, friendly in ERROR_RULES if code in ("ratelimit", "bot")}


def classify_error(msg):
    m = str(msg or "").lower()
    for code, needles, friendly in ERROR_RULES:
        if any(nd in m for nd in needles):
            return code, friendly
    return "other", str(msg or "").strip()[:600]


# --------------------------------------------------------------------------- formats (quality list)


def get_formats(url):
    s = settings.get()
    opts = ydl_opts_from_args(base_args(s) + ["--no-playlist"])
    opts.update({"quiet": True, "no_warnings": True, "skip_download": True, "logger": _QuietLogger()})
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    dur = info.get("duration") or 0
    video, audio = [], []
    best_audio_size = 0
    for f in info.get("formats") or []:
        if f.get("format_note") == "storyboard" or f.get("ext") == "mhtml":
            continue
        size = f.get("filesize") or f.get("filesize_approx")
        if not size and f.get("tbr") and dur:
            size = int(f["tbr"] * 1000 / 8 * dur)
        vc, ac = f.get("vcodec") or "none", f.get("acodec") or "none"
        row = {"id": f.get("format_id"), "ext": f.get("ext"), "height": f.get("height"),
               "width": f.get("width"), "fps": f.get("fps"), "vcodec": vc.split(".")[0],
               "acodec": ac.split(".")[0], "abr": f.get("abr"), "tbr": f.get("tbr"),
               "size": size, "note": f.get("format_note") or "", "lang": f.get("language"),
               "proto": f.get("protocol")}
        if vc != "none":
            row["has_audio"] = ac != "none"
            video.append(row)
        elif ac != "none":
            audio.append(row)
            if size and (f.get("abr") or 0) >= max((a.get("abr") or 0) for a in audio):
                best_audio_size = size
    fam = lambda c: {"avc1": "h264", "vp09": "vp9", "av01": "av1", "hev1": "h265", "hvc1": "h265"}.get(c, c)
    for v in video:
        v["vcodec"] = fam(v["vcodec"])
    direct = {(v["height"], v["vcodec"]) for v in video if not (v["proto"] or "").startswith("m3u8")}
    video = [v for v in video if not ((v["proto"] or "").startswith("m3u8") and (v["height"], v["vcodec"]) in direct)]
    audio = [a for a in audio if not str(a["id"]).endswith("-drc")]
    for v in video:
        if not v["has_audio"] and v["size"]:
            v["size_total"] = v["size"] + best_audio_size
        else:
            v["size_total"] = v["size"]
    video.sort(key=lambda r: ((r["height"] or 0), (r["fps"] or 0), (r["tbr"] or 0)), reverse=True)
    audio.sort(key=lambda r: ((r["abr"] or r["tbr"] or 0)), reverse=True)
    return {"title": info.get("title"), "duration": dur, "channel": info.get("channel") or info.get("uploader"),
            "thumb": info.get("thumbnail"), "url": info.get("webpage_url") or url,
            "video": video, "audio": audio, "date": info.get("upload_date")}


# --------------------------------------------------------------------------- download queue


class Job:
    FIELDS = ("id", "url", "title", "thumb", "group", "format_id", "opts", "status", "percent",
              "speed", "eta", "downloaded", "total", "stage", "filepath", "error", "created",
              "finished", "channel", "duration", "vid", "site", "channel_id", "force",
              "section", "attempts", "retry_at", "error_raw", "batch", "seq", "kind", "sha256", "referrer",
              "scheduled_at")

    def __init__(self, url, title="", thumb="", group=None, format_id=None, opts=None,
                 channel="", duration=None):
        self.id = uuid.uuid4().hex[:12]
        self.url, self.title, self.thumb, self.group = url, title or url, thumb, group
        self.format_id, self.opts = format_id, opts or {}
        self.channel, self.duration = channel, duration
        self.status = "queued"  # queued|running|done|skipped|error|canceled|paused
        self.percent = 0.0
        self.speed = self.eta = self.downloaded = self.total = None
        self.stage = ""
        self.filepath = None
        self.error = None
        self.created = time.time()
        self.finished = None
        self.stop_reason = None  # 'cancel' | 'pause'
        self.vid = self.site = self.channel_id = None
        self.force = False
        self.section = None          # "HH:MM:SS-HH:MM:SS" = download only that part
        self.batch = time.time()     # newest request is downloaded first
        self.seq = 0                 # order inside a request
        self.kind = "media"          # "media" (yt-dlp) | "file" (direct download)
        self.scheduled_at = None     # epoch seconds: wait until then ("scheduled" status)
        self.sha256 = None
        self.referrer = None
        self.attempts = 0
        self.retry_at = None
        self.error_raw = None

    def to_dict(self):
        return {k: getattr(self, k) for k in self.FIELDS}

    @classmethod
    def from_dict(cls, d):
        j = cls(d["url"])
        for k in cls.FIELDS:
            if k in d:
                setattr(j, k, d[k])
        return j


class JobLogger:
    def __init__(self, job):
        self.job = job

    def debug(self, msg):
        if "has already been recorded in the archive" in msg:
            self.job.stage = "Already downloaded (skipped)"
            self.job.skipped = True
        elif "[Merger]" in msg:
            self.job.stage = "Merging video + audio..."
        elif "[ExtractAudio]" in msg:
            self.job.stage = "Converting audio..."
            if "Destination" in msg:
                self.job.skipped = False         # only the source was already there; the audio file is new
        elif "[VideoConvertor]" in msg or "[VideoRemuxer]" in msg:
            self.job.stage = "Converting video..."
        elif "has already been downloaded" in msg:
            self.job.stage = "Already exists"
            self.job.skipped = True

    info = debug

    def warning(self, msg):
        pass

    def error(self, msg):
        self.job.last_error = msg


class Manager:
    def __init__(self):
        self.jobs = []
        self.lock = threading.RLock()
        self.cv = threading.Condition(self.lock)
        self.running = 0
        self._dirty = False
        self.hold = None             # "disk" -> stop starting downloads until the user resumes
        self.hold_reason = None      # "disk" | "schedule" (shown in the interface)
        self.batch_active = False
        self.batch_start = 0
        self._seq = 0
        self._offline_check = 0
        self.last_batch = None
        self._save_lock = threading.Lock()
        self._load()
        threading.Thread(target=self._scheduler, daemon=True).start()
        threading.Thread(target=self._saver, daemon=True).start()

    # persistence ------------------------------------------------------------
    def _load(self):
        # "--resume-jobs": the app restarted itself (for example after an update)
        resume = settings.get().get("resume_on_start") or "--resume-jobs" in sys.argv
        try:
            with open(JOBS_FILE, encoding="utf-8") as f:
                saved = json.load(f)
        except FileNotFoundError:
            return
        except Exception:
            try:                       # unreadable list: keep a copy instead of overwriting it
                shutil.copyfile(JOBS_FILE, JOBS_FILE + ".bad")
            except OSError:
                pass
            return
        for d in saved if isinstance(saved, list) else []:
            try:
                j = Job.from_dict(d)
                if j.status in ("running", "queued"):
                    if resume:
                        j.status, j.stage, j.retry_at = "queued", "", None
                        self._start_batch()
                    else:
                        j.status, j.stage = "paused", "Paused (app was closed)"
                if not d.get("batch"):
                    j.batch = j.created          # jobs from older versions keep their original order
                self._seq += 1
                j.seq = j.seq or self._seq
                self._seq = max(self._seq, j.seq)
                if j.status == "error" and is_cookie_error(j.error):
                    # failed only because the browser sign-in could not be read (fixed in 1.2)
                    j.status, j.stage, j.error = "paused", "Ready to retry: the sign-in problem is fixed", None
                self.jobs.append(j)
            except Exception as ex:    # one damaged entry must not lose the rest of the list
                print("download list entry skipped:", ex, file=sys.stderr)

    def _saver(self):
        while True:
            time.sleep(3)
            if self._dirty:
                self.flush()

    def flush(self):
        """Write the download list to disk now (also called right before the app exits)."""
        with self._save_lock:
            self._dirty = False
            try:
                with self.lock:
                    data = [j.to_dict() for j in self.jobs]
                tmp = JOBS_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f)
                os.replace(tmp, JOBS_FILE)
            except Exception as ex:
                self._dirty = True            # try again at the next round
                print("saving the download list:", ex, file=sys.stderr)

    def touch(self):
        self._dirty = True
        with self.cv:
            self.cv.notify_all()

    # API --------------------------------------------------------------------
    def add(self, items, opts_override=None, group=None, force=False, schedule_at=None, batch=None):
        """Queue downloads. Videos already in the library (for this mode) are skipped unless force=True.
        An item may carry its own "mode" (audio / video) and "section" (part of the video).
        Returns {"added", "already" (in library), "queued" (already in the list)}."""
        s = settings.get()
        if opts_override:
            s.update(opts_override)
        skip_known = s.get("archive", True) and not force
        redl = s.get("redownload_deleted")
        added = already = queued = 0
        batch = batch or time.time()
        with self.lock:
            active = set()
            for j in self.jobs:
                if j.status in ("queued", "running", "paused"):
                    if j.kind == "file":
                        active.add(("file", j.url))
                        continue
                    # different parts of one video are different downloads
                    active.add((j.url, j.format_id, j.opts.get("mode"), j.section))
                    if j.vid:
                        active.add((j.vid, j.opts.get("mode"), j.section))
            for it in items:
                url = it.get("url")
                if not url:
                    continue
                vid = it.get("vid")
                if it.get("kind") == "file":
                    if ("file", url) in active:
                        queued += 1
                        continue
                    prev = next((x for x in self.jobs if x.kind == "file" and x.url == url and x.status == "done"
                                 and x.filepath and os.path.isfile(x.filepath)), None)
                    if prev and not force:
                        already += 1
                        continue
                    active.add(("file", url))
                    j = Job(url, it.get("title"), "", None, None, dict(s), it.get("host") or "", None)
                    j.kind, j.referrer, j.force = "file", it.get("referrer"), bool(force)
                    self._seq += 1
                    j.batch, j.seq = batch, self._seq
                    self.jobs.append(j)
                    added += 1
                    continue
                mode = it["mode"] if it.get("mode") in ("audio", "video") else s.get("mode")
                section = it.get("section") or None
                if (url, it.get("format_id"), mode, section) in active or (vid and (vid, mode, section) in active):
                    queued += 1
                    continue
                if skip_known and vid and not section and library.is_downloaded(vid, mode, redl):
                    already += 1
                    continue
                active.add((url, it.get("format_id"), mode, section))
                if vid:
                    active.add((vid, mode, section))
                j = Job(url, it.get("title"), it.get("thumb"), it.get("group") or group,
                        it.get("format_id"), {**s, "mode": mode}, it.get("channel") or "", it.get("duration"))
                j.vid, j.site, j.channel_id, j.force = vid, it.get("site"), it.get("channel_id"), bool(force)
                j.section = section
                self._seq += 1
                j.batch, j.seq = batch, self._seq
                self.jobs.append(j)
                added += 1
            if schedule_at and float(schedule_at) > time.time() + 5:
                for j in self.jobs[-added:] if added else []:
                    j.status, j.stage, j.scheduled_at = "scheduled", "Scheduled", float(schedule_at)
            elif added:
                self._start_batch()
            self._trim_history(s.get("history_limit") or 3000)
        self.touch()
        return {"added": added, "already": already, "queued": queued}

    def _recheck_online(self):
        if is_online():
            with self.cv:
                if self.hold == "offline":
                    self.hold = None
                    self.cv.notify_all()

    def _start_batch(self):
        if not self.batch_active:
            self.batch_active = True
            self.batch_start = time.time()

    def _trim_history(self, limit):
        done = [j for j in self.jobs if j.status in ("done", "skipped", "canceled")]  # never scheduled/queued ones
        if len(done) > limit:
            drop = set(id(j) for j in sorted(done, key=lambda j: j.finished or j.created)[:len(done) - limit])
            self.jobs = [j for j in self.jobs if id(j) not in drop]

    def _check_batch_done(self):
        if not self.batch_active:
            return
        if any(j.status in ("queued", "running") for j in self.jobs):
            return
        self.batch_active = False
        batch = [j for j in self.jobs if (j.finished or 0) >= self.batch_start]
        stats = {k: sum(1 for j in batch if j.status == k) for k in ("done", "skipped", "error", "canceled", "paused")}
        self.last_batch = {**stats, "at": time.time()}
        threading.Thread(target=on_batch_finished, args=(stats,), daemon=True).start()

    def list(self):
        with self.lock:
            out = [j.to_dict() for j in self.jobs]
            order = sorted((j for j in self.jobs if j.status == "queued"), key=self._priority, reverse=True)
            pos = {id(j): i + 1 for i, j in enumerate(order)}
            for d, j in zip(out, self.jobs):
                d["position"] = pos.get(id(j))
            return out

    @staticmethod
    def _priority(j):
        # newest request first; inside a request keep the original order
        return (j.batch or j.created or 0, -(j.seq or 0))

    @staticmethod
    def _drop_partial(j):
        """A file download that will not continue: remove its half-finished pieces."""
        if j.kind == "file" and j.filepath and j.status != "done":
            for ext in (".ripart", ".ripart.json"):
                try:
                    os.remove(j.filepath + ext)
                except OSError:
                    pass

    def action(self, ids, act, value=None):
        with self.lock:
            wanted = ids if ids == "all" else set(ids)
            targets = [j for j in self.jobs if (ids == "all" or j.id in wanted)]
            if ids == "all" and act == "resume":      # "Resume all" must not restart canceled or failed ones
                targets = [j for j in targets if j.status == "paused"]
            elif ids == "all" and act == "retry":     # "Retry failed" means exactly that
                targets = [j for j in targets if j.status == "error"]
            for j in targets:
                if act == "schedule" and value and j.status in ("queued", "paused", "scheduled", "error", "canceled"):
                    j.status, j.stage, j.scheduled_at = "scheduled", "Scheduled", float(value)
                    j.error = j.error_raw = None
                    j.attempts, j.retry_at = 0, None
                    continue
                if act == "cancel":
                    if j.status == "running":
                        j.stop_reason = "cancel"
                    elif j.status in ("queued", "paused", "scheduled"):
                        j.status, j.stage = "canceled", ""
                        self._drop_partial(j)
                elif act == "pause":
                    if j.status == "running":
                        j.stop_reason = "pause"
                    elif j.status == "queued":
                        j.status, j.stage = "paused", "Paused"
                elif act in ("resume", "retry"):
                    if j.status in ("paused", "error", "canceled") or (act == "retry" and j.status == "error"):
                        j.status, j.stage, j.error, j.stop_reason = "queued", "", None, None
                        j.percent, j.attempts, j.retry_at, j.error_raw = 0, 0, None, None
                        self.hold = None
                        self._start_batch()
                elif act == "remove":
                    if j.status == "running":
                        j.stop_reason = "cancel"
                        j.remove_after = True
                    else:
                        self._drop_partial(j)
                        self.jobs.remove(j)
            if act == "top":
                # "Download first": move these to the front of the queue (newest request)
                now = time.time()
                for j in targets:
                    if j.status in ("queued", "paused", "error", "canceled", "scheduled"):
                        if j.status != "queued":
                            j.status, j.stage, j.error, j.error_raw, j.attempts, j.retry_at = "queued", "", None, None, 0, None
                        j.batch = now
                        j.retry_at = None
                self.hold = None if self.hold == "disk" else self.hold
                self._start_batch()
            if act == "clear":
                self.jobs = [j for j in self.jobs if j.status in ("queued", "running", "paused", "scheduled")]
            elif act == "clear_failed":
                self.jobs = [j for j in self.jobs if j.status not in ("error", "canceled")]
            elif act == "clear_all":
                # remove everything from the list; running downloads are stopped (files already saved stay on disk)
                for j in self.jobs:
                    if j.status == "running":
                        j.stop_reason = "cancel"
                        j.remove_after = True
                    else:
                        self._drop_partial(j)
                self.jobs = [j for j in self.jobs if j.status == "running"]
        self.touch()

    def stats(self):
        with self.lock:
            c = {}
            for j in self.jobs:
                c[j.status] = c.get(j.status, 0) + 1
            return c

    # workers ----------------------------------------------------------------
    def _scheduler(self):
        while True:
            try:
                self._schedule_once()
            except Exception as ex:          # one bad value must never stop all downloads
                print("scheduler:", ex, file=sys.stderr)
                time.sleep(2)

    def _schedule_once(self):
        with self.cv:
            st = settings.get()
            limit = max(1, min(8, int(st.get("concurrency") or 1)))
            nxt = None
            now0 = time.time()
            for sj in self.jobs:
                if sj.status == "scheduled" and (sj.scheduled_at or 0) <= now0:
                    sj.status, sj.stage, sj.batch, sj.scheduled_at = "queued", "", now0, None
                    self._start_batch()
                    self._dirty = True
            if self.hold == "offline" and time.time() - self._offline_check > 10:
                self._offline_check = time.time()
                threading.Thread(target=self._recheck_online, daemon=True).start()
            self.hold_reason = self.hold or ("schedule" if st.get("schedule_enabled") and not in_window(st) else None)
            if not self.hold_reason and self.running < limit:
                now = time.time()
                ready = [j for j in self.jobs if j.status == "queued" and (j.retry_at or 0) <= now]
                nxt = max(ready, key=self._priority) if ready else None
            if nxt is None:
                self._check_batch_done()
                self.cv.wait(timeout=1.0)
                return
            nxt.status, nxt.stage, nxt.percent = "running", "Starting...", 0
            nxt.error = nxt.error_raw = None
            self.running += 1
        threading.Thread(target=self._run, args=(nxt,), daemon=True).start()

    def _run(self, job):
        if job.kind == "file":
            return self._run_file(job)
        job.skipped = False
        job.last_error = None
        s = {}
        try:
            s = dict(job.opts)
            # always use the current folder/sign-in/network settings so restored jobs follow changes
            cur = settings.get()
            for k in ("download_dir", "cookies_browser", "cookies_file", "proxy", "rate_limit", "fragments",
                      "normalize_audio", "min_free_gb", "archive", "wait_live", "redownload_deleted", "organize", "date_prefix"):
                s[k] = cur.get(k)
            os.makedirs(s["download_dir"], exist_ok=True)
            mode = s.get("mode") or "video"
            skip_known = s.get("archive", True) and not job.force and not job.section
            redl = s.get("redownload_deleted")
            # 1) known id: skip without touching the network
            if skip_known and job.vid:
                have = library.is_downloaded(job.vid, mode, redl)
                if have:
                    job.filepath = have if isinstance(have, str) else job.filepath
                    job.status, job.stage, job.percent = "skipped", "Already downloaded (skipped)", 100
                    return
            info = None
            for attempt in (0, 1):
                try:
                    info = self._download(job, s, mode, skip_known, redl, no_cookies=attempt == 1)
                    break
                except DownloadCancelled:
                    raise
                except Exception as ex:
                    if attempt == 0 and (is_cookie_error(ex) or is_cookie_error(job.last_error)):
                        # sign-in could not be read: remember that and try again without it
                        cookie_failed(s)
                        job.last_error = None
                        job.stage = "Sign-in unavailable, continuing without it..."
                        continue
                    raise
            if job.status == "skipped" or job.status == "done":
                return
            if job.stop_reason:
                raise DownloadCancelled()
            if job.filepath and os.path.isfile(job.filepath) and not job.section:
                library.record(job.vid, mode, extractor=job.site, filepath=job.filepath, title=job.title,
                               channel_id=job.channel_id, channel=job.channel,
                               upload_date=(info or {}).get("upload_date"))
                if job.channel_id or job.channel:
                    library.upsert_channel(job.channel_id, job.channel,
                                           url=(info or {}).get("channel_url") or (info or {}).get("uploader_url"))
            if job.skipped:
                job.status, job.stage = "skipped", "Already exists"
            else:
                job.status, job.stage = "done", "Completed"
            job.percent = 100
            job.error = job.error_raw = None
        except DownloadCancelled:
            if job.stop_reason == "pause":
                job.status, job.stage = "paused", "Paused"
            else:
                job.status, job.stage = "canceled", "Canceled"
        except LiveWait as w:
            job.status, job.scheduled_at = "scheduled", w.at
            job.stage = "Waiting for the live stream to end"
        except DiskLow:
            job.status, job.stage = "paused", "Paused: not enough disk space"
            self.hold = "disk"
        except Exception as ex:
            if job.stop_reason:
                job.status = "paused" if job.stop_reason == "pause" else "canceled"
                job.stage = job.status.title()
            else:
                raw = str(job.last_error or ex).replace("\x1b[0;31mERROR:\x1b[0m ", "").replace("ERROR: ", "").strip()
                code, friendly = classify_error(raw)
                job.error, job.error_raw = friendly, raw[:800]
                if code == "disk":
                    job.status, job.stage = "paused", "Paused: not enough disk space"
                    self.hold = "disk"
                elif code == "network" and not is_online():
                    # the internet is down: wait for it (does not use up retry attempts)
                    job.status, job.stage, job.retry_at = "queued", "Waiting for internet connection...", None
                    self.hold, self._offline_check = "offline", time.time()
                elif code in RETRYABLE and s.get("auto_retry", True) and job.attempts < 3:
                    job.attempts += 1
                    job.retry_at = time.time() + RETRYABLE[code] * job.attempts
                    job.status, job.stage = "queued", "Waiting to retry..."
                else:
                    job.status, job.stage = "error", "Failed"
        finally:
            job.finished = time.time()
            job.speed = job.eta = None
            job.stop_reason = None
            with self.cv:
                self.running -= 1
                if getattr(job, "remove_after", False) and job in self.jobs:
                    self.jobs.remove(job)
            self.touch()

    def _run_file(self, job):
        s = settings.get()
        try:
            folder = os.path.join(s["download_dir"], library.safe_folder_name(s.get("files_folder") or "Software"))
            os.makedirs(folder, exist_ok=True)
            # keep the same target while resuming; choose a free name the first time
            dest = job.filepath if (job.filepath and os.path.exists(job.filepath + ".ripart")) else None
            if not dest:
                job.stage = "Starting..."
                info = fileget.probe(job.url)
                if not info["is_file"]:
                    raise RuntimeError("This link opens a web page, not a file. Paste it in Browse to list the files on that page.")
                job.title = info["name"]
                job.total = info["size"]
                free = free_space_gb(folder)
                if free is not None and (free < float(s.get("min_free_gb") or 0)
                                         or (info["size"] and info["size"] / 2**30 > free)):
                    raise DiskLow()
                dest = fileget.unique_path(folder, info["name"])
                job.filepath = dest
            rl = None
            if s.get("rate_limit"):
                v = str(s["rate_limit"]).upper()
                rl = float(v[:-1]) * (1024 if v.endswith("K") else 1024 * 1024) if v[-1] in "KM" else float(v)

            def prog(done, total, speed):
                job.downloaded, job.total, job.speed = done, total, speed
                job.percent = round(done * 100 / total, 1) if total else job.percent
                job.eta = (total - done) / speed if (total and speed) else None
                job.stage = "Downloading file"

            final = fileget.download(job.url, dest, connections=int(s.get("file_connections") or 4), progress=prog,
                                     stop=lambda: bool(job.stop_reason), rate_limit=rl,
                                     proxy=s.get("proxy") or None, referrer=job.referrer)
            job.filepath = final
            job.title = os.path.basename(final)
            job.stage = "Checking file (SHA-256)..."
            job.sha256 = fileget.sha256_of(final, stop=lambda: bool(job.stop_reason))
            job.status, job.stage, job.percent = "done", "Completed", 100
            job.error = job.error_raw = None
        except fileget.Stopped:
            job.status, job.stage = ("paused", "Paused") if job.stop_reason == "pause" else ("canceled", "Canceled")
            if job.status == "canceled" and job.filepath:
                for ext in (".ripart", ".ripart.json"):
                    try:
                        os.remove(job.filepath + ext)
                    except OSError:
                        pass
        except DiskLow:
            job.status, job.stage = "paused", "Paused: not enough disk space"
            self.hold = "disk"
        except Exception as ex:
            raw = str(ex)
            code, friendly = classify_error(raw)
            job.error, job.error_raw = (friendly if code != "other" else raw[:300]), raw[:800]
            if code == "network" and not is_online():
                job.status, job.stage, job.retry_at = "queued", "Waiting for internet connection...", None
                self.hold, self._offline_check = "offline", time.time()
            elif code in RETRYABLE and s.get("auto_retry", True) and job.attempts < 3:
                job.attempts += 1
                job.retry_at = time.time() + RETRYABLE[code] * job.attempts
                job.status, job.stage = "queued", "Waiting to retry..."
            else:
                job.status, job.stage = "error", "Failed"
        finally:
            job.finished = time.time()
            job.speed = job.eta = None
            job.stop_reason = None
            with self.cv:
                self.running -= 1
                if getattr(job, "remove_after", False) and job in self.jobs:
                    self.jobs.remove(job)
            self.touch()

    def _download(self, job, s, mode, skip_known, redl, no_cookies=False):
        opts = ydl_opts_from_args(build_download_args(s, job.group, job.format_id, no_cookies, job.section))

        def hook(d):
            if job.stop_reason:
                raise DownloadCancelled()
            if d["status"] == "downloading":
                tb = d.get("total_bytes") or d.get("total_bytes_estimate")
                db = d.get("downloaded_bytes") or 0
                job.downloaded, job.total = db, tb
                job.percent = round(db * 100 / tb, 1) if tb else job.percent
                job.speed, job.eta = d.get("speed"), d.get("eta")
                inf = d.get("info_dict") or {}
                vc = inf.get("vcodec") or "none"
                part = "video stream" if vc != "none" and (inf.get("acodec") or "none") == "none" else \
                    ("audio stream" if vc == "none" else "file")
                job.stage = f"Downloading {part}"
            elif d["status"] == "finished":
                job.stage = "Processing..."

        def pp_hook(d):
            if d["status"] == "started":
                name = d.get("postprocessor", "")
                job.stage = {"Merger": "Merging video + audio...", "ExtractAudio": "Converting audio...",
                             "EmbedThumbnail": "Embedding cover art...", "FFmpegMetadata": "Writing metadata...",
                             "VideoConvertor": "Converting video (may take a while)...",
                             "VideoRemuxer": "Remuxing..."}.get(name, f"{name}...")
            fp = (d.get("info_dict") or {}).get("filepath")
            if fp:
                job.filepath = fp

        account_cookies(s, job.url, opts, no_cookies)
        opts.update({"progress_hooks": [hook], "postprocessor_hooks": [pp_hook],
                     "logger": JobLogger(job), "quiet": True, "noprogress": True})
        sleep = float(s.get("sleep_interval") or 0)
        if sleep > 0:
            opts["sleep_interval"] = sleep
        with yt_dlp.YoutubeDL(opts) as ydl:
            # identify the video (real id + channel), then decide skip / folder
            job.stage = "Starting..."
            info = ydl.extract_info(job.url, download=False, process=False)
            hops = 0
            while info and info.get("_type") == "url" and hops < 3:
                info = ydl.extract_info(info["url"], download=False, process=False, ie_key=info.get("ie_key"))
                hops += 1
            if job.stop_reason:
                raise DownloadCancelled()
            if info.get("_type") in ("playlist", "multi_video") and not job.opts.get("whole"):
                if self._is_listing(info):
                    raise RuntimeError(WHOLE)
            elif info.get("_type") in ("playlist", "multi_video") and self._split_playlist(job, s, info):
                return info
            vid = info.get("id") or job.vid
            job.vid = vid
            job.site = info.get("extractor_key") or job.site
            job.channel_id = info.get("channel_id") or job.channel_id
            ch_name = info.get("channel") or info.get("uploader") or job.channel or ""
            job.channel = ch_name
            job.title = info.get("title") or job.title
            if not job.thumb:
                job.thumb = info.get("thumbnail") or ""
            ls = info.get("live_status")
            if ls in ("is_upcoming", "is_live", "post_live") and not job.section and s.get("wait_live", True) \
                    and time.time() - job.created < 14 * 86400:
                # a church service that is still live: come back later and save the full recording
                start = float(info.get("release_timestamp") or 0)
                raise LiveWait(max(time.time() + 600, start + 1800 if ls == "is_upcoming" else 0))
            if ls == "is_upcoming":
                raise RuntimeError("This live event will begin later (is_upcoming)")
            if ls == "is_live" and not job.section:
                raise RuntimeError("This video is live now (currently live)")
            if skip_known:
                have = library.is_downloaded(vid, mode, redl)
                if have:
                    job.filepath = have if isinstance(have, str) else job.filepath
                    job.status, job.stage, job.percent = "skipped", "Already downloaded (skipped)", 100
                    return info
            folder = target_folder(s, job, ch_name)
            os.makedirs(folder, exist_ok=True)
            free = free_space_gb(folder)
            if free is not None and free < float(s.get("min_free_gb") or 0):
                raise DiskLow()
            ydl.params["outtmpl"]["default"] = os.path.join(folder.replace("%", "%%"), file_name_template(s, job.section))
            if job.section:
                span = self._prepare_part(job, s, mode, info, folder)
                if not span:
                    return info
            tag = f"[{info.get('id')}]" + (f" (part {self._part_tag(job.section)})" if job.section else "")
            before = {n for n in os.listdir(folder) if tag in n}
            if mode == "audio" and any(n.endswith((tag + ".mp4", tag + ".webm", tag + ".mkv")) for n in before):
                ydl.params["keepvideo"] = True       # the video is already saved here: take its sound, but keep it
            ydl.params["part_probe"] = bool(job.section and not info.get("duration"))
            try:
                info = ydl.process_ie_result(info, download=True)
                if info:
                    rd = info.get("requested_downloads") or []
                    if rd and rd[-1].get("filepath"):
                        job.filepath = rd[-1]["filepath"]
                if job.section:
                    # never call a part finished unless the final file really plays to its end
                    job.stage = "Checking the file..."
                    if not job.filepath or not partget.complete(
                            job.filepath, ydl.params.get("part_length") or span, ("audio",) if mode == "audio" else ("video",)):
                        raise partget.PartError(partget.INCOMPLETE)
            except BaseException:
                if job.section:                      # a part starts over next time: leave no pieces behind
                    for n in os.listdir(folder):
                        if tag in n and n not in before:
                            try:
                                os.remove(os.path.join(folder, n))
                            except OSError:
                                pass
                raise
        return info

    @staticmethod
    def _part_tag(section):
        return re.sub(r"[^0-9.-]", ".", section)

    def _prepare_part(self, job, s, mode, info, folder):
        """Length in seconds of the part to download, or None when a good copy is already there.
        A broken earlier copy of the same part is removed, so it is downloaded again."""
        a, b = partget.section_range(job.section)
        dur = float(info.get("duration") or 0)
        if dur and a >= dur:
            raise partget.PartError(partget.TOO_LATE)
        span = (min(b, dur) if dur else b) - a
        tag = f"[{info.get('id')}] (part {self._part_tag(job.section)})."
        want = (s.get("audio_format") or "mp3") if mode == "audio" else (s.get("video_container") or "mp4")
        for n in os.listdir(folder):
            stem, ext = os.path.splitext(n)
            if not (stem + ".").endswith(tag) or ext.lower() != "." + want:
                continue
            p = os.path.join(folder, n)
            if partget.complete(p, span, ("audio",) if mode == "audio" else ("video",)):
                job.filepath, job.percent = p, 100
                job.status, job.stage = "skipped", "Already exists"
                return None
            os.remove(p)
        return span

    @staticmethod
    def _is_listing(info):
        """A channel or playlist (many separate videos), not one post that holds a few clips."""
        u = (info.get("webpage_url") or info.get("original_url") or "").lower()
        return bool(re.search(r"[?&]list=|/playlist|/@[^/]+/?(videos|streams|shorts|featured)?/?$|/channel/|/c/|/user/", u)) \
            or info.get("_type") == "playlist" and info.get("extractor_key") in ("YoutubeTab", "TikTokUser", "InstagramUser")

    def _split_playlist(self, job, s, info):
        """The link is a whole channel or playlist: queue its videos one by one, so each is tracked, skipped when
        already downloaded, and saved in the right folder. False = treat the link as one download."""
        job.stage = "Listing the videos..."
        sub = Browse({"kind": "url", "query": job.url, "tabs": ["videos", "streams"]})
        _run_browse(sub)
        vids = [e for e in sub.entries if e.get("kind") == "video" and e.get("url") and e["url"] != job.url]
        if job.stop_reason:
            raise DownloadCancelled()
        if not vids:
            return False                 # one post with several clips: yt-dlp downloads them together
        title = re.sub(r" - (Videos|Live|Shorts|Home)$", "", info.get("title") or sub.title or job.title)
        self.add([{**job_item(e), "group": title} for e in vids], job.opts, force=job.force, batch=job.batch)
        job.title, job.status, job.stage, job.percent = title, "done", "Added its videos to the list", 100
        return True


class LiveWait(Exception):
    """The video is live (or not started): try again at `at`."""

    def __init__(self, at):
        super().__init__("waiting for a live stream")
        self.at = at


class DiskLow(Exception):
    pass


def is_online(timeout=4):
    """Can we reach YouTube (DNS + TCP)? Used to wait for the internet instead of failing downloads."""
    import socket
    for host in ("www.youtube.com", "www.google.com"):
        try:
            with socket.create_connection((host, 443), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def _hm(v, default):
    try:
        h, m = str(v or default).split(":")[:2]
        return int(h) * 60 + int(m)
    except Exception:
        h, m = default.split(":")
        return int(h) * 60 + int(m)


def in_window(s):
    """True if now is inside the "only download between" hours (handles windows that cross midnight)."""
    t = time.localtime()
    now = t.tm_hour * 60 + t.tm_min
    a, b = _hm(s.get("schedule_start"), "00:00"), _hm(s.get("schedule_end"), "06:00")
    if a == b:
        return True
    return a <= now < b if a < b else (now >= a or now < b)


notifier = None                # set by the server (tray icon) - notifier(title, message)
power_state = {"pending": None, "at": None}


def on_batch_finished(stats):
    s = settings.get()
    done, failed = stats.get("done", 0), stats.get("error", 0)
    if s.get("notify_done") and notifier and (done or failed):
        try:
            msg = f"{done} downloaded" + (f", {failed} failed" if failed else "") + "."
            notifier("Rit Downloader: downloads finished", msg)
        except Exception as ex:
            print("notify:", ex, file=sys.stderr)
    action = s.get("after_done") or "nothing"
    if action in ("sleep", "shutdown") and (done or failed):
        settings.update({"after_done": "nothing"})       # one-time: never surprise the user twice
        power_action(action)


def power_action(action):
    power_state.update({"pending": action, "at": time.time() + 120})
    if notifier:
        try:
            notifier("Rit Downloader", ("The computer will shut down" if action == "shutdown" else
                                        "The computer will sleep") + " in 2 minutes. Open the app to cancel.")
        except Exception:
            pass

    def run():
        while power_state.get("pending") == action and time.time() < power_state["at"]:
            time.sleep(1)
        if power_state.get("pending") != action:
            return
        power_state.update({"pending": None, "at": None})
        try:
            if IS_WIN:
                if action == "shutdown":
                    subprocess.run(["shutdown", "/s", "/t", "0"], creationflags=NOWINDOW)
                else:
                    subprocess.run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"], creationflags=NOWINDOW)
            elif IS_MAC:
                if action == "shutdown":
                    subprocess.run(["osascript", "-e", 'tell app "System Events" to shut down'])
                else:
                    subprocess.run(["pmset", "sleepnow"])
        except Exception as ex:
            print("power action:", ex, file=sys.stderr)
    threading.Thread(target=run, daemon=True).start()


def cancel_power_action():
    power_state.update({"pending": None, "at": None})


def target_folder(s, job, channel_name):
    """Where this video goes:
    channel -> the channel's own folder (kept forever, even if the download folder changes)
    group   -> one folder per search / playlist
    none    -> the download folder itself"""
    base = s["download_dir"]
    org = s.get("organize") or "channel"
    if org == "channel" and (job.channel_id or channel_name):
        return library.channel_folder(job.channel_id, channel_name, base)
    if org == "group" and job.group:
        return os.path.join(base, library.safe_folder_name(job.group))
    return base


manager = Manager()


# --------------------------------------------------------------------------- channel sync ("download new only")
sync_state = {}          # channel key -> {"state": "checking"|"done"|"error", "new": n, "total": n, ...}
_sync_lock = threading.Lock()


def list_channel_videos(url, tabs=("videos", "streams")):
    """Blocking flat listing of a channel's videos (fast: no per-video requests)."""
    b = Browse({"kind": "url", "query": url, "tabs": list(tabs)})
    _run_browse(b)
    if b.error and not b.entries:
        raise RuntimeError(b.error)
    return b


def resolve_channel(key):
    """A channel known only by folder name (from a disk scan): look up its real id/address
    from one of its downloaded videos."""
    ch = library.get_channel(key)
    if not ch or ch.get("url"):
        return key
    with library._lock:
        rows = library._db().execute("SELECT video_id, extractor FROM downloads WHERE channel_id=? "
                                     "ORDER BY RANDOM() LIMIT 4", (key,)).fetchall()
    opts = ydl_opts_from_args(base_args(settings.get()) + ["--no-playlist"])
    opts.update({"quiet": True, "no_warnings": True, "skip_download": True, "logger": _QuietLogger()})
    found = {}
    for r in rows:
        vid = r["video_id"]
        if len(vid) != 11 or (r["extractor"] and r["extractor"] != "youtube"):
            continue
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False, process=False)
            if info.get("channel_id"):
                found[info["channel_id"]] = info
        except Exception:
            continue
    if len(found) == 1:
        info = next(iter(found.values()))
        return library.upsert_channel(info["channel_id"], ch.get("name") or info.get("channel"),
                                      url=channel_base(info.get("channel_url") or ""))
    if len(found) > 1:
        library.set_meta("mixed:" + key, "1")     # a folder with several channels: never merge it into one
    return key


def sync_channel(key, download=True, opts=None):
    """Find videos on the channel that are not in the library yet; optionally queue them."""
    if key.startswith("name:"):
        old = key
        key = resolve_channel(key)
        if key != old:
            sync_state.pop(old, None)
            sync_state[old] = {"state": "moved", "to": key}
    ch = library.get_channel(key)
    if library.get_meta("mixed:" + key):
        sync_state[key] = {"state": "error", "error": "This folder holds videos from several channels, so it cannot be "
                           "checked as one channel. Open the channel you want in Browse instead."}
        return sync_state[key]
    if not ch or not ch.get("url"):
        sync_state[key] = {"state": "error", "error": "No address saved for this channel. Open it from Browse once."}
        return sync_state[key]
    with _sync_lock:
        cur = sync_state.get(key, {})
        if cur.get("state") == "checking" and not cur.get("pending"):
            return cur                       # another check of this channel is already running
        sync_state[key] = {"state": "checking", "started": time.time()}
    try:
        cur = settings.get()
        o = dict(opts or ch.get("opts") or {})
        mode = o.get("mode") or cur.get("mode")
        b = list_channel_videos(ch["url"])
        min_s = float(cur.get("min_minutes_sync") or 0) * 60
        vids = [e for e in b.entries if e.get("kind") == "video" and e.get("vid")
                and e.get("live") not in ("is_live", "is_upcoming")
                and not (min_s and e.get("duration") and e["duration"] < min_s)]
        st = library.status_map([e["vid"] for e in vids], cur.get("redownload_deleted"))
        new = [e for e in vids if not st.get(e["vid"], {}).get(mode)]
        res = {"state": "done", "new": len(new), "total": len(vids), "queued": 0, "finished": time.time()}
        if download and new:
            if b.channel and b.channel.get("id") and key.startswith("name:"):
                key = library.upsert_channel(b.channel["id"], b.channel["name"], url=b.channel["url"])
            for e in new:
                e["channel_id"] = e.get("channel_id") or (None if key.startswith("name:") else key)
            r = manager.add([{**e, "group": ch.get("name")} for e in reversed(new)],   # oldest first
                            {**o, "mode": mode} if o else {"mode": mode}, group=ch.get("name"))
            res["queued"] = r["added"]
        library.upsert_channel(None if key.startswith("name:") else key, ch.get("name"),
                               last_sync=time.time(), new_count=0 if download else len(new),
                               thumb=(b.channel or {}).get("thumb") or None)
        sync_state[key] = res
    except Exception as ex:
        sync_state[key] = {"state": "error", "error": clean_error(ex), "finished": time.time()}
    return sync_state[key]


def start_sync(keys, download=True):
    def run():
        for k in keys:
            sync_channel(k, download)
    for k in keys:
        if sync_state.get(k, {}).get("state") != "checking":
            sync_state[k] = {"state": "checking", "started": time.time(), "pending": True}
    threading.Thread(target=run, daemon=True).start()


def _auto_sync_loop():
    """Channels marked "Keep up to date" are checked every few hours; new videos are queued."""
    time.sleep(90)
    while True:
        try:
            hours = float(settings.get().get("sync_hours") or 12)
            due = [c["channel_id"] for c in library.list_channels()
                   if c.get("tracked") and c.get("auto") and time.time() - (c.get("last_sync") or 0) > hours * 3600]
            for k in due:
                sync_channel(k, download=True)
        except Exception as ex:
            print("auto sync:", ex, file=sys.stderr)
        time.sleep(15 * 60)


# --------------------------------------------------------------------------- library migration / scanning
scan_state = {"state": "idle"}


def scan_library(extra_roots=(), report_duplicates=True):
    """Index files on disk (plus old skip lists and download history) into the library."""
    if scan_state.get("state") == "scanning":
        return
    scan_state.clear()
    scan_state.update({"state": "scanning", "found": 0, "started": time.time()})
    try:
        roots = [r for r in _clean_roots(known_roots() + list(extra_roots)) if os.path.isdir(r)]
        imported = 0
        for r in roots:
            for mode in ("audio", "video"):
                imported += library.import_archive(os.path.join(r, f".rit-archive-{mode}.txt"), mode)
        # finished jobs from the download history
        for j in manager.list():
            if j.get("status") in ("done", "skipped") and j.get("filepath") and os.path.isfile(j["filepath"]):
                m = library.ID_IN_NAME.search(os.path.basename(j["filepath"]))
                if m:
                    library.record(m.group(1), library.media_mode(j["filepath"]) or (j.get("opts") or {}).get("mode"),
                                   filepath=j["filepath"], title=j.get("title"), channel=j.get("channel"),
                                   source="history", replace=False)
        found = added = 0
        dupes = []
        for r in roots:
            res = library.scan_folder(r, progress=lambda n: scan_state.update(found=found + n))
            found += res["found"]
            added += res["added"]
            dupes += res["duplicates"]
        library.assign_folders_by_majority()
        library.set_meta("roots", json.dumps(roots))
        scan_state.update({"state": "done", "found": found, "added": added, "imported": imported,
                           "duplicates": dupes, "roots": roots, "finished": time.time()})
    except Exception as ex:
        scan_state.update({"state": "error", "error": str(ex)})


def known_roots():
    """Folders that hold (or held) downloads: current + previous download folders + channel folders."""
    roots = [settings.get()["download_dir"]]
    try:
        roots += json.loads(library.get_meta("roots", "[]"))
    except Exception:
        pass
    for j in manager.list():
        fp = j.get("filepath")
        if fp:
            d = os.path.dirname(fp)
            roots += [d, os.path.dirname(d)]          # the channel folder and the folder above it
    for c in library.list_channels():
        if c.get("folder"):
            roots += [c["folder"], os.path.dirname(c["folder"])]
    return _clean_roots(roots)


def _clean_roots(roots):
    """Drop drive roots / home folder (never scan a whole disk) and folders inside other folders."""
    home = os.path.normcase(os.path.expanduser("~"))
    ok = []
    for r in roots:
        if not r:
            continue
        r = os.path.normpath(r)
        if os.path.dirname(r) == r or os.path.normcase(r) == home or len(r) <= 3:
            continue
        ok.append(r)
    ok = sorted(dict.fromkeys(ok), key=len)
    out = []
    for r in ok:
        if not any(os.path.normcase(r).startswith(os.path.normcase(o) + os.sep) for o in out):
            out.append(r)
    return out


def _first_run_migration():
    if library.get_meta("migrated_v2"):
        return
    s = settings.get()
    if s.get("organize") == "group":
        settings.update({"organize": "channel"})   # one folder per channel is now the default
    scan_library()
    library.set_meta("migrated_v2", time.time())


threading.Thread(target=_first_run_migration, daemon=True).start()
threading.Thread(target=_auto_sync_loop, daemon=True).start()

# --------------------------------------------------------------------------- misc helpers


def pick_folder(initial):
    """Native folder chooser. Runs in a separate process (GUI dialogs need their own main thread)."""
    initial = initial if initial and os.path.isdir(initial) else os.path.expanduser("~")
    if IS_MAC:
        script = f'POSIX path of (choose folder with prompt "Choose download folder" default location (POSIX file "{initial}"))'
        out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
        p = out.stdout.strip()
        return p.rstrip("/") or None if p else None
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    cmd = [sys.executable] if paths.FROZEN else [sys.executable.replace("pythonw.exe", "python.exe"),
                                                 os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.py")]
    try:
        subprocess.run(cmd + ["--pick-folder", initial, tmp], creationflags=NOWINDOW, timeout=600)
        with open(tmp, encoding="utf-8") as f:
            p = f.read().strip()
    except Exception:
        p = ""
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return os.path.normpath(p) if p else None


def open_path(path, select=False):
    if not path:
        return False
    path = os.path.normpath(path)
    if select and os.path.exists(path):
        if IS_WIN:
            subprocess.Popen(["explorer", "/select,", path])
        elif IS_MAC:
            subprocess.Popen(["open", "-R", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path)])
        return True
    target = path if os.path.exists(path) else os.path.dirname(path)
    if not os.path.exists(target):
        os.makedirs(target, exist_ok=True)
    if IS_WIN:
        os.startfile(target)
    else:
        subprocess.Popen(["open" if IS_MAC else "xdg-open", target])
    return True


def _urlopen(url, timeout=60):
    import ssl
    import urllib.request
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={"User-Agent": "RitDownloader-updater"})
    return urllib.request.urlopen(req, timeout=timeout, context=ctx)


def _download_to(url, dest):
    tmp = dest + ".part"
    with _urlopen(url, 120) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    os.replace(tmp, dest)


def update_ytdlp():
    """Source install: pip. Installed app: download the newest yt-dlp (+ solver) into the user folder."""
    if not paths.FROZEN:
        py = sys.executable.replace("pythonw.exe", "python.exe")
        out = subprocess.run([py, "-m", "pip", "install", "-U", "yt-dlp[default]", "yt-dlp-ejs"],
                             capture_output=True, text=True, creationflags=NOWINDOW)
        tail = (out.stdout + out.stderr).strip().splitlines()[-4:]
        return out.returncode == 0, chr(10).join(tail)
    import zipfile
    try:
        with _urlopen("https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest") as r:
            rel = json.load(r)
        tag = rel["tag_name"].lstrip("v")
        current = yt_dlp.version.__version__
        msgs = []
        if paths.version_of("x-" + tag) > paths.version_of("x-" + current):
            asset = next(a["browser_download_url"] for a in rel["assets"] if a["name"] == "yt-dlp")
            dest = os.path.join(paths.UPDATES, f"yt-dlp-{tag}.zip")
            _download_to(asset, dest)
            with zipfile.ZipFile(dest) as z:
                if "yt_dlp/version.py" not in z.namelist():
                    os.remove(dest)
                    return False, "Downloaded file was not valid."
            msgs.append(f"yt-dlp {current} -> {tag}")
        with _urlopen("https://pypi.org/pypi/yt-dlp-ejs/json") as r:
            pj = json.load(r)
        ever = pj["info"]["version"]
        whl = next((u for u in pj["urls"] if u["packagetype"] == "bdist_wheel"), None)
        dest = os.path.join(paths.UPDATES, f"yt_dlp_ejs-{ever}-py3-none-any.whl")
        if whl and not os.path.isfile(dest):
            have = [paths.version_of(p) for p in sys.path if "yt_dlp_ejs-" in p]
            if not have or paths.version_of(dest) > max(have):
                _download_to(whl["url"], dest)
                msgs.append(f"solver -> {ever}")
        # remove superseded update files
        for _pkg, pat in paths.PYLIB_PATTERNS:
            import glob
            files = sorted(glob.glob(os.path.join(paths.UPDATES, pat)), key=paths.version_of)
            for old in files[:-1]:
                try:
                    os.remove(old)
                except OSError:
                    pass
        return True, ("Updated: " + ", ".join(msgs)) if msgs else "Already up to date."
    except Exception as ex:
        return False, str(ex)


def install_ffmpeg():
    import setup_ffmpeg
    return setup_ffmpeg.install(lambda m: None)


def system_info():
    s = settings.get()
    return {"ytdlp": yt_dlp.version.__version__, "ffmpeg": have_ffmpeg(),
            "free_gb": free_space_gb(s["download_dir"]), "drives": fixed_drives(),
            "js": bool(js_runtime_args()), "stats": manager.stats(),
            "cookies": _public_cookie_status(s), "hold": manager.hold_reason, "last_batch": manager.last_batch,
            "power": power_state.get("pending"), "power_at": power_state.get("at"),
            "window": [s.get("schedule_start"), s.get("schedule_end")] if s.get("schedule_enabled") else None,
            "platform": "mac" if IS_MAC else ("win" if IS_WIN else "linux")}


def _public_cookie_status(s):
    st = cookie_check(s)
    return None if st is None else {k: st.get(k) for k in ("ok", "kind", "name", "count", "youtube", "error")}


def pick_file(initial):
    """Native 'open file' dialog for a cookies.txt file."""
    initial = initial if initial and os.path.isdir(initial) else os.path.expanduser("~")
    if IS_MAC:
        out = subprocess.run(["osascript", "-e", 'POSIX path of (choose file with prompt "Choose your cookies.txt file")'],
                             capture_output=True, text=True)
        return out.stdout.strip() or None
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    cmd = [sys.executable] if paths.FROZEN else [sys.executable.replace("pythonw.exe", "python.exe"),
                                                 os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.py")]
    try:
        subprocess.run(cmd + ["--pick-file", initial, tmp], creationflags=NOWINDOW, timeout=600)
        with open(tmp, encoding="utf-8") as f:
            p = f.read().strip()
    except Exception:
        p = ""
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return os.path.normpath(p) if p else None



# --------------------------------------------------------------------------- deleting files / playing files
def known_paths():
    """Every file this app downloaded (library + download list). Only these may be deleted or played."""
    out = set()
    with library._lock:
        for r in library._db().execute("SELECT filepath FROM downloads WHERE filepath IS NOT NULL"):
            out.add(os.path.normcase(os.path.abspath(r["filepath"])))
    for j in manager.list():
        if j.get("filepath"):
            out.add(os.path.normcase(os.path.abspath(j["filepath"])))
    out |= _tool_outputs                                   # results of Tools (converted, compressed...)
    for d in scan_state.get("duplicates") or []:          # extra copies found by the library scan
        out.add(os.path.normcase(os.path.abspath(d["copy"])))
    return out


_tool_sources = set()       # originals of finished sound tools: they may be played (to compare), never deleted


def is_playable_path(path):
    return is_known_path(path) or (bool(path) and os.path.normcase(os.path.abspath(path)) in _tool_sources)


def save_copy(path, folder):
    """Copy a downloaded or made file to a folder the user picked. Never overwrites."""
    stem, dot = os.path.splitext(os.path.basename(path))
    dest, n = os.path.join(folder, stem + dot), 2
    while os.path.exists(dest):
        dest, n = os.path.join(folder, f"{stem} ({n}){dot}"), n + 1
    shutil.copy2(path, dest)
    return dest


def is_known_path(path):
    return bool(path) and os.path.normcase(os.path.abspath(path)) in known_paths()


def delete_files(paths, permanent=False):
    """Move downloaded files to the Recycle Bin (or delete them) and forget them in the library.
    Only files this app downloaded can be deleted. Returns {"deleted": n, "missing": n, "failed": [..]}."""
    known = known_paths()
    deleted = missing = 0
    failed = []
    for p in dict.fromkeys(paths or []):
        if not p:
            continue
        ap = os.path.abspath(p)
        if os.path.normcase(ap) not in known:
            failed.append({"path": p, "error": "not downloaded by this app"})
            continue
        try:
            if os.path.exists(ap):
                if permanent:
                    os.remove(ap)
                else:
                    from send2trash import send2trash
                    send2trash(ap)
                deleted += 1
            else:
                missing += 1
            for side in (".ripart", ".ripart.json"):
                if os.path.exists(ap + side):
                    os.remove(ap + side)
        except Exception as ex:
            failed.append({"path": p, "error": str(ex)[:200]})
            continue
        with library._lock:
            library._db().execute("DELETE FROM downloads WHERE filepath=?", (ap,))
            library._db().execute("DELETE FROM downloads WHERE filepath=?", (p,))
            library._db().commit()
        with manager.lock:
            for j in manager.jobs:
                if j.filepath and os.path.normcase(os.path.abspath(j.filepath)) == os.path.normcase(ap):
                    j.filepath, j.stage = None, "File deleted"
        manager.touch()
    return {"deleted": deleted, "missing": missing, "failed": failed}


def channel_files(key):
    with library._lock:
        rows = library._db().execute("""SELECT video_id, mode, filepath, title, size, upload_date, created
                                        FROM downloads WHERE channel_id=? ORDER BY upload_date DESC, created DESC""",
                                     (key,)).fetchall()
    return [{**dict(r), "exists": bool(r["filepath"] and os.path.isfile(r["filepath"]))} for r in rows]


def pick_files(initial):
    """Native dialog to choose any number of files."""
    initial = initial if initial and os.path.isdir(initial) else os.path.expanduser("~")
    if IS_MAC:
        out = subprocess.run(["osascript", "-e", 'set f to choose file with prompt "Choose files" with multiple selections allowed',
                              "-e", 'set o to ""', "-e", 'repeat with x in f', "-e", 'set o to o & POSIX path of x & linefeed',
                              "-e", 'end repeat', "-e", 'return o'], capture_output=True, text=True)
        return [x for x in out.stdout.splitlines() if x.strip()]
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    cmd = [sys.executable] if paths.FROZEN else [sys.executable.replace("pythonw.exe", "python.exe"),
                                                 os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.py")]
    try:
        subprocess.run(cmd + ["--pick-files", initial, tmp], creationflags=NOWINDOW, timeout=1800)
        with open(tmp, encoding="utf-8") as f:
            return [x for x in f.read().splitlines() if x.strip()]
    except Exception:
        return []
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def file_infos(files):
    import tools
    out = []
    for f in files or []:
        if isinstance(f, str) and os.path.isfile(f):
            out.append({"path": f, "name": os.path.basename(f), "size": os.path.getsize(f), "kind": tools.kind_of(f)})
    return out


_tool_outputs = set()


def tool_done(job):
    """A tool finished: its result can be played, and a sound taken from a downloaded video joins the library."""
    for p in [job.dest] + list(getattr(job, "outputs", None) or []):
        if p:
            _tool_outputs.add(os.path.normcase(os.path.abspath(p)))
    if job.kind in ("stems", "studio", "audio", "compress", "convert", "mix"):
        _tool_sources.add(os.path.normcase(os.path.abspath(job.src)))
    rec = job.opts.get("record")
    if rec and job.dest and os.path.isfile(job.dest):
        library.record(rec.get("vid"), rec.get("mode") or "audio", filepath=job.dest, title=rec.get("title"),
                       channel_id=rec.get("channel_id"), channel=rec.get("channel"), source="converted")


def companion(path, want, vid=None, options=None):
    """You have the video: make its sound (on this computer, no download needed).
    You have the sound: download the video."""
    import tools
    options = options or {}
    with library._lock:
        row = library._db().execute("SELECT video_id, mode, filepath, title, channel_id, channel, extractor FROM downloads "
                                    "WHERE filepath=? OR (video_id=? AND video_id IS NOT NULL) ORDER BY mode='video' DESC",
                                    (path or "", vid or "")).fetchone()
    if not row:
        return {"error": "This file is not in the library."}
    row = dict(row)
    if want == "audio":
        src = row["filepath"] if row["mode"] == "video" else None
        if not src or not os.path.isfile(src):
            return {"error": "The video file was not found."}
        fmt = options.get("audio_format") or settings.get().get("audio_format") or "mp3"
        fmt = "m4a" if fmt in ("aac", "original") else fmt
        ids = tools.manager.add("audio", [src], {"target": fmt, "quality": "best", "record": {
            "vid": row["video_id"], "mode": "audio", "title": row["title"], "channel_id": row["channel_id"], "channel": row["channel"]}})
        return {"ok": True, "tool": ids, "local": True}
    vid = row["video_id"] or vid
    if not vid or len(vid) != 11 or (row.get("extractor") or "youtube").lower() not in ("youtube", ""):
        url = next((j.get("url") for j in manager.list() if j.get("vid") == vid and j.get("url")), None)
    else:
        url = f"https://www.youtube.com/watch?v={vid}"
    if not url:
        return {"error": "The address of this video is not known. Find it in Browse to download the video."}
    r = manager.add([{"url": url, "title": row["title"], "vid": vid, "channel_id": row["channel_id"], "channel": row["channel"]}],
                    {"mode": "video", **{k: v for k, v in options.items() if k.startswith("video_")}})
    return {"ok": True, **r}


def forget_channel(key, delete=False):
    """Remove a channel from the library. delete=True also moves its files to the Recycle Bin."""
    res = {"deleted": 0, "missing": 0, "failed": []}
    if delete:
        res = delete_files([f["filepath"] for f in channel_files(key) if f["filepath"]])
    with library._lock:
        library._db().execute("DELETE FROM downloads WHERE channel_id=?", (key,))
        library._db().execute("DELETE FROM channels WHERE channel_id=?", (key,))
        library._db().commit()
    sync_state.pop(key, None)
    return res


# --------------------------------------------------------------------------- clipboard: offer to download copied links
clip_state = {"url": None, "at": 0}
_URL_RE = re.compile(r"^https?://\S{6,2000}$")


def _read_clipboard():
    if IS_WIN:
        import ctypes
        from ctypes import wintypes
        u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        u32.GetClipboardData.restype = wintypes.HANDLE
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [wintypes.HANDLE]
        k32.GlobalUnlock.argtypes = [wintypes.HANDLE]
        if not u32.IsClipboardFormatAvailable(13) or not u32.OpenClipboard(None):
            return None
        try:
            h = u32.GetClipboardData(13)
            if not h:
                return None
            ptr = k32.GlobalLock(h)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)[:200000]
            finally:
                k32.GlobalUnlock(h)
        finally:
            u32.CloseClipboard()
    if IS_MAC:
        try:
            return subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=2).stdout[:200000]
        except Exception:
            return None
    return None


def _clipboard_loop():
    last = None
    first = True
    while True:
        time.sleep(1.5)
        if not settings.get().get("watch_clipboard"):
            first = True
            continue
        try:
            txt = (_read_clipboard() or "").strip()
        except Exception:
            continue
        if first:                      # ignore whatever was already copied before the option was turned on
            last, first = txt, False
            continue
        if txt and txt != last:
            last = txt
            many = len(set(re.findall(r"https?://[^\s\"'<>]{6,}", txt)))
            if many > 1:
                clip_state.update({"url": None, "text": txt, "count": many, "at": time.time(), "kind": "many"})
            elif _URL_RE.match(txt):
                clip_state.update({"url": txt, "at": time.time(),
                                   "kind": "media" if has_media_extractor(txt) else
                                   ("file" if fileget.looks_like_file_url(txt) else "link")})


threading.Thread(target=_clipboard_loop, daemon=True).start()



# --------------------------------------------------------------------------- built-in player: everything playable
# the player converts anything the browser cannot play, so every common format is listed
PLAYABLE_AUDIO = {"mp3", "m4a", "opus", "ogg", "oga", "flac", "wav", "aac", "wma", "ac3", "eac3", "dts", "aiff", "aif",
                  "m4b", "amr", "mka", "alac", "ape", "wv"}
PLAYABLE_VIDEO = {"mp4", "webm", "mkv", "mov", "m4v", "avi", "wmv", "flv", "mpg", "mpeg", "ts", "m2ts", "mts", "3gp",
                  "vob", "ogv", "asf", "divx", "f4v"}


def player_items():
    """All downloaded audio/video files that still exist, newest first."""
    items, seen = [], set()
    with library._lock:
        rows = library._db().execute("""SELECT d.video_id, d.mode, d.filepath, d.title, d.channel_id, d.size, d.upload_date,
                                               d.created, COALESCE(c.name, d.channel) AS channel
                                        FROM downloads d LEFT JOIN channels c ON c.channel_id = d.channel_id
                                        WHERE d.filepath IS NOT NULL""").fetchall()
    for r in rows:
        fp = r["filepath"]
        ext = fp.rsplit(".", 1)[-1].lower() if "." in fp else ""
        if ext not in PLAYABLE_AUDIO | PLAYABLE_VIDEO or not os.path.isfile(fp):
            continue
        key = os.path.normcase(os.path.abspath(fp))
        seen.add(key)
        vid = r["video_id"] or ""
        items.append({"path": fp, "title": r["title"] or os.path.basename(fp), "channel": r["channel"] or "",
                      "channel_id": r["channel_id"], "vid": vid, "type": "audio" if ext in PLAYABLE_AUDIO else "video",
                      "date": r["upload_date"], "size": r["size"], "added": r["created"],
                      "thumb": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg" if len(vid) == 11 else ""})
    for j in manager.list():                       # clips, files and anything not in the library
        fp = j.get("filepath")
        if not fp or j.get("status") not in ("done", "skipped"):
            continue
        ext = fp.rsplit(".", 1)[-1].lower() if "." in fp else ""
        key = os.path.normcase(os.path.abspath(fp))
        if ext not in PLAYABLE_AUDIO | PLAYABLE_VIDEO or key in seen or not os.path.isfile(fp):
            continue
        seen.add(key)
        vid = j.get("vid") or ""
        items.append({"path": fp, "title": j.get("title") or os.path.basename(fp), "channel": j.get("channel") or "",
                      "channel_id": j.get("channel_id"), "vid": vid, "type": "audio" if ext in PLAYABLE_AUDIO else "video",
                      "date": None, "size": os.path.getsize(fp), "added": j.get("finished") or j.get("created"),
                      "thumb": j.get("thumb") or (f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg" if len(vid) == 11 else "")})
    items.sort(key=lambda x: x.get("added") or 0, reverse=True)
    return items
