"""Download only a part of an online video (for example 1:17:19 - 2:06:20), reliably.

yt-dlp hands parts to ffmpeg, which opens the video site directly. Sites such as YouTube slow that connection down
or cut it, and ffmpeg then still reports success, leaving a file with a few frames in it. Here ffmpeg reads through
the private relay in streamer.py (byte-range pieces, retries, continues where a connection dropped), progress is
reported, pause / cancel work, and the result is only accepted when every stream really reaches the end of the part.
"""
import json
import os
import queue
import re
import subprocess
import threading
import time

import paths
import streamer

NOWINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
INCOMPLETE = "part is incomplete"      # engine.ERROR_RULES turns this into a message and retries it
TOO_LATE = "The chosen part starts after the end of this video."
STALL = 150                            # seconds without any new data before ffmpeg is restarted


class PartError(Exception):
    pass


def section_range(section):
    """'HH:MM:SS-HH:MM:SS' -> (start, end) in seconds"""
    def sec(v):
        n = 0.0
        for x in v.strip().split(":"):
            n = n * 60 + float(x)
        return n
    a, b = str(section).split("-", 1)
    return sec(a), sec(b)


def _probe(path, *args):
    r = subprocess.run([paths.tool("ffprobe") or "ffprobe", "-v", "error", *args, "-of", "json", path],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=NOWINDOW, timeout=600)
    return json.loads(r.stdout or "{}")


def stream_ends(path):
    """{stream index: (kind, time of its last packet)} of a local file; cover pictures are left out."""
    d = _probe(path, "-show_entries", "stream=index,codec_type:stream_disposition=attached_pic:format=duration")
    kinds = {s["index"]: s["codec_type"] for s in d.get("streams") or []
             if s.get("codec_type") in ("video", "audio") and not (s.get("disposition") or {}).get("attached_pic")}
    try:
        dur = float((d.get("format") or {}).get("duration") or 0)
    except ValueError:
        dur = 0.0
    ends = dict.fromkeys(kinds, 0.0)
    # reading only the last seconds is quick, but ffprobe now and then answers with nothing: ask again, then read it all
    near_end = ["-read_intervals", f"{max(0.0, dur - 30):.2f}%"]
    for where in (near_end, near_end, near_end, []) if kinds and dur > 0 else ():
        p = _probe(path, "-show_entries", "packet=stream_index,pts_time,duration_time", *where)
        for k in p.get("packets") or []:
            i = k.get("stream_index")
            try:
                t = float(k.get("pts_time")) + float(k.get("duration_time") or 0)
            except (TypeError, ValueError):
                continue
            if i in ends:
                ends[i] = max(ends[i], t)
        if all(ends.values()):
            break
    return {i: (kinds[i], ends[i]) for i in kinds}


def tolerance(length):
    """How much shorter than asked a stream may be (cuts fall on picture boundaries; sites round durations)."""
    return min(5.0, max(1.5, length * 0.05))


def complete(path, length, kinds=()):
    """True when every stream of the file reaches the end of a part of `length` seconds (and `kinds` are all there)."""
    try:
        ends = list(stream_ends(path).values())
    except Exception:
        return False
    return bool(ends) and all(t >= length - tolerance(length) for _, t in ends) and \
        set(kinds) <= {k for k, _ in ends}


def _run(args, length, tick):
    """Run ffmpeg; tick(seconds done, bytes written) is called about twice a second and may raise to stop it."""
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=NOWINDOW)
    lines, errs = queue.Queue(), []

    def read_out():
        for ln in proc.stdout:
            lines.put(ln.decode("utf-8", "replace").strip())
        lines.put(None)

    def read_err():
        for ln in proc.stderr:
            errs.append(ln.decode("utf-8", "replace").strip())
            del errs[:-20]
    threading.Thread(target=read_out, daemon=True).start()
    te = threading.Thread(target=read_err, daemon=True)
    te.start()
    done = size = 0
    moved = time.time()
    try:
        while True:
            try:
                ln = lines.get(timeout=1)
            except queue.Empty:
                ln = ""
            if ln is None:
                break
            k, _, v = ln.partition("=")
            if k == "total_size" and v.isdigit():
                if int(v) > size:
                    moved = time.time()
                size = int(v)
            elif k == "out_time_us" and re.fullmatch(r"-?\d+", v):
                t = max(0.0, int(v) / 1e6)
                if t > done:
                    moved = time.time()
                done = max(done, t)
            if ln in ("", "progress=continue"):
                tick(min(done, length), size)
                if time.time() - moved > STALL:
                    errs.append("no data for a long time")
                    proc.kill()
                    break
        rc = proc.wait(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    te.join(2)
    return rc, errs


def _call(fd, tmpfilename, info):
    """Replacement for yt-dlp's FFmpegFD._call_downloader for parts of http(s) videos."""
    from yt_dlp.postprocessor.ffmpeg import EXT_TO_OUT_FORMATS
    start = float(info.get("section_start") or 0)
    end = info.get("section_end")
    length = float(end) - start
    fmts = info.get("requested_formats") or [info]
    proxy = fd.params.get("proxy") or None
    limit = streamer.Limiter(fd.params["ratelimit"]) if fd.params.get("ratelimit") else None
    args = [paths.tool("ffmpeg") or "ffmpeg", "-y", "-hide_banner", "-nostdin", "-loglevel", "warning",
            "-progress", "pipe:1", "-stats_period", "0.5"]
    env_proxy, tokens, kinds = None, [], set()
    for f in fmts:
        if (f.get("vcodec") or "none") != "none":
            kinds.add("video")
        if (f.get("acodec") or "none") != "none":
            kinds.add("audio")
        headers = dict(f.get("http_headers") or info.get("http_headers") or {})
        cookie = fd.ydl.cookiejar.get_cookie_header(f["url"])
        if cookie:
            headers["Cookie"] = cookie
        # seek a little quicker to reconnect than to give up: the relay itself already retries every piece
        net = ["-reconnect", "1", "-reconnect_on_network_error", "1", "-reconnect_delay_max", "20"]
        if f.get("protocol") in ("http", "https"):
            url = streamer.relay_url(f["url"], headers, proxy=proxy, limit=limit)
            tokens.append(url)
            args += [*net, "-reconnect_on_http_error", "5xx"]
        else:                                                   # HLS: already comes in small pieces
            url = f["url"]
            env_proxy = proxy
            args += [*net, "-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
        if fd.params.get("part_probe") and tokens:              # the site did not say how long the video is
            fd.params["part_probe"] = False
            try:
                whole = float(_probe(url, "-show_entries", "format=duration")["format"]["duration"])
            except Exception:
                whole = 0
            if whole and start >= whole:
                raise PartError(TOO_LATE)
            if whole:
                length = min(length, whole - start)
        fd.params["part_length"] = length
        args += ["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", url]
    # sound can be cut exactly; picture has to begin at the full frame before the cut
    args += ["-c", "copy", "-copypriorss:a", "0"]
    if info.get("requested_formats"):
        for i, f in enumerate(fmts):
            args += ["-map", f"{i}:{f.get('manifest_stream_number', 0)}"]
    ext = info["ext"]
    args += ["-f", EXT_TO_OUT_FORMATS.get(ext, ext), "file:" + tmpfilename]
    if env_proxy:                                               # ffmpeg reads the proxy from its options
        i = args.index("-i")
        args[i:i] = ["-http_proxy", env_proxy if "://" in env_proxy else "http://" + env_proxy]

    t0, last = time.time(), [time.time(), 0, None]

    def tick(done, size):
        now = time.time()
        if now - last[0] >= 1:
            sp = (size - last[1]) / (now - last[0])
            last[2] = sp if last[2] is None else last[2] * 0.7 + sp * 0.3
            last[0], last[1] = now, size
        total = int(size * length / done) if done > 2 and size else None
        fd._hook_progress({"status": "downloading", "filename": tmpfilename, "tmpfilename": tmpfilename,
                           "downloaded_bytes": size, "total_bytes_estimate": total, "elapsed": now - t0,
                           "speed": last[2], "eta": (total - size) / last[2] if total and last[2] else None}, info)
    why = ""
    try:
        for attempt in range(2):
            rc, errs = _run(args, length, tick)
            if rc == 0 and complete(tmpfilename, length, kinds):
                return 0
            why = next((e for e in (streamer.relay_error(u) for u in tokens) if e), "") or (errs[-1] if errs else "")
            if "403" in why or "410" in why:
                break                                           # the address expired: a new lookup is needed
    finally:
        for u in tokens:
            streamer.relay_forget(u)
    try:
        os.remove(tmpfilename)
    except OSError:
        pass
    raise PartError(f"{INCOMPLETE} ({why})")


def install():
    """Use _call() for every part yt-dlp would give to ffmpeg; other downloads are untouched."""
    from yt_dlp.downloader.external import FFmpegFD
    original = FFmpegFD._call_downloader
    if getattr(original, "_rit", False):
        return

    def _call_downloader(self, tmpfilename, info):
        fmts = info.get("requested_formats") or [info]
        if info.get("section_end") and tmpfilename != "-" and not info.get("is_live") and \
                all(f.get("protocol") in ("http", "https", "m3u8", "m3u8_native") for f in fmts):
            return _call(self, tmpfilename, info)
        return original(self, tmpfilename, info)
    _call_downloader._rit = True
    FFmpegFD._call_downloader = _call_downloader
