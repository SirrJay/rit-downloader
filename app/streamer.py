"""Playback for the built-in player.

Local files: played directly when the browser supports them; otherwise remuxed (copy) or converted on the fly
with ffmpeg into fragmented MP4 / MP3, so every format plays (HEVC, MKV, AVI, WMV, FLV, AC3, DTS, WMA...).
Conversion uses the graphics card (NVIDIA, Intel, AMD, Apple) when one is available.

Online videos (search results): streamed without downloading. Video sites slow down clients that ask for a
whole file at once (YouTube: about real-time speed, so playback keeps stalling), so every upstream read here
is done in byte-range pieces with read-ahead, which runs at full line speed. ffmpeg (used to join separate
video + audio streams) reads through a small private relay on 127.0.0.1 that applies the same trick.
"""
import http.server
import json
import os
import queue
import re
import socketserver
import subprocess
import threading
import time
import uuid

import paths

NOWINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BROWSER_VIDEO = {"h264", "vp8", "vp9", "av1"}
BROWSER_AUDIO = {"aac", "mp3", "opus", "vorbis", "flac", "pcm_s16le", "pcm_s24le", "pcm_f32le", "pcm_u8"}
DIRECT_EXT = {"mp4", "m4v", "m4a", "webm", "mp3", "ogg", "oga", "opus", "wav", "flac", "aac", "mov"}
# small fragments (max 1 s) so playback starts and seeks quickly
FRAG = ["-movflags", "frag_keyframe+empty_moov+default_base_moof", "-frag_duration", "1000000", "-f", "mp4"]

_probe_cache = {}
_lock = threading.Lock()
settings_get = lambda: {}   # replaced by the server with engine.settings.get


def _ff(name):
    return paths.tool(name) or name


def probe(path):
    """Streams + duration of a local file (cached by modification time)."""
    key = (path, os.path.getmtime(path))
    with _lock:
        if key in _probe_cache:
            return _probe_cache[key]
    out = subprocess.run([_ff("ffprobe"), "-v", "error", "-show_entries",
                          "stream=index,codec_type,codec_name,width,height:stream_disposition=attached_pic:format=duration",
                          "-of", "json", path], capture_output=True, text=True, creationflags=NOWINDOW, timeout=30)
    data = json.loads(out.stdout or "{}")
    with _lock:
        _probe_cache[key] = data
    return data


def plan_local(path):
    """How to play a local file: direct | remux | transcode."""
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    try:
        data = probe(path)
    except Exception:
        data = {}
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"
              and not (s.get("disposition") or {}).get("attached_pic")), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    try:
        dur = float((data.get("format") or {}).get("duration") or 0)
    except ValueError:
        dur = 0
    vc, ac = (v or {}).get("codec_name"), (a or {}).get("codec_name")
    p = {"type": "video" if v else "audio", "duration": dur, "vcodec": vc, "acodec": ac,
         "v": (v or {}).get("index"), "a": (a or {}).get("index"),
         "width": (v or {}).get("width"), "height": (v or {}).get("height")}
    if not v:
        p["mode"] = "direct" if (ext in DIRECT_EXT and ac in BROWSER_AUDIO) else "transcode"
    elif ext in DIRECT_EXT and ext != "mov" and vc in BROWSER_VIDEO and (not a or ac in BROWSER_AUDIO):
        p["mode"] = "direct"
    elif vc == "h264" and (not a or ac in ("aac", "mp3")):
        p["mode"] = "remux"              # fast: only the container changes
    else:
        p["mode"] = "transcode"          # HEVC, MPEG-4, WMV, AC3, DTS ...
    if p["mode"] == "transcode" and v:
        p["encoder"] = hw_encoder() or "libx264"
    return p


# --------------------------------------------------------------------------- graphics-card conversion
_waves = {}


def waveform(path):
    """The shape of a sound as a small white picture on nothing (the page colours it). Kept for the last few files."""
    try:
        key = (path, os.path.getmtime(path), os.path.getsize(path))
    except OSError:
        return None
    if key in _waves:
        return _waves[key]
    cmd = [_ff("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-i", path, "-filter_complex",
           "[0:a:0]aformat=channel_layouts=mono,aresample=8000,showwavespic=s=1400x90:colors=white:scale=sqrt[w]",
           "-map", "[w]", "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=90, creationflags=NOWINDOW).stdout or None
    except (OSError, subprocess.TimeoutExpired):
        out = None
    while len(_waves) > 30:
        _waves.pop(next(iter(_waves)))
    _waves[key] = out
    return out


_HW = {"checked": False, "enc": None}
_HW_CANDIDATES = {
    "win": ["h264_nvenc", "h264_qsv", "h264_amf"],
    "mac": ["h264_videotoolbox"],
    "linux": ["h264_nvenc", "h264_vaapi"],
}
_ENC_ARGS = {
    "libx264": ["-preset", "veryfast", "-crf", "23", "-threads", "0"],
    "h264_nvenc": ["-preset", "p3", "-rc", "vbr", "-cq", "23", "-b:v", "0"],
    "h264_qsv": ["-preset", "veryfast", "-global_quality", "23"],
    "h264_amf": ["-quality", "speed", "-rc", "cqp", "-qp_i", "22", "-qp_p", "24"],
    "h264_videotoolbox": ["-b:v", "6M", "-realtime", "1"],
}


def hw_encoder():
    """First graphics-card H.264 encoder that really works on this computer (tested once), or None."""
    if (settings_get() or {}).get("player_hwaccel", True) is False:
        return None
    with _lock:
        if _HW["checked"]:
            return _HW["enc"]
        _HW["checked"] = True
    plat = "win" if paths.IS_WIN else "mac" if paths.IS_MAC else "linux"
    for enc in _HW_CANDIDATES[plat]:
        try:
            r = subprocess.run([_ff("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi",
                                "-i", "testsrc2=s=1280x720:d=0.4:r=25", "-vf", "format=yuv420p", "-c:v", enc,
                                *_ENC_ARGS.get(enc, []), "-f", "null", "-"],
                               capture_output=True, timeout=20, creationflags=NOWINDOW)
            if r.returncode == 0:
                _HW["enc"] = enc
                break
        except Exception:
            pass
    return _HW["enc"]


def local_cmd(path, p, start=0.0):
    cmd = [_ff("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin"]
    enc = p.get("encoder") or "libx264"
    if p["type"] == "video" and p["mode"] == "transcode" and enc != "libx264":
        cmd += ["-hwaccel", "auto"]   # decode on the graphics card too (falls back to the processor by itself)
    if start > 0:
        cmd += ["-ss", f"{start:.2f}"]
    cmd += ["-i", path]
    if p["type"] == "audio":
        return cmd + ["-vn", "-map", f"0:{p['a']}", "-c:a", "libmp3lame", "-b:a", "192k", "-f", "mp3", "pipe:1"], "audio/mpeg"
    cmd += ["-map", f"0:{p['v']}"] + (["-map", f"0:{p['a']}"] if p.get("a") is not None else [])
    if p["mode"] == "remux":
        cmd += ["-c", "copy"]
    else:
        big = (p.get("height") or 0) > 1080 or (p.get("width") or 0) > 1920
        enc_args = list(_ENC_ARGS.get(enc, _ENC_ARGS["libx264"]))
        if enc == "libx264" and big:
            enc_args[1] = "superfast"      # keep 4K sources ahead of playback on the processor
        cmd += ["-c:v", enc, *enc_args, "-pix_fmt", "yuv420p", "-g", "60",
                "-vf", "scale='min(1920,iw)':'min(1920,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"]
        cmd += ["-c:a", "copy"] if p.get("acodec") == "aac" else ["-c:a", "aac", "-b:a", "160k", "-ac", "2"]
    return cmd + FRAG + ["pipe:1"], "video/mp4"


_procs = []   # ffmpeg processes feeding the player; there is one player, so a new stream stops the old ones


def stop_all():
    with _lock:
        old = _procs[:]
        _procs.clear()
    for p in old:
        try:
            p.kill()
        except Exception:
            pass


def run_pipe(cmd):
    """Yield ffmpeg's output; the process is stopped as soon as the player stops reading or starts another stream."""
    stop_all()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                            bufsize=0, creationflags=NOWINDOW)
    with _lock:
        _procs.append(proc)
    try:
        while True:
            chunk = proc.stdout.read(128 * 1024)
            if not chunk:
                break
            yield chunk
    finally:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.stdout.close()
        except Exception:
            pass
        with _lock:
            if proc in _procs:
                _procs.remove(proc)


# --------------------------------------------------------------------------- fast upstream reading
FIRST_CHUNK = 1 << 20          # small first piece: playback starts sooner
CHUNK = 8 << 20                # then 8 MB pieces (YouTube serves each at full speed)
_http = threading.local()


def _client():
    import requests
    s = getattr(_http, "s", None)
    if s is None:
        s = _http.s = requests.Session()
    return s


class Limiter:
    """Shared speed limit (bytes per second) for several feeds."""

    def __init__(self, rate):
        self.rate, self.lock, self.free_at = float(rate), threading.Lock(), 0.0

    def wait(self, n, stop):
        with self.lock:
            now = time.time()
            self.free_at = max(self.free_at, now) + n / self.rate
            delay = self.free_at - now
        if delay > 0.05:
            stop.wait(delay)


class Feed:
    """Reads bytes [start, end] of an online file in range pieces, with up to ~12 MB read ahead."""

    def __init__(self, url, headers, start=0, end=None, proxy=None, limit=None):
        self.proxies = {"http": proxy, "https": proxy} if proxy else None
        self.limit = limit
        self.url, self.headers, self.start, self.end = url, dict(headers or {}), start, end
        self.q = queue.Queue(maxsize=48)              # 48 x 256 KB
        self.stop, self.ready = threading.Event(), threading.Event()
        self.total = self.ctype = self.error = None
        self.status = 0
        threading.Thread(target=self._run, daemon=True).start()

    def _put(self, x):
        while not self.stop.is_set():
            try:
                self.q.put(x, timeout=1)
                return True
            except queue.Full:
                continue
        return False

    def _run(self):
        pos, tries, size, born = self.start, 0, FIRST_CHUNK, time.time()
        try:
            while not self.stop.is_set():
                if self.end is not None and pos > self.end:
                    break
                if self.total is not None and pos >= self.total:
                    break
                hi = pos + size - 1
                if self.end is not None:
                    hi = min(hi, self.end)
                try:
                    r = _client().get(self.url, headers={**self.headers, "Range": f"bytes={pos}-{hi}"},
                                      stream=True, timeout=(10, 30), proxies=self.proxies)
                except Exception:
                    tries += 1
                    if tries > 4:
                        raise
                    time.sleep(min(4, tries))
                    continue
                with r:
                    if r.status_code in (403, 404, 410) or r.status_code >= 400 and r.status_code != 416:
                        if r.status_code == 403 and self.total is None and time.time() - born < 6 and not self.stop.is_set():
                            self.stop.wait(1.5)         # a fresh address may need a moment before it works
                            continue
                        if r.status_code >= 500 and tries < 4:
                            tries += 1
                            time.sleep(min(4, tries))
                            continue
                        raise IOError(f"HTTP {r.status_code}")
                    if r.status_code == 416:
                        break
                    if self.total is None:
                        m = re.search(r"/(\d+)\s*$", r.headers.get("Content-Range", ""))
                        self.total = int(m.group(1)) if m else int(r.headers.get("Content-Length") or 0) or None
                        self.ctype = r.headers.get("Content-Type")
                        self.status = r.status_code
                        self.ready.set()
                    if r.status_code == 200 and pos > 0:
                        raise IOError("the server does not support seeking")
                    try:
                        for data in r.iter_content(256 * 1024):
                            if not self._put(data):
                                return
                            pos += len(data)
                            if self.limit:
                                self.limit.wait(len(data), self.stop)
                    except Exception:
                        tries += 1          # connection dropped: carry on from where it stopped
                        if tries > 4:
                            raise
                        time.sleep(min(4, tries))
                        continue
                    tries, size = 0, CHUNK
                    if r.status_code == 200:
                        break               # the whole file came in one answer
        except Exception as ex:
            self.error = str(ex)
        finally:
            self.ready.set()
            self._put(None)

    def __iter__(self):
        while True:
            try:
                x = self.q.get(timeout=60)
            except queue.Empty:
                return
            if x is None:
                return
            yield x

    def close(self):
        self.stop.set()
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass


def parse_range(h):
    m = re.match(r"bytes=(\d*)-(\d*)", h or "")
    if not m or (not m.group(1) and not m.group(2)):
        return 0, None
    if not m.group(1):              # suffix range: last N bytes - not used by players; treat as from start
        return 0, None
    return int(m.group(1)), (int(m.group(2)) if m.group(2) else None)


def open_feed(url, headers, range_header, proxy=None, limit=None):
    """Start a Feed for an HTTP Range request. Returns (feed, status, response headers) or raises IOError."""
    start, end = parse_range(range_header)
    f = Feed(url, headers, start, end, proxy, limit)
    f.ready.wait(45)
    if f.error or not f.ready.is_set() or f.status == 0:
        f.close()
        raise IOError(f.error or "the video site did not answer")
    out = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
    if f.ctype:
        out["Content-Type"] = f.ctype
    if f.total:
        last = min(end, f.total - 1) if end is not None else f.total - 1
        out["Content-Length"] = str(last - start + 1)
        if range_header:
            out["Content-Range"] = f"bytes {start}-{last}/{f.total}"
            return f, 206, out
    return f, 200, out


# --------------------------------------------------------------------------- private relay for ffmpeg
_relay = {"srv": None, "port": None, "map": {}}


class _RelayHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        src = _relay["map"].get(self.path.strip("/"))
        if not src:
            self.send_error(404)
            return
        try:
            f, status, hdrs = open_feed(src["url"], src["headers"], self.headers.get("Range"), src["proxy"], src["limit"])
        except Exception as ex:
            src["error"] = str(ex)
            # refused for good (expired address): say so at once; anything else is worth another try by ffmpeg
            self.send_error(403 if str(ex).startswith("HTTP 4") else 502)
            return
        try:
            self.send_response(status)
            for k, val in hdrs.items():
                self.send_header(k, val)
            if "Content-Length" not in hdrs:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            sent = 0
            for data in f:
                self.wfile.write(data)
                sent += len(data)
            src["error"] = f.error
            if "Content-Length" in hdrs and sent < int(hdrs["Content-Length"]):
                self.close_connection = True     # cut short: close, so ffmpeg reconnects instead of waiting forever
        except Exception:
            self.close_connection = True
        finally:
            f.close()


class _RelayServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def relay_url(url, headers, proxy=None, limit=None):
    """A 127.0.0.1 address that serves `url` quickly (range pieces) for ffmpeg; the token is random."""
    with _lock:
        if _relay["srv"] is None:
            srv = _RelayServer(("127.0.0.1", 0), _RelayHandler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            _relay.update(srv=srv, port=srv.server_address[1])
        tok = uuid.uuid4().hex
        _relay["map"][tok] = {"url": url, "headers": dict(headers or {}), "proxy": proxy, "limit": limit, "error": None}
        if len(_relay["map"]) > 400:      # drop the oldest
            for k in list(_relay["map"])[:200]:
                _relay["map"].pop(k, None)
    return f"http://127.0.0.1:{_relay['port']}/{tok}"


def relay_error(u):
    """Why the video site stopped answering for this relay address (None = no problem)."""
    return (_relay["map"].get(u.rsplit("/", 1)[-1]) or {}).get("error")


def relay_forget(u):
    _relay["map"].pop(u.rsplit("/", 1)[-1], None)


# --------------------------------------------------------------------------- online streaming (no download)
sessions = {}
_open_cache = {}
SESSION_TTL = 3 * 3600          # stream links from video sites last about 6 hours


def _headers_arg(h):
    return "".join(f"{k}: {v}\r\n" for k, v in (h or {}).items())


def open_remote(url, ydl_opts, quality=720, audio_only=False, fresh=False):
    """Prepare streaming of an online video. Returns a session dict (id, kind, type, duration, title...).
    Results are remembered for a while, so replaying, retrying and pre-loading the next item are instant."""
    ck = (url, int(quality or 720), bool(audio_only))
    now = time.time()
    with _lock:
        for k in [k for k, v in sessions.items() if now - v["created"] > SESSION_TTL]:
            sessions.pop(k, None)
        for k in [k for k, v in _open_cache.items() if v not in sessions]:
            _open_cache.pop(k, None)
        sid = _open_cache.get(ck)
        if sid and not fresh and sid in sessions:
            return sessions[sid]
    import yt_dlp
    opts = dict(ydl_opts)
    opts.update({"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True})
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    s = _pick(info, url, int(quality or 720), audio_only)
    # YouTube only accepts an address some seconds after giving it out; asked too early it answers "forbidden"
    used = {s.get(k) for k in ("src", "vsrc", "asrc")} - {None}
    ready = max([f.get("available_at") or 0 for f in info.get("formats") or [] if f.get("url") in used] or [0])
    time.sleep(max(0.0, min(15.0, ready - time.time() + 0.3)) if ready else 0)
    with _lock:
        sessions[s["id"]] = s
        _open_cache[ck] = s["id"]
    return s


def _pick(info, url, quality, audio_only):
    fmts = [f for f in (info.get("formats") or [info]) if f.get("url")]
    proto = lambda f: f.get("protocol") or "https"
    http = lambda f: proto(f).startswith("http") and "dash" not in proto(f) and "m3u8" not in proto(f)
    has_v = lambda f: (f.get("vcodec") or "none") != "none"
    has_a = lambda f: (f.get("acodec") or "none") != "none"
    h = lambda f: f.get("height") or 0
    s = {"id": uuid.uuid4().hex, "url": url, "title": info.get("title") or url, "duration": info.get("duration") or 0,
         "thumb": info.get("thumbnail") or "", "channel": info.get("channel") or info.get("uploader") or "",
         "vid": info.get("id"), "created": time.time(), "quality": quality}
    s["heights"] = sorted({h(f) for f in fmts if has_v(f) and 144 <= h(f) <= 2160}, reverse=True)
    if audio_only:
        aud = sorted([f for f in fmts if has_a(f) and not has_v(f) and http(f)],
                     key=lambda f: (str(f.get("acodec", "")).startswith("mp4a"), f.get("abr") or 0), reverse=True)
        if aud:
            f = aud[0]
            s.update(kind="proxy", type="audio", src=f["url"], headers=f.get("http_headers") or {},
                     mime="audio/mp4" if f.get("ext") in ("m4a", "mp4") else "audio/webm")
            return s
    # video: H.264 up to the chosen quality + AAC audio, joined live (copy, no re-encoding)
    vids = sorted([f for f in fmts if has_v(f) and not has_a(f) and http(f) and str(f.get("vcodec", "")).startswith("avc1")
                   and h(f) <= quality], key=lambda f: (h(f), f.get("tbr") or 0), reverse=True)
    auds = sorted([f for f in fmts if has_a(f) and not has_v(f) and http(f) and str(f.get("acodec", "")).startswith("mp4a")],
                  key=lambda f: f.get("abr") or 0, reverse=True)
    both = sorted([f for f in fmts if has_v(f) and has_a(f)], key=lambda f: (h(f) <= quality, h(f) if h(f) <= quality else -h(f)),
                  reverse=True)
    if vids and auds and not audio_only:
        s.update(kind="pipe", type="video", vsrc=vids[0]["url"], asrc=auds[0]["url"],
                 headers=vids[0].get("http_headers") or {}, height=h(vids[0]), vhttp=True, ahttp=True)
    elif both:
        f = both[0]
        playable = http(f) and f.get("ext") in ("mp4", "webm") and str(f.get("vcodec", "")).split(".")[0] in ("avc1", "vp9", "vp09", "av01", "vp8")
        if playable:
            s.update(kind="proxy", type="video", src=f["url"], headers=f.get("http_headers") or {},
                     mime="video/mp4" if f.get("ext") == "mp4" else "video/webm", height=h(f))
        else:   # HLS or unusual codecs: let ffmpeg turn it into something the browser plays
            s.update(kind="pipe", type="video", vsrc=f["url"], asrc=None, headers=f.get("http_headers") or {},
                     vhttp=http(f), transcode=not str(f.get("vcodec", "")).startswith("avc1"), height=h(f))
    elif audio_only and auds:
        f = auds[0]
        s.update(kind="proxy", type="audio", src=f["url"], headers=f.get("http_headers") or {}, mime="audio/mp4")
    else:
        raise RuntimeError("No playable stream was found for this video.")
    if audio_only:
        s["type"] = "audio"
    return s


def remote_cmd(s, start=0.0):
    hdr = _headers_arg(s.get("headers"))
    cmd = [_ff("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin"]
    for src, fast in ((s.get("vsrc"), s.get("vhttp")), (s.get("asrc"), s.get("ahttp"))):
        if not src:
            continue
        if start > 0:
            cmd += ["-ss", f"{start:.2f}"]
        if fast:
            cmd += ["-reconnect", "1", "-i", relay_url(src, s.get("headers"))]
        else:
            cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
            cmd += (["-headers", hdr] if hdr else []) + ["-i", src]
    if s.get("asrc"):
        cmd += ["-map", "0:v:0", "-map", "1:a:0"]
    if s.get("transcode"):
        enc = hw_encoder() or "libx264"
        cmd += ["-c:v", enc, *_ENC_ARGS[enc], "-pix_fmt", "yuv420p", "-g", "60", "-c:a", "aac", "-b:a", "160k"]
    else:
        cmd += ["-c", "copy"]
    return cmd + FRAG + ["pipe:1"]
