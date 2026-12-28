"""Tools: convert, compress to a chosen size, resize images, and take the sound out of videos.

Many files at once, each to one or more formats. Quality comes first:
  * streams are copied unchanged whenever the new format can hold them (no quality loss at all, and instant);
  * otherwise they are encoded at a visually lossless level (H.264 CRF 17, VP9 CRF 23, AAC 256 kb/s, ...),
    or losslessly (FLAC, WAV, PNG, lossless WebP) when the target allows it;
  * images are resized with Lanczos, keep their colour profile and EXIF, and are saved at quality 95 (4:4:4).
Compressing to a size uses two-pass encoding for video, the exact bitrate for audio, and a quality search for
pictures, then checks the result really is small enough.
Originals are never changed: results get a new name next to the original (or in a folder of your choice).
"""
import io
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import zipfile

import partget
import paths

NOWINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

IMAGE_EXT = {"jpg", "jpeg", "jfif", "png", "webp", "bmp", "gif", "tif", "tiff", "ico", "avif", "heic", "heif", "tga", "ppm"}
AUDIO_EXT = {"mp3", "m4a", "aac", "opus", "ogg", "oga", "flac", "wav", "wma", "aiff", "aif", "alac", "amr", "ac3", "mka", "weba"}
VIDEO_EXT = {"mp4", "m4v", "mkv", "webm", "mov", "avi", "wmv", "flv", "mpg", "mpeg", "ts", "m2ts", "mts", "3gp", "ogv",
             "vob", "f4v", "divx", "asf", "rm", "rmvb"}

VIDEO_TARGETS = ["mp4", "mkv", "webm", "mov", "avi", "gif"]
AUDIO_TARGETS = ["mp3", "m4a", "aac", "opus", "ogg", "flac", "wav"]
IMAGE_TARGETS = ["jpg", "png", "webp", "avif", "bmp", "tiff", "gif", "ico"]

# which codecs each container can hold as they are (copied without re-encoding)
CAN_HOLD_V = {"mp4": {"h264", "hevc", "mpeg4"}, "mov": {"h264", "hevc", "prores", "mpeg4", "mjpeg"},
              "mkv": None, "webm": {"vp8", "vp9", "av1"}, "avi": {"h264", "mpeg4", "mjpeg", "msmpeg4v3", "mpeg2video"}}
CAN_HOLD_A = {"mp4": {"aac", "mp3", "alac", "ac3", "eac3"}, "mov": {"aac", "mp3", "alac", "pcm_s16le", "pcm_s24le"},
              "mkv": None, "webm": {"opus", "vorbis"}, "avi": {"mp3", "ac3", "pcm_s16le"}}
AUDIO_CODEC = {"mp3": "mp3", "m4a": "aac", "aac": "aac", "opus": "opus", "ogg": "vorbis", "flac": "flac", "wav": "pcm_s16le"}


def kind_of(path):
    ext = path.rsplit(".", 1)[-1].lower() if "." in os.path.basename(path) else ""
    if ext in IMAGE_EXT:
        return "image"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in VIDEO_EXT:
        return "video"
    return "other"


def _ff(name):
    return paths.tool(name) or name


def probe(path):
    r = subprocess.run([_ff("ffprobe"), "-v", "error", "-show_entries",
                        "stream=index,codec_type,codec_name,width,height,bit_rate,sample_rate,channels,bits_per_raw_sample,"
                        "pix_fmt:stream_disposition=attached_pic:format=duration,bit_rate,size",
                        "-of", "json", path], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=NOWINDOW, timeout=120)
    d = json.loads(r.stdout or "{}")
    st = d.get("streams") or []
    v = next((s for s in st if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")), None)
    a = next((s for s in st if s.get("codec_type") == "audio"), None)
    f = d.get("format") or {}

    def num(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return 0.0
    return {"v": v, "a": a, "subs": [s for s in st if s.get("codec_type") == "subtitle"],
            "cover": next((s for s in st if (s.get("disposition") or {}).get("attached_pic")), None),
            "duration": num(f.get("duration")), "bitrate": num(f.get("bit_rate")), "size": num(f.get("size"))}


_encoders = {}


def has_encoder(name):
    if not _encoders:
        try:
            out = subprocess.run([_ff("ffmpeg"), "-hide_banner", "-encoders"], capture_output=True, text=True,
                                 creationflags=NOWINDOW, timeout=30).stdout
            _encoders.update({ln.split()[1]: True for ln in out.splitlines() if ln[:1] == " " and len(ln.split()) > 1})
        except Exception:
            pass
    return bool(_encoders.get(name))


def unique_path(folder, stem, ext):
    stem = re.sub(r'[\\/:*?"<>|]+', "_", stem).strip() or "file"
    p = os.path.join(folder, f"{stem}.{ext}")
    n = 2
    while os.path.exists(p):
        p = os.path.join(folder, f"{stem} ({n}).{ext}")
        n += 1
    return p


class Cancelled(Exception):
    pass


class ToolJob:
    def __init__(self, kind, src, opts, target=None):
        self.id = uuid.uuid4().hex[:12]
        self.kind, self.src, self.opts, self.target = kind, src, dict(opts or {}), target
        self.status, self.stage, self.percent, self.error = "queued", "Waiting", 0.0, None
        self.dest, self.size_in, self.size_out, self.note = None, None, None, None
        self.created, self.finished = time.time(), None
        self.cancel = False
        try:
            self.size_in = os.path.getsize(src)
        except OSError:
            pass

    def public(self):
        return {k: getattr(self, k) for k in ("id", "kind", "src", "target", "status", "stage", "percent", "error",
                                                 "dest", "size_in", "size_out", "note", "created", "finished")} | \
            {"name": os.path.basename(self.src), "opts": self.opts}


class Manager:
    def __init__(self, workers=2):
        self.jobs, self.lock = [], threading.Lock()
        self.cv = threading.Condition(self.lock)
        for _ in range(workers):
            threading.Thread(target=self._worker, daemon=True).start()

    def add(self, kind, files, opts):
        """kind: convert | compress | resize | audio. One job per file and target format."""
        opts = dict(opts or {})
        new = []
        targets = [t for t in (opts.get("targets") or []) if t] or [None]
        for f in files:
            if not isinstance(f, str) or not os.path.isfile(f):
                continue
            k = kind_of(f)
            for t in (targets if kind == "convert" else [opts.get("target")]):
                if kind == "convert":
                    fits = {"image": IMAGE_TARGETS, "audio": AUDIO_TARGETS, "video": VIDEO_TARGETS + AUDIO_TARGETS}.get(k, [])
                    if not t or t not in fits:
                        continue          # a picture cannot become a song: skip the pairs that make no sense
                if kind == "resize" and k != "image":
                    continue
                if kind == "audio" and k not in ("video", "audio"):
                    continue
                new.append(ToolJob(kind, f, opts, t))
        with self.cv:
            self.jobs.extend(new)
            del self.jobs[:-500]
            self.cv.notify_all()
        return [j.id for j in new]

    def list(self):
        with self.lock:
            return [j.public() for j in self.jobs]

    def action(self, ids, act):
        with self.cv:
            for j in self.jobs:
                if ids != "all" and j.id not in ids:
                    continue
                if act == "cancel" and j.status in ("queued", "running"):
                    j.cancel = True
                    if j.status == "queued":
                        j.status, j.stage = "canceled", "Canceled"
            if act == "clear":
                self.jobs = [j for j in self.jobs if j.status in ("queued", "running")]
            self.cv.notify_all()

    def _worker(self):
        while True:
            with self.cv:
                job = next((j for j in self.jobs if j.status == "queued"), None)
                while not job:
                    self.cv.wait()
                    job = next((j for j in self.jobs if j.status == "queued"), None)
                job.status, job.stage = "running", "Starting..."
            try:
                run(job)
                if job.cancel:
                    raise Cancelled()
                job.status, job.stage, job.percent = "done", "Done", 100
                try:
                    job.size_out = os.path.getsize(job.dest)
                except (OSError, TypeError):
                    pass
                if on_done:
                    try:
                        on_done(job)
                    except Exception:
                        pass
            except Cancelled:
                job.status, job.stage = "canceled", "Canceled"
                _drop(job.dest)
            except Exception as ex:
                job.status, job.stage, job.error = "error", "Failed", str(ex)[:400]
                _drop(job.dest)
            finally:
                job.finished = time.time()


def _drop(p):
    if p and os.path.isfile(p):
        try:
            os.remove(p)
        except OSError:
            pass
    for ext in (".part", "-0.log", "-0.log.mbtree"):
        if p and os.path.exists(p + ext):
            try:
                os.remove(p + ext)
            except OSError:
                pass


upload_root = None          # files dropped on the window are copies kept here for a short time...
fallback_dir = None         # ...so their results go to this folder instead (set by the server)


def _out_folder(job):
    folder = job.opts.get("out_dir") or os.path.dirname(job.src)
    if not job.opts.get("out_dir") and upload_root and fallback_dir and \
            os.path.normcase(os.path.abspath(job.src)).startswith(os.path.normcase(os.path.abspath(upload_root)) + os.sep):
        folder = fallback_dir()
    os.makedirs(folder, exist_ok=True)
    return folder


SUFFIX = {"compress": "compressed", "resize": "resized"}


def _dest(job, ext):
    stem = os.path.splitext(os.path.basename(job.src))[0]
    same = ext.lower() == job.src.rsplit(".", 1)[-1].lower()
    tag = SUFFIX.get(job.kind) or ("converted" if same else "")
    return unique_path(_out_folder(job), f"{stem} ({tag})" if tag else stem, ext)


def run(job):
    k = kind_of(job.src)
    if job.kind == "resize":
        return resize_image(job)
    if job.kind == "compress":
        return {"image": compress_image, "audio": compress_audio, "video": compress_video}.get(k, compress_zip)(job)
    if job.kind == "audio":
        job.target = job.opts.get("target") or "mp3"
        return convert_media(job, k)
    if k == "image":
        return convert_image(job)
    return convert_media(job, k)


# --------------------------------------------------------------------------- ffmpeg runs with progress
def _ffmpeg(job, args, length, lo=0.0, hi=100.0, stage="Converting..."):
    job.stage = stage
    cmd = [_ff("ffmpeg"), "-y", "-hide_banner", "-nostdin", "-loglevel", "error", "-progress", "pipe:1",
           "-stats_period", "0.5", *args]

    def tick(done, size):
        if job.cancel:
            raise Cancelled()
        if length:
            job.percent = round(lo + (hi - lo) * min(1.0, done / length), 1)
    rc, errs = partget._run(cmd, length or 1e9, tick)
    if job.cancel:
        raise Cancelled()
    if rc != 0:
        raise RuntimeError(_why(errs))


def _why(errs):
    msg = next((e for e in reversed(errs) if e and "Conversion failed" not in e), "") or "ffmpeg stopped with an error"
    return msg[-300:]


# --------------------------------------------------------------------------- video / audio
def _audio_args(target, a, quality):
    """Encoder settings for one audio stream going into `target` (a container or an audio format)."""
    best = quality != "small"
    src_br = float((a or {}).get("bit_rate") or 0) / 1000
    if target in ("mp3", "avi"):
        return ["-c:a", "libmp3lame"] + (["-b:a", "320k"] if best and src_br >= 200 else ["-q:a", "0" if best else "4"])
    if target in ("opus", "webm"):
        return ["-c:a", "libopus", "-b:a", "192k" if best else "96k", "-vbr", "on"]
    if target == "ogg":
        return ["-c:a", "libvorbis", "-q:a", "8" if best else "4"]
    if target == "flac":
        return ["-c:a", "flac", "-compression_level", "8"]
    if target == "wav":
        deep = int((a or {}).get("bits_per_raw_sample") or 16) > 16 or (a or {}).get("codec_name") in ("flac", "alac")
        return ["-c:a", "pcm_s24le" if deep else "pcm_s16le"]
    return ["-c:a", "aac", "-b:a", "256k" if best else "128k"]          # m4a / aac / mp4 / mov / mkv


def _video_encoder(target, quality, height=None):
    best = quality != "small"
    if target == "webm":
        if has_encoder("libvpx-vp9"):
            return ["-c:v", "libvpx-vp9", "-crf", "23" if best else "33", "-b:v", "0", "-row-mt", "1",
                    "-deadline", "good", "-cpu-used", "2" if best else "4"]
        return ["-c:v", "libsvtav1", "-crf", "28" if best else "38", "-preset", "8"]
    if target == "avi":
        return ["-c:v", "libx264", "-crf", "17" if best else "23", "-preset", "medium", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-crf", "17" if best else "23", "-preset", "slow" if best else "medium",
            "-pix_fmt", "yuv420p", "-profile:v", "high"] + (["-movflags", "+faststart"] if target in ("mp4", "mov") else [])


def _scale(height, src_h):
    """Never make a video bigger than it is."""
    if not height or not src_h or int(height) >= int(src_h):
        return None
    return f"scale=-2:{int(height)}:flags=lanczos"


def convert_media(job, k):
    t = (job.target or "mp4").lower()
    info = probe(job.src)
    length = info["duration"]
    v, a = info["v"], info["a"]
    q = job.opts.get("quality") or "best"
    job.dest = _dest(job, t)
    if t in AUDIO_TARGETS:
        if not a:
            raise RuntimeError("This file has no sound.")
        args = ["-i", job.src, "-map", "0:a:0", "-vn", "-map_metadata", "0"]
        want = AUDIO_CODEC[t]
        if a.get("codec_name") == want and t != "wav":
            args += ["-c:a", "copy"]                       # already this format: copy it, quality stays identical
            job.note = "Copied without re-encoding (no quality lost)"
        else:
            args += _audio_args(t, a, q)
        if t == "m4a":
            args += ["-movflags", "+faststart"]
        _ffmpeg(job, args + ["-f", {"m4a": "ipod", "aac": "adts", "ogg": "ogg", "opus": "opus"}.get(t, t), job.dest], length)
        return
    if t == "gif":
        if not v:
            raise RuntimeError("This file has no picture.")
        w = min(int(v.get("width") or 640), int(job.opts.get("gif_width") or 640))
        fps = int(job.opts.get("gif_fps") or 12)
        vf = f"fps={fps},scale={w}:-1:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a"
        _ffmpeg(job, ["-i", job.src, "-filter_complex", vf, "-loop", "0", job.dest], length)
        return
    if not v and not a:
        raise RuntimeError("No video or sound was found in this file.")
    args = ["-i", job.src, "-map_metadata", "0", "-map_chapters", "0"]
    copied = []
    scale = _scale(job.opts.get("height"), (v or {}).get("height"))
    if v:
        args += ["-map", "0:v:0"]
        hold = CAN_HOLD_V.get(t)
        if not scale and (hold is None or v.get("codec_name") in hold) and q != "small":
            args += ["-c:v", "copy"]
            copied.append("video")
            if t in ("mp4", "mov") and v.get("codec_name") == "hevc":
                args += ["-tag:v", "hvc1"]               # so Apple devices play it
        else:
            args += _video_encoder(t, q)
            if scale:
                args += ["-vf", scale]
    if a:
        args += ["-map", "0:a?"]
        hold = CAN_HOLD_A.get(t)
        if (hold is None or a.get("codec_name") in hold) and q != "small":
            args += ["-c:a", "copy"]
            copied.append("sound")
        else:
            args += _audio_args(t, a, q)
    if info["subs"] and t in ("mkv", "mp4", "mov"):
        args += ["-map", "0:s?", "-c:s", "copy" if t == "mkv" else "mov_text"]
    if t in ("mp4", "mov") and "-movflags" not in args:
        args += ["-movflags", "+faststart"]
    if copied:
        job.note = {2: "Picture and sound copied without re-encoding (no quality lost)",
                    1: "Sound copied without re-encoding (no quality lost)" if copied == ["sound"] else
                    "Picture copied without re-encoding (no quality lost)"}[min(2, len(copied))]
    try:
        _ffmpeg(job, args + [job.dest], length)
    except RuntimeError:
        if not info["subs"]:
            raise
        # some subtitle kinds cannot go into MP4: try again without them
        i = args.index("0:s?") - 1
        del args[i:i + 4]
        _ffmpeg(job, args + [job.dest], length)


# --------------------------------------------------------------------------- compress to a size
def _target_bytes(job):
    o = job.opts
    if o.get("percent"):
        return max(1, int((job.size_in or 0) * float(o["percent"]) / 100))
    return int(float(o.get("size_mb") or 0) * 1024 * 1024)


def compress_video(job):
    target = _target_bytes(job)
    info = probe(job.src)
    dur, v, a = info["duration"], info["v"], info["a"]
    if not dur or not v:
        return compress_audio(job) if a else compress_zip(job)
    if job.size_in and target >= job.size_in:
        job.dest = _dest(job, job.src.rsplit(".", 1)[-1])
        shutil.copy2(job.src, job.dest)
        job.note = "The file is already smaller than the size you chose, so it was copied unchanged"
        return
    total_kbps = target * 8 / 1000 / dur * 0.96                  # keep a little room for the container
    a_kbps = 0 if not a else (128 if total_kbps > 1200 else 96 if total_kbps > 500 else 64 if total_kbps > 200 else 32)
    v_kbps = int(total_kbps - a_kbps)
    if v_kbps < 60:
        need = math.ceil((60 + a_kbps) * 1000 / 8 * dur / 0.96 / 1024 / 1024)
        raise RuntimeError(f"This video is too long for that size. Choose at least {need} MB.")
    src_h = int(v.get("height") or 0)
    fit = 1080 if v_kbps >= 3500 else 720 if v_kbps >= 1800 else 540 if v_kbps >= 1000 else 480 if v_kbps >= 600 else 360 if v_kbps >= 300 else 240
    h = int(job.opts.get("height") or 0) or fit
    vf = _scale(h, src_h)
    job.dest = _dest(job, "mp4")
    for attempt in range(2):
        base = ["-i", job.src, "-map", "0:v:0", "-c:v", "libx264", "-preset", "medium", "-b:v", f"{v_kbps}k",
                "-maxrate", f"{int(v_kbps * 1.5)}k", "-bufsize", f"{v_kbps * 2}k", "-pix_fmt", "yuv420p"] + (["-vf", vf] if vf else [])
        log = os.path.join(os.path.dirname(job.dest), f".rit-pass-{job.id}")
        try:
            _ffmpeg(job, base + ["-pass:v", "1", "-passlogfile:v", log, "-an", "-f", "null", "-"], dur, 0, 45, "Analysing (pass 1 of 2)...")
            audio = ["-map", "0:a:0", "-c:a", "aac", "-b:a", f"{a_kbps}k"] if a else []
            _ffmpeg(job, base + ["-pass:v", "2", "-passlogfile:v", log] + audio + ["-movflags", "+faststart", job.dest],
                    dur, 45, 100, "Compressing (pass 2 of 2)...")
        finally:
            for f in os.listdir(os.path.dirname(job.dest)):
                if f.startswith(f".rit-pass-{job.id}"):
                    try:
                        os.remove(os.path.join(os.path.dirname(job.dest), f))
                    except OSError:
                        pass
        size = os.path.getsize(job.dest)
        if size <= target * 1.02:
            break
        v_kbps = int(v_kbps * target / size * 0.97)              # a little over: once more, a bit lower
        os.remove(job.dest)
    job.note = f"Video {v_kbps} kb/s" + (f", {h}p" if vf else "") + (f", sound {a_kbps} kb/s" if a else "")


def compress_audio(job):
    target = _target_bytes(job)
    info = probe(job.src)
    dur, a = info["duration"], info["a"]
    if not dur or not a:
        return compress_zip(job)
    if job.size_in and target >= job.size_in:
        job.dest = _dest(job, job.src.rsplit(".", 1)[-1])
        shutil.copy2(job.src, job.dest)
        job.note = "The file is already smaller than the size you chose, so it was copied unchanged"
        return
    kbps = int(target * 8 / 1000 / dur * 0.97)
    if kbps < 16:
        need = math.ceil(16 * 1000 / 8 * dur / 0.97 / 1024 / 1024)
        raise RuntimeError(f"This recording is too long for that size. Choose at least {need} MB.")
    ext = job.src.rsplit(".", 1)[-1].lower()
    if ext in ("m4a", "aac") or kbps < 48:
        fmt, codec = ("m4a", ["-c:a", "aac", "-b:a", f"{min(kbps, 320)}k"])
        if kbps < 48 and has_encoder("libopus"):
            fmt, codec = ("opus", ["-c:a", "libopus", "-b:a", f"{kbps}k"])        # far clearer than MP3 at low rates
    elif ext in ("opus", "ogg", "weba"):
        fmt, codec = ("opus", ["-c:a", "libopus", "-b:a", f"{min(kbps, 256)}k"])
    else:
        fmt, codec = ("mp3", ["-c:a", "libmp3lame", "-b:a", f"{min(kbps, 320)}k"])
    job.dest = _dest(job, fmt)
    extra = ["-ac", "1"] if kbps < 40 else []                    # mono keeps speech clear at very small sizes
    _ffmpeg(job, ["-i", job.src, "-map", "0:a:0", "-vn", "-map_metadata", "0", *codec, *extra,
                  "-f", {"m4a": "ipod", "opus": "opus"}.get(fmt, fmt), job.dest], dur, stage="Compressing...")
    job.note = f"{min(kbps, 320)} kb/s" + (" (mono)" if extra else "")


def _open_image(path):
    from PIL import Image, ImageOps
    try:
        import pillow_heif  # noqa: F401  (optional: HEIC photos from iPhones)
        pillow_heif.register_heif_opener()
    except Exception:
        pass
    im = Image.open(path)
    info = {"icc_profile": im.info.get("icc_profile"), "exif": im.info.get("exif"), "format": im.format,
            "animated": getattr(im, "is_animated", False)}
    if not info["animated"]:
        im = ImageOps.exif_transpose(im)            # turn phone photos the right way up before anything else
        if info["exif"]:
            try:
                ex = im.getexif()
                ex[0x0112] = 1                       # the orientation is now built in
                info["exif"] = ex.tobytes()
            except Exception:
                pass
    return im, info


def _save_image(im, path, fmt, info, quality=95, lossless=False):
    from PIL import Image
    fmt = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP", "avif": "AVIF", "bmp": "BMP", "tiff": "TIFF",
           "tif": "TIFF", "gif": "GIF", "ico": "ICO"}[fmt]
    kw = {}
    if info.get("icc_profile") and fmt in ("JPEG", "PNG", "WEBP", "TIFF", "AVIF"):
        kw["icc_profile"] = info["icc_profile"]
    if info.get("exif") and fmt in ("JPEG", "WEBP", "PNG", "TIFF", "AVIF"):
        kw["exif"] = info["exif"]
    if fmt == "JPEG":
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])           # transparent parts become white
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
        kw.update(quality=int(quality), subsampling=0 if quality >= 90 else 2, optimize=True, progressive=True)
    elif fmt == "WEBP":
        kw.update(lossless=True, quality=100, method=6) if lossless else kw.update(quality=int(quality), method=6)
    elif fmt == "AVIF":
        kw.update(quality=int(quality))
    elif fmt == "PNG":
        kw.update(optimize=True)
    elif fmt == "TIFF":
        kw.update(compression="tiff_lzw")
    elif fmt == "ICO":
        sizes = [s for s in (16, 24, 32, 48, 64, 128, 256) if s <= max(im.size)]
        kw.update(sizes=[(s, s) for s in sizes or [16]])
    elif fmt == "GIF" and im.mode not in ("P", "L"):
        im = im.convert("RGBA" if "A" in im.mode else "RGB").quantize(256, dither=1)
    if fmt == "BMP" and im.mode not in ("RGB", "L", "P", "1"):
        im = im.convert("RGB")
    im.save(path, fmt, **kw)


def _lossless_src(info, path):
    return info["format"] in ("PNG", "BMP", "TIFF", "GIF") or path.lower().endswith((".png", ".bmp", ".tif", ".tiff", ".gif"))


def convert_image(job):
    t = (job.target or "png").lower()
    im, info = _open_image(job.src)
    job.dest = _dest(job, "jpg" if t == "jpeg" else t)
    job.stage = "Converting..."
    if info["animated"] and t in ("gif", "webp"):
        im.save(job.dest, "GIF" if t == "gif" else "WEBP", save_all=True, loop=0, **({"lossless": True} if t == "webp" else {}))
        return
    lossless = _lossless_src(info, job.src)
    _save_image(im, job.dest, t, info, quality=95, lossless=lossless)
    if lossless and t in ("png", "webp", "tiff", "bmp"):
        job.note = "Lossless (every pixel kept)"


def resize_image(job):
    from PIL import Image
    im, info = _open_image(job.src)
    w0, h0 = im.size
    o = job.opts
    mode = o.get("mode") or "percent"
    W, H = int(o.get("width") or 0), int(o.get("height") or 0)
    if mode == "percent":
        f = float(o.get("percent") or 50) / 100
        size = (max(1, round(w0 * f)), max(1, round(h0 * f)))
    elif mode == "width" and W:
        size = (W, max(1, round(h0 * W / w0)))
    elif mode == "height" and H:
        size = (max(1, round(w0 * H / h0)), H)
    elif mode in ("fit", "fill", "exact") and W and H:
        if mode == "fit":
            f = min(W / w0, H / h0)
            size = (max(1, round(w0 * f)), max(1, round(h0 * f)))
        else:
            size = (W, H)
    else:
        raise RuntimeError("Choose the new size.")
    sharpen = size[0] < w0 and o.get("sharpen", True)

    def one(frame):
        # palette pictures (most GIFs, some PNGs) are resized in full colour, or smooth resizing is not possible
        if frame.mode not in ("RGB", "RGBA", "L", "LA", "I;16", "I", "F"):
            frame = frame.convert("RGBA" if frame.mode in ("P", "PA") or "transparency" in frame.info else "RGB")
        if mode == "fill":
            from PIL import ImageOps
            out = ImageOps.fit(frame, size, Image.LANCZOS)        # fills the frame; the edges that stick out are cut
        else:
            out = frame.resize(size, Image.LANCZOS, reducing_gap=3.0)
        if sharpen and out.mode in ("RGB", "RGBA", "L"):
            from PIL import ImageFilter
            out = out.filter(ImageFilter.UnsharpMask(radius=0.6, percent=40, threshold=2))   # keeps small pictures crisp
        return out
    ext = (o.get("target") or "").lower() or job.src.rsplit(".", 1)[-1].lower()
    ext = {"jpeg": "jpg", "jfif": "jpg", "tif": "tiff", "heic": "jpg", "heif": "jpg"}.get(ext, ext)
    if ext not in IMAGE_TARGETS:
        ext = "png"
    job.dest = _dest(job, ext)
    job.stage = "Resizing..."
    if info["animated"] and ext in ("gif", "webp"):         # every frame of an animation, so it still moves
        from PIL import ImageSequence
        frames, durs = [], []
        for fr in ImageSequence.Iterator(im):
            frames.append(one(fr.copy()))
            durs.append(fr.info.get("duration", im.info.get("duration", 100)))
        extra = {"lossless": True} if ext == "webp" else {"disposal": 2}
        frames[0].save(job.dest, "GIF" if ext == "gif" else "WEBP", save_all=True, append_images=frames[1:],
                       duration=durs, loop=im.info.get("loop", 0), **extra)
    else:
        _save_image(one(im), job.dest, ext, info, quality=95, lossless=_lossless_src(info, job.src))
    job.note = f"{w0}×{h0} → {size[0]}×{size[1]}"


def compress_image(job):
    target = _target_bytes(job)
    im, info = _open_image(job.src)
    if job.size_in and target >= job.size_in:
        job.dest = _dest(job, job.src.rsplit(".", 1)[-1].lower())
        shutil.copy2(job.src, job.dest)
        job.note = "The picture is already smaller than the size you chose, so it was copied unchanged"
        return
    has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
    src_ext = job.src.rsplit(".", 1)[-1].lower()
    fmt = "webp" if has_alpha or src_ext == "webp" else "avif" if src_ext == "avif" else "jpg"
    job.stage = "Compressing..."

    def encode(img, q):
        buf = io.BytesIO()
        _save_image(img, buf, fmt, info, quality=q)
        return buf.getvalue()
    best, cur, size_note = None, im, ""
    for _ in range(6):                              # smaller and smaller until it fits (quality first, then size)
        lo, hi = 35, 95
        while lo <= hi:
            q = (lo + hi) // 2
            data = encode(cur, q)
            if len(data) <= target:
                best, lo = (data, q, cur.size), q + 1
            else:
                hi = q - 1
        if best and best[2] == cur.size:
            break
        f = math.sqrt(target / max(1, len(encode(cur, 70)))) * 0.95
        cur = cur.resize((max(16, int(cur.size[0] * f)), max(16, int(cur.size[1] * f))), resample=3)
        size_note = f", {cur.size[0]}×{cur.size[1]}"
    if not best:
        raise RuntimeError("This picture cannot be made that small. Choose a bigger size.")
    job.dest = _dest(job, fmt)
    with open(job.dest, "wb") as f:
        f.write(best[0])
    job.note = f"Quality {best[1]}{size_note if best[2] != im.size else ''}"


def compress_zip(job):
    job.stage = "Packing..."
    job.dest = _dest(job, "zip")
    with zipfile.ZipFile(job.dest, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        z.write(job.src, os.path.basename(job.src))
    target = _target_bytes(job)
    size = os.path.getsize(job.dest)
    job.note = "Packed into a ZIP file" + (" (this kind of file cannot be made as small as you chose)" if target and size > target else "")


on_done = None          # set by the server: called with each finished job (records new sound files in the library)
manager = Manager()


def clean_uploads(folder, days=2):
    """Pictures and files sent from the window are kept a short while only."""
    if not os.path.isdir(folder):
        return
    for n in os.listdir(folder):
        p = os.path.join(folder, n)
        try:
            if time.time() - os.path.getmtime(p) > days * 86400:
                shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
        except OSError:
            pass
