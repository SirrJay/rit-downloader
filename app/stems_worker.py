"""Rit Downloader - music separation worker (runs inside the separation add-on's own Python, with PyTorch + Demucs).

    python stems_worker.py '<json job>'

The job: {"src", "out_dir", "stem", "ffmpeg", "model", "stems": "vocals"|"4"|"6"|"karaoke", "fmt": "flac"|"wav"|"mp3",
          "shifts", "overlap", "tmp", "video": bool}
Talks to the app with one JSON object per line, each starting with "@@":
    {"stage": "..."}  {"percent": 12.3}  {"done": [paths], "note": "..."}  {"error": "..."}

Quality: the music is decoded once, without loss, to 32-bit float; the model sees it in long overlapping windows
(cross-faded, so there are no seams); results are written lossless (FLAC 24-bit / WAV 32-bit float) unless MP3 is
chosen. If any part would clip, every stem is lowered by the same small amount, so the stems still add up to the song.
"""
import json
import math
import os
import subprocess
import sys
import time

NOWINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SR = 44100
CHUNK_S = 180          # the song is processed 3 minutes at a time (any length works with little memory)...
FADE_S = 8             # ...with 8 seconds of overlap, cross-faded


def say(**kw):
    sys.stdout.write("@@" + json.dumps(kw) + "\n")
    sys.stdout.flush()


class Bar:
    """Stands in for tqdm, so model downloads and separation report their progress to the app."""
    _cb = None
    count = 0                     # separation bars started in this window (one per model and shift)

    def __init__(self, iterable=None, total=None, *a, **kw):
        self.iterable, self.total, self.n = iterable, total if total is not None else (len(iterable) if hasattr(iterable, "__len__") else None), 0
        self.unit = kw.get("unit", "")
        if self.unit == "seconds":
            Bar.count += 1
        self.index = Bar.count
        self.scale = kw.get("unit_scale", 1)
        if not isinstance(self.scale, (int, float)) or self.scale is True:
            self.scale = 1

    def __iter__(self):
        for x in self.iterable:
            yield x
            self.update(1)

    def update(self, n=1):
        self.n += n
        if Bar._cb and self.total:
            Bar._cb(self.n / self.total, self.unit, self.index)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def close(self):
        pass

    def set_description(self, *a, **kw):
        pass

    def refresh(self):
        pass


def probe(ffmpeg, src):
    ffprobe = os.path.join(os.path.dirname(ffmpeg), "ffprobe" + (".exe" if os.name == "nt" else ""))
    out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type,sample_rate,channels",
                          "-of", "json", src], capture_output=True, text=True, creationflags=NOWINDOW).stdout
    info = json.loads(out or "{}")
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not a:
        raise RuntimeError("This file has no sound.")
    return float((info.get("format") or {}).get("duration") or 0), int(a.get("sample_rate") or SR), \
        any(s.get("codec_type") == "video" for s in info.get("streams", []))


def _prepare():
    """Demucs only needs two small helpers from its training tool (dora) to load a model: provide them, instead
    of installing the whole training framework."""
    import types
    if "dora" not in sys.modules:
        try:
            import dora.log  # noqa: F401
        except ImportError:
            dora = types.ModuleType("dora")
            log = types.ModuleType("dora.log")

            def fatal(*args):
                raise RuntimeError(" ".join(str(a) for a in args))
            log.fatal, log.bold = fatal, (lambda text: text)
            dora.log = log
            sys.modules["dora"], sys.modules["dora.log"] = dora, log
    # Demucs uses one function of Open-Unmix (its Wiener filter). Open-Unmix's package start-up imports
    # torchaudio for reading files, which is not needed here: load its package without that start-up.
    if "openunmix" not in sys.modules:
        import importlib.util
        spec = importlib.util.find_spec("openunmix")
        if spec and spec.submodule_search_locations:
            pkg = types.ModuleType("openunmix")
            pkg.__path__ = list(spec.submodule_search_locations)
            sys.modules["openunmix"] = pkg
    import torch
    # Demucs model files are full pickles (from Meta, downloaded from its official server and checked against
    # their published hash): newer PyTorch refuses them unless asked.
    _load = torch.load

    def load(*a, **kw):
        kw.setdefault("weights_only", False)
        return _load(*a, **kw)
    torch.load = load
    return torch


def main():
    if sys.argv[1:] == ["--check"]:
        torch = _prepare()
        from demucs.apply import apply_model
        from demucs.pretrained import get_model
        assert callable(apply_model) and callable(get_model)
        print(torch.__version__)
        return
    job = json.loads(sys.argv[1])
    import numpy as np
    import tqdm
    tqdm.tqdm = Bar
    try:
        import tqdm.auto
        tqdm.auto.tqdm = Bar
    except Exception:
        pass
    ff, src, tmp = job["ffmpeg"], job["src"], job["tmp"]
    os.makedirs(tmp, exist_ok=True)
    os.makedirs(job["out_dir"], exist_ok=True)

    say(stage="Starting the separation engine...")
    torch = _prepare()
    import torch.hub
    torch.hub.tqdm = Bar
    from demucs.apply import apply_model
    from demucs.pretrained import get_model
    threads = max(1, (os.cpu_count() or 2))
    torch.set_num_threads(threads)

    # ---- the model (downloaded once, then kept)
    name = job.get("model") or "htdemucs_ft"
    say(stage="Getting the separation model ready (the first time it is downloaded once)...")
    Bar._cb = lambda f, u, i: say(stage="Downloading the separation model (first time only)...", percent=round(f * 100, 1)) \
        if u == "B" else None
    model = get_model(name)
    model.eval()
    sources = list(model.sources)
    device = "cpu"
    if job.get("device") != "cpu" and sys.platform == "darwin":
        try:
            if torch.backends.mps.is_available():
                device = "mps"
        except Exception:
            pass

    # ---- the music, lossless, as 32-bit float on disk (works for songs of any length)
    duration, src_rate, has_video = probe(ff, src)
    say(stage="Reading the music...", percent=0)
    raw = os.path.join(tmp, "mix.f32")
    subprocess.run([ff, "-v", "error", "-y", "-i", src, "-map", "0:a:0", "-ac", "2", "-ar", str(SR),
                    "-af", "aresample=resampler=soxr:precision=28", "-f", "f32le", raw],
                   check=True, creationflags=NOWINDOW, capture_output=True)
    mix = np.memmap(raw, dtype=np.float32, mode="r").reshape(-1, 2)
    n = len(mix)
    if n < SR // 2:
        raise RuntimeError("This sound is too short to separate.")
    # loudness reference, as Demucs does it (over the whole song)
    mono_sum = mono_sq = 0.0
    for i in range(0, n, SR * 60):
        m = mix[i:i + SR * 60].mean(axis=1, dtype=np.float64)
        mono_sum += float(m.sum())
        mono_sq += float((m * m).sum())
    mean = mono_sum / n
    std = math.sqrt(max(mono_sq / n - mean * mean, 1e-12))

    # ---- separate, window by window
    chunk, fade = CHUNK_S * SR, FADE_S * SR
    starts = list(range(0, max(1, n - fade), chunk - fade)) or [0]
    outs = {s: open(os.path.join(tmp, s + ".f32"), "wb") for s in sources}
    peak = 0.0
    tail = None
    t0 = time.time()
    shifts, overlap = int(job.get("shifts") or 1), float(job.get("overlap") or 0.25)
    passes = len(getattr(model, "models", [model])) * max(1, shifts)     # progress bars in each window
    for ci, a in enumerate(starts):
        b = min(n, a + chunk)
        part = torch.from_numpy(np.array(mix[a:b]).T.copy())
        part = (part - mean) / std
        base = ci / len(starts)
        Bar.count = 0
        Bar._cb = lambda f, u, i, base=base: say(stage="Separating...", percent=round(min(
            99.0, (base + (min(i, passes) - 1 + f) / passes / len(starts)) * 100), 1)) if u == "seconds" else None
        say(stage="Separating...", percent=round(base * 100, 1))
        with torch.no_grad():
            try:
                est = apply_model(model, part[None], device=device, shifts=shifts, split=True, overlap=overlap,
                                  progress=True, num_workers=0)[0]
            except Exception:
                if device == "cpu":
                    raise
                device = "cpu"
                est = apply_model(model, part[None], device="cpu", shifts=shifts, split=True, overlap=overlap,
                                  progress=True, num_workers=0)[0]
        est = (est * std + mean).cpu().numpy()            # [sources, 2, frames]
        est = np.transpose(est, (0, 2, 1))                # [sources, frames, 2]
        if tail is not None:                               # cross-fade with the end of the previous window
            k = min(fade, len(tail[0]), est.shape[1])
            w = np.linspace(0.0, 1.0, k, dtype=np.float32)[:, None]
            est[:, :k] = tail[:, :k] * (1 - w) + est[:, :k] * w
        last = b >= n
        keep = est.shape[1] if last else est.shape[1] - fade
        for si, s in enumerate(sources):
            seg = est[si, :keep]
            peak = max(peak, float(np.abs(seg).max(initial=0.0)))
            outs[s].write(np.ascontiguousarray(seg, dtype=np.float32).tobytes())
        tail = None if last else est[:, keep:].copy()
        if last:
            break
    for f in outs.values():
        f.close()
    del mix

    # ---- what to save
    mode = job.get("stems") or "vocals"
    stem = job["stem"]
    names = {"vocals": "Vocals", "drums": "Drums", "bass": "Bass", "other": "Other instruments",
             "guitar": "Guitar", "piano": "Piano", "instrumental": "Instrumental (no vocals)"}
    want = []
    if mode in ("vocals", "karaoke"):
        # the instrumental is everything that is not the voice, added back together
        inst = os.path.join(tmp, "instrumental.f32")
        others = [s for s in sources if s != "vocals"]
        say(stage="Making the instrumental...", percent=99)
        files = [np.memmap(os.path.join(tmp, s + ".f32"), dtype=np.float32, mode="r") for s in others]
        with open(inst, "wb") as fo:
            step = SR * 2 * 30
            for i in range(0, len(files[0]), step):
                acc = np.zeros_like(np.asarray(files[0][i:i + step]))
                for f in files:
                    acc += f[i:i + step]
                peak = max(peak, float(np.abs(acc).max(initial=0.0)))
                fo.write(acc.tobytes())
        del files
        want = ["vocals", "instrumental"] if mode == "vocals" else ["instrumental"]
    else:
        want = sources

    gain = 0.98 / peak if peak > 0.98 else 1.0
    fmt = job.get("fmt") or "flac"
    enc = {"flac": ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24", "-compression_level", "8"],
           "wav": ["-c:a", "pcm_f32le"], "mp3": ["-c:a", "libmp3lame", "-b:a", "320k"]}[fmt]
    rate = src_rate if src_rate in (48000, 88200, 96000) and fmt != "mp3" else SR
    af = [f"volume={gain:.6f}"] if gain != 1.0 else []
    if rate != SR:
        af.append(f"aresample={rate}:resampler=soxr:precision=28")
    done = []
    for i, s in enumerate(want):
        say(stage=f"Saving {names.get(s, s.title())}...", percent=99)
        dest = os.path.join(job["out_dir"], f"{stem} - {names.get(s, s.title())}.{fmt}")
        k = 2
        while os.path.exists(dest):
            dest = os.path.join(job["out_dir"], f"{stem} - {names.get(s, s.title())} ({k}).{fmt}")
            k += 1
        cmd = [ff, "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", os.path.join(tmp, s + ".f32")]
        cmd += (["-af", ",".join(af)] if af else []) + enc + [dest]
        subprocess.run(cmd, check=True, creationflags=NOWINDOW, capture_output=True)
        done.append(dest)

    # karaoke video: the original picture with the instrumental
    if job.get("video") and has_video:
        say(stage="Making the karaoke video...", percent=99)
        dest = os.path.join(job["out_dir"], f"{stem} (karaoke).mp4")
        k = 2
        while os.path.exists(dest):
            dest = os.path.join(job["out_dir"], f"{stem} (karaoke) ({k}).mp4")
            k += 1
        cmd = [ff, "-v", "error", "-y", "-i", src, "-f", "f32le", "-ar", str(SR), "-ac", "2",
               "-i", os.path.join(tmp, "instrumental.f32" if "instrumental" in want else "other.f32"),
               "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy"] + (["-af", ",".join(af)] if af else []) + \
              ["-c:a", "aac", "-b:a", "256k", "-shortest", "-movflags", "+faststart", dest]
        r = subprocess.run(cmd, creationflags=NOWINDOW, capture_output=True)
        if r.returncode:                                  # the picture cannot go in MP4 as it is: re-encode it
            cmd[cmd.index("copy")] = "libx264"
            cmd[cmd.index("libx264") + 1:cmd.index("libx264") + 1] = ["-crf", "17", "-preset", "medium", "-pix_fmt", "yuv420p"]
            subprocess.run(cmd, check=True, creationflags=NOWINDOW, capture_output=True)
        done.append(dest)

    note = f"{len(done)} files in {time.time() - t0:.0f} s"
    if gain != 1.0:
        note += f", lowered {20 * math.log10(1 / gain):.1f} dB to avoid clipping"
    say(done=done, note=note)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as ex:                      # noqa: BLE001 - the app shows the reason
        import traceback
        traceback.print_exc()
        msg = str(ex) or ex.__class__.__name__
        if isinstance(ex, MemoryError) or "not enough memory" in msg.lower() or "DefaultCPUAllocator" in msg:
            msg = "This computer ran out of memory. Close other programs, or choose the faster quality."
        say(error=msg[:400])
        sys.exit(1)
