"""Music separation (vocals, instrumental, drums, bass, guitar, piano...) with Demucs (MIT licence, Meta AI).

The separation engine is big (PyTorch), so it is not inside the app: it is an add-on, installed only when the user
asks for it, in a folder they can choose (it needs about 1.5 GB). It is its own small Python, with PyTorch for the
processor (CPU), so it never touches anything else on the computer. Removing it is deleting that folder.

The app starts stems_worker.py inside that Python for each song and reads its progress.
"""
import json
import os
import platform
import shutil
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request

import paths

NOWINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CONF = os.path.join(paths.DATA, "addons.json")
PY_RELEASES = "https://api.github.com/repos/astral-sh/python-build-standalone/releases"
PY_SERIES = "3.12."
ENGINE_VERSION = 1                     # bump when the packages below change: the add-on is then updated

# model choices: quality -> (model, shifts, overlap)
QUALITY = {
    "fast": ("htdemucs", 1, 0.25),          # one model: quick, very good
    "best": ("htdemucs_ft", 1, 0.25),       # four fine-tuned models, one per instrument: the cleanest (default)
    "max": ("htdemucs_ft", 2, 0.5),         # the same, twice over with more overlap: slowest, a little cleaner still
}
MODEL_SIZE_MB = {"htdemucs": 80, "htdemucs_ft": 320, "htdemucs_6s": 55}


_dll_lock = threading.Lock()


def _spawn(cmd, **kw):
    """Start a program of the add-on. The installed app's loader adds its own folder to the Windows DLL search
    path, and new processes inherit it: the add-on's Python would then load the app's Python DLL and fail.
    So that path is cleared just while the process is created."""
    if not (paths.IS_WIN and paths.FROZEN):
        return subprocess.Popen(cmd, **kw)
    import ctypes
    k32 = ctypes.windll.kernel32
    with _dll_lock:
        k32.SetDllDirectoryW(None)
        try:
            return subprocess.Popen(cmd, **kw)
        finally:
            k32.SetDllDirectoryW(sys._MEIPASS)


def _ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _conf():
    try:
        with open(CONF, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_conf(c):
    tmp = CONF + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, indent=1)
    os.replace(tmp, CONF)


def default_folder():
    return os.path.join(paths.DATA, "addons", "separation")


def folder():
    return _conf().get("stems_dir") or default_folder()


def python_exe(base=None):
    base = base or folder()
    return os.path.join(base, "python", "python.exe") if paths.IS_WIN else os.path.join(base, "python", "bin", "python3")


def _ready(base=None):
    try:
        with open(os.path.join(base or folder(), "ready.json"), encoding="utf-8") as f:
            r = json.load(f)
        return r.get("version", 0) >= ENGINE_VERSION and os.path.isfile(python_exe(base))
    except Exception:
        return False


def models_dir(base=None):
    return os.path.join(base or folder(), "models")


def _have_model(name):
    d = os.path.join(models_dir(), "hub", "checkpoints")
    if not os.path.isdir(d):
        return False
    need = {"htdemucs": ["955717e8"], "htdemucs_6s": ["5c90dfd2"],
            "htdemucs_ft": ["f7e0c4bc", "d12395a8", "92cfc3b6", "04573f0d"]}.get(name, [])
    have = os.listdir(d)
    return all(any(h in x for x in have) for h in need)


# --------------------------------------------------------------------------- install
_state = {"installing": False, "stage": "", "percent": 0.0, "error": None, "proc": None, "cancel": False}
_lock = threading.Lock()


def _free_gb(p):
    while p and not os.path.exists(p):
        p = os.path.dirname(p)
    try:
        return shutil.disk_usage(p).free / 1e9
    except OSError:
        return None


def status():
    base = folder()
    return {"installed": _ready(), "folder": base, "default_folder": default_folder(), "free_gb": _free_gb(base),
            "installing": _state["installing"], "stage": _state["stage"], "percent": _state["percent"],
            "error": _state["error"], "models": {m: _have_model(m) for m in MODEL_SIZE_MB},
            "model_mb": MODEL_SIZE_MB, "need_gb": 1.6}


def _triple():
    m = platform.machine().lower()
    if paths.IS_WIN:
        return "x86_64-pc-windows-msvc" if m in ("amd64", "x86_64") else "aarch64-pc-windows-msvc"
    if paths.IS_MAC:
        return "aarch64-apple-darwin" if m == "arm64" else "x86_64-apple-darwin"
    return ("aarch64" if m in ("aarch64", "arm64") else "x86_64") + "-unknown-linux-gnu"


def _get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "RitDownloader", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout, context=_ctx()) as r:
        return r.read()


def _python_url():
    """The newest standalone Python 3.12 for this computer (python-build-standalone, by Astral)."""
    triple = _triple()
    for page in (1, 2, 3):
        for r in json.loads(_get(f"{PY_RELEASES}?per_page=10&page={page}")):
            found = {}
            for a in r.get("assets", []):
                n = a["name"]
                for kind in ("install_only_stripped", "install_only"):
                    if n.startswith("cpython-" + PY_SERIES) and n.endswith(f"-{triple}-{kind}.tar.gz"):
                        found[kind] = (a["browser_download_url"], a.get("size") or 0)
            if found:
                return found.get("install_only_stripped") or found["install_only"]
    raise RuntimeError("The separation engine is not available for this computer.")


def _download(url, dest, stage, lo, hi):
    req = urllib.request.Request(url, headers={"User-Agent": "RitDownloader"})
    with urllib.request.urlopen(req, timeout=120, context=_ctx()) as r, open(dest, "wb") as f:
        total, got = int(r.headers.get("Content-Length") or 0), 0
        while True:
            if _state["cancel"]:
                raise RuntimeError("Canceled.")
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
            got += len(b)
            _state["stage"] = stage
            if total:
                _state["percent"] = round(lo + (hi - lo) * got / total, 1)


def _pip(py, args, stage, lo, hi, base):
    """pip with its progress shown in the app. Big packages (PyTorch) are most of the time."""
    env = dict(os.environ, PIP_DISABLE_PIP_VERSION_CHECK="1", PYTHONNOUSERSITE="1", PIP_NO_CACHE_DIR="1",
               TMP=os.path.join(base, "tmp"), TEMP=os.path.join(base, "tmp"), TMPDIR=os.path.join(base, "tmp"))
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    os.makedirs(env["TMP"], exist_ok=True)
    cmd = [py, "-m", "pip", "install", "--no-warn-script-location", "--progress-bar", "raw"] + args
    p = _spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                         errors="replace", env=env, creationflags=NOWINDOW, cwd=base)
    _state["proc"] = p
    tail = []
    for line in p.stdout:
        line = line.strip()
        tail = (tail + [line])[-12:]
        if _state["cancel"]:
            p.kill()
            raise RuntimeError("Canceled.")
        if line.startswith("Progress "):                     # "Progress 123 of 456"
            try:
                a, b = line.split()[1], line.split()[3]
                _state["percent"] = round(lo + (hi - lo) * int(a) / max(1, int(b)), 1)
            except (IndexError, ValueError):
                pass
        elif line.startswith(("Collecting", "Downloading")):
            _state["stage"] = stage
    p.wait()
    _state["proc"] = None
    if p.returncode:
        why = next((x for x in reversed(tail) if "error" in x.lower()), tail[-1] if tail else "")
        raise RuntimeError("Installing the separation engine failed: " + why[:200])


def _packages():
    """What the engine needs. Demucs and Open-Unmix come without their training tools (not needed to separate)."""
    if paths.IS_MAC and platform.machine() != "arm64":           # Intel Macs: the last PyTorch made for them
        torch = [["torch==2.2.2", "numpy<2"]]
    elif paths.IS_MAC:
        torch = [["torch", "numpy"]]
    else:
        torch = [["torch", "numpy", "--index-url", "https://download.pytorch.org/whl/cpu",
                  "--extra-index-url", "https://pypi.org/simple"]]
    return torch, [["einops", "julius", "pyyaml", "tqdm", "omegaconf"], ["--no-deps", "demucs==4.0.1", "openunmix==1.3.0"]]


def install(base=None):
    with _lock:
        if _state["installing"]:
            return
        _state.update(installing=True, stage="Starting...", percent=0.0, error=None, cancel=False)
    threading.Thread(target=_install, args=(base or folder(),), daemon=True).start()


def cancel_install():
    _state["cancel"] = True
    p = _state.get("proc")
    if p:
        try:
            p.kill()
        except Exception:
            pass


def _install(base):
    try:
        base = os.path.abspath(base)
        os.makedirs(base, exist_ok=True)
        free = _free_gb(base)
        if free is not None and free < 2:
            raise RuntimeError(f"Not enough free space there ({free:.1f} GB free, about 2 GB is needed). Choose another folder.")
        c = _conf()
        c["stems_dir"] = base
        _save_conf(c)
        py = python_exe(base)
        if not os.path.isfile(py):
            _state["stage"] = "Downloading Python for the engine..."
            url, _ = _python_url()
            arc = os.path.join(base, "python.tar.gz")
            _download(url, arc, "Downloading Python for the engine...", 0, 8)
            _state["stage"] = "Unpacking..."
            if os.path.isdir(os.path.join(base, "python")):
                shutil.rmtree(os.path.join(base, "python"), ignore_errors=True)
            with tarfile.open(arc) as t:
                t.extractall(base, filter="data")
            os.remove(arc)
        torch, rest = _packages()
        _pip(py, torch[0], "Downloading PyTorch (the largest part, about 250 MB)...", 8, 85, base)
        _pip(py, rest[0], "Installing the separation engine...", 85, 93, base)
        _pip(py, rest[1], "Installing the separation engine...", 93, 97, base)
        _state["stage"], _state["percent"] = "Checking the engine...", 98
        env = dict(os.environ, PYTHONNOUSERSITE="1")
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        chk = _spawn([py, "-I", "-X", "utf8", "-u", worker_script(base), "--check"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                     encoding="utf-8", errors="replace", creationflags=NOWINDOW, env=env)
        try:
            out, err = chk.communicate(timeout=300)
        except subprocess.TimeoutExpired:
            chk.kill()
            raise RuntimeError("The separation engine did not start.")
        if chk.returncode:
            raise RuntimeError("The separation engine did not start: " + (err.strip().splitlines() or [""])[-1][:200])
        with open(os.path.join(base, "ready.json"), "w", encoding="utf-8") as f:
            json.dump({"version": ENGINE_VERSION, "torch": out.strip(), "installed": time.time()}, f)
        shutil.rmtree(os.path.join(base, "tmp"), ignore_errors=True)
        _state.update(stage="Ready", percent=100)
    except Exception as ex:
        _state["error"] = "Canceled." if _state["cancel"] else str(ex)[:400]
    finally:
        _state["installing"] = False
        _state["proc"] = None


def remove():
    """Delete the add-on (to the Recycle Bin when possible)."""
    if _state["installing"]:
        raise RuntimeError("Wait for the installation to finish.")
    base = folder()
    if os.path.isdir(base):
        try:
            import send2trash
            send2trash.send2trash(base)
        except Exception:
            shutil.rmtree(base, ignore_errors=True)
    c = _conf()
    c.pop("stems_dir", None)
    _save_conf(c)


# --------------------------------------------------------------------------- separate one file
_run_lock = threading.Lock()          # one song at a time: the engine uses every processor core


def worker_script(base=None):
    """The worker, copied into the add-on's own folder: run from the app's folder, the add-on's Python would
    import the app's own (newer) Python modules found next to it."""
    here = sys._MEIPASS if paths.FROZEN else os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(here, "stems_worker.py")
    dest = os.path.join(base or folder(), "stems_worker.py")
    try:
        with open(src, "rb") as f:
            new = f.read()
        old = None
        if os.path.isfile(dest):
            with open(dest, "rb") as f:
                old = f.read()
        if old != new:
            with open(dest + ".tmp", "wb") as f:
                f.write(new)
            os.replace(dest + ".tmp", dest)
    except OSError:
        return src
    return dest


def separate(src, out_dir, stem, opts, report, should_stop):
    """report(stage=None, percent=None). Returns (files, note)."""
    if not _ready():
        raise RuntimeError("Install the separation engine first (the button above the options).")
    ff = paths.tool("ffmpeg")
    if not ff:
        raise RuntimeError("ffmpeg is missing. Use Settings → Repair.")
    mode = opts.get("stems") or "vocals"
    model, shifts, overlap = QUALITY.get(opts.get("quality") or "best", QUALITY["best"])
    if mode == "6":
        model = "htdemucs_6s"
    base = folder()
    tmp = os.path.join(base, "work", os.urandom(6).hex())
    job = {"src": src, "out_dir": out_dir, "stem": stem, "ffmpeg": ff, "model": model, "stems": mode,
           "fmt": opts.get("fmt") or "flac", "shifts": shifts, "overlap": overlap, "tmp": tmp,
           "video": bool(opts.get("video"))}
    env = dict(os.environ, TORCH_HOME=models_dir(base), PYTHONNOUSERSITE="1", PYTHONIOENCODING="utf-8",
               PYTORCH_ENABLE_MPS_FALLBACK="1")
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    report(stage="Waiting for the song before it...")
    with _run_lock:
        if should_stop():
            return [], None
        p = _spawn([python_exe(base), "-I", "-X", "utf8", "-u", worker_script(base), json.dumps(job)], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env,
                             creationflags=NOWINDOW | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0), cwd=base)
        err_tail = []

        def drain():
            for line in p.stderr:
                err_tail.append(line.rstrip())
                del err_tail[:-30]
        threading.Thread(target=drain, daemon=True).start()
        done, note, error = [], None, None
        try:
            for line in p.stdout:
                if should_stop():
                    p.kill()
                    break
                if not line.startswith("@@"):
                    continue
                try:
                    msg = json.loads(line[2:])
                except ValueError:
                    continue
                if "error" in msg:
                    error = msg["error"]
                if "done" in msg:
                    done, note = msg["done"], msg.get("note")
                if "stage" in msg or "percent" in msg:
                    report(stage=msg.get("stage"), percent=msg.get("percent"))
            p.wait()
        finally:
            if p.poll() is None:
                p.kill()
            shutil.rmtree(tmp, ignore_errors=True)
        if should_stop():
            for f in done:
                try:
                    os.remove(f)
                except OSError:
                    pass
            return [], None
        if p.returncode or error:
            raise RuntimeError(error or ("The separation stopped: " + (err_tail[-1] if err_tail else f"code {p.returncode}"))[:400])
        return done, note
