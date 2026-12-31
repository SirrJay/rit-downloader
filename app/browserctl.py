"""The app's own browser profile (Edge / Chrome / Brave / Chromium), driven through the DevTools protocol.

Used for:
  * Accounts: each site (Facebook, Instagram, X, TikTok, YouTube, WhatsApp...) opens in its own window of this
    profile, so the user signs in once and stays signed in. Sign-ins never mix with the user's normal browser.
  * Downloads that need a sign-in: the cookies of this profile are read through the browser itself (no decryption,
    so it also works with Chrome / Edge "app-bound" cookie protection) and handed to yt-dlp as a cookies file.
  * Sites that only show their videos to a real browser (Threads): the page is opened invisibly and the video
    addresses are read from it.
The DevTools port only listens on 127.0.0.1 and is only open while the app uses it.
"""
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.request

import paths

NOWINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PROFILE = os.path.join(paths.DATA, "web")
RECORD = os.path.join(paths.DATA, "web-browser.json")     # port + process of the browser this app started last
UA_FILE = os.path.join(paths.DATA, "web-ua.txt")          # the browser's normal name, so sites see Edge / Chrome
_lock = threading.RLock()
_procs = {}            # "window" / "headless" -> {"proc": Popen or None, "port": int, "pid": int or None}
_last_use = [0.0]      # the invisible browser closes by itself after IDLE seconds without use
IDLE = 90
START_WAIT = 45        # a first start on a slow computer, or Edge restarting itself, can take a while
_job = [None]
APP_ORIGIN = [""]      # set by the server: the app's own page shows the sites inside the app (in-app browser)
_views = {}            # site -> DevTools id of its page in the app profile


def _origins():
    return ",".join(x for x in ("http://127.0.0.1", APP_ORIGIN[0]) if x)


def _clean_env():
    env = dict(os.environ)
    env.pop("__COMPAT_LAYER", None)       # makes Edge restart itself (the app was opened from the installer)
    return env


# --------------------------------------------------------------------------- processes
def _tie_to_app(pid):
    """Windows: put the invisible browser in a job that closes it when the app ends, even after a crash."""
    if not paths.IS_WIN or not pid:
        return
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.OpenProcess.restype = wintypes.HANDLE
        if not _job[0]:
            class BASIC(ctypes.Structure):
                _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                            ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", wintypes.DWORD),
                            ("f", ctypes.c_size_t), ("g", wintypes.DWORD), ("h", wintypes.DWORD)]

            class IO(ctypes.Structure):
                _fields_ = [(n, ctypes.c_uint64) for n in "abcdef"]

            class EXT(ctypes.Structure):
                _fields_ = [("basic", BASIC), ("io", IO), ("p", ctypes.c_size_t), ("j", ctypes.c_size_t),
                            ("pp", ctypes.c_size_t), ("pj", ctypes.c_size_t)]
            job = k32.CreateJobObjectW(None, None)
            info = EXT()
            info.basic.LimitFlags = 0x2000                      # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info))
            _job[0] = job
        h = k32.OpenProcess(0x0101, False, int(pid))            # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if h:
            k32.AssignProcessToJobObject(wintypes.HANDLE(_job[0]), wintypes.HANDLE(h))
            k32.CloseHandle(wintypes.HANDLE(h))
    except Exception:
        pass


def _pid_alive(pid):
    if not pid:
        return False
    if paths.IS_WIN:
        import ctypes
        k32 = ctypes.WinDLL("kernel32")
        k32.OpenProcess.restype = ctypes.c_void_p
        h = k32.OpenProcess(0x00100000, False, int(pid))        # SYNCHRONIZE
        if not h:
            return False
        try:
            return k32.WaitForSingleObject(ctypes.c_void_p(h), 0) == 0x102   # WAIT_TIMEOUT: still running
        finally:
            k32.CloseHandle(ctypes.c_void_p(h))
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _kill(pid):
    if not pid:
        return
    try:
        if paths.IS_WIN:
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True, timeout=15,
                           creationflags=NOWINDOW)
        else:
            import signal
            os.kill(int(pid), signal.SIGTERM)
    except Exception:
        pass


def _answers(port, timeout=0.8):
    """/json/version of the browser on this DevTools port, or None."""
    if not port:
        return None
    try:
        return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout).read())
    except Exception:
        return None


def _is_headless(ver):
    return "headless" in ((ver or {}).get("User-Agent") or "").lower()


def _browser_pid(port):
    """Process id of the browser behind a DevTools port (Edge may have restarted itself as a new process)."""
    try:
        for p in _cdp(port, "SystemInfo.getProcessInfo", {}).get("processInfo") or []:
            if p.get("type") == "browser" and p.get("id"):
                return int(p["id"])
    except Exception:
        pass
    for pid, prt, _ in _scan():
        if prt == port:
            return pid
    return None


def _profile_in_use():
    if paths.IS_WIN:
        lf = os.path.join(PROFILE, "lockfile")
        if not os.path.exists(lf):
            return False
        try:
            open(lf, "rb").close()
            return False
        except OSError:
            return True
    return os.path.lexists(os.path.join(PROFILE, "SingletonLock"))


def _scan():
    """Main browser processes that use the app profile: [(pid, DevTools port or None, headless?)]."""
    import re
    exe = browser_path()
    if not exe:
        return []
    prof = os.path.normcase(os.path.abspath(PROFILE)).rstrip("\\/")
    try:
        if paths.IS_WIN:
            name = os.path.basename(exe).replace("'", "")
            ps = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_Process -Filter \"Name='%s'\" | "
                  "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }" % name)
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                                 timeout=25, creationflags=NOWINDOW, encoding="utf-8", errors="replace").stdout
        else:
            out = subprocess.run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, timeout=15,
                                 encoding="utf-8", errors="replace").stdout
    except Exception:
        return []
    found = []
    for line in (out or "").splitlines():
        line = line.strip()
        pid, _, cl = line.partition("\t") if paths.IS_WIN else line.partition(" ")
        if not pid.isdigit() or "--type=" in cl:
            continue
        m = re.search(r'--user-data-dir="?([^"]+?)"?(?:\s--|\s*$)', cl)
        if not m or os.path.normcase(os.path.abspath(m.group(1).strip())).rstrip("\\/") != prof:
            continue
        port = re.search(r"--remote-debugging-port=(\d+)", cl)
        found.append((int(pid), int(port.group(1)) if port else None, "--headless" in cl))
    return found


def _remember(port, pid):
    try:
        with open(RECORD, "w", encoding="utf-8") as f:
            json.dump({"port": port, "pid": pid}, f)
    except OSError:
        pass


def _forget():
    try:
        os.remove(RECORD)
    except OSError:
        pass


def _running():
    """The browser that holds the app profile right now, if any: (pid, port or None, headless?)."""
    try:
        with open(RECORD, encoding="utf-8") as f:
            r = json.load(f)
        ver = _answers(r.get("port"))
        if ver:
            return r.get("pid"), r["port"], _is_headless(ver)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if not _profile_in_use():
        return None
    for pid, port, headless in _scan():
        ver = _answers(port)
        return pid, (port if ver else None), (_is_headless(ver) if ver else headless)
    return None


def _end(pid, port):
    """Close a browser of the app profile: politely first, then by force."""
    if port and _answers(port):
        try:
            _cdp(port, "Browser.close", {})
        except Exception:
            pass
    end = time.time() + 8
    while time.time() < end and ((pid and _pid_alive(pid)) or (port and _answers(port, 0.4))):
        time.sleep(0.25)
    if pid and _pid_alive(pid):
        _kill(pid)
    end = time.time() + 5                  # the profile is only free once every part of the browser has gone
    while time.time() < end and _profile_in_use():
        time.sleep(0.25)
    _forget()


def _adopt(kind, pid, port):
    _procs[kind] = {"proc": None, "port": port, "pid": pid}
    if kind == "headless":
        _tie_to_app(pid)
        _last_use[0] = time.time()
        threading.Thread(target=_watch_idle, daemon=True).start()


def _take_over(kind, url=None):
    """A browser already holds the profile (left from an earlier run, or Edge restarted itself): use it if it fits,
    otherwise close it so a new one can start. Returns its DevTools port when it is used."""
    found = _running()
    if not found:
        return None
    pid, port, headless = found
    if port and (kind == "headless" or not headless):
        _adopt("headless" if headless else "window", pid, port)
        if kind == "window" and url:
            _cdp(port, "Target.createTarget", {"url": url, "newWindow": True})
        return port
    _end(pid, port)
    return None


def _watch_idle():
    while True:
        time.sleep(15)
        with _lock:
            if not _alive("headless"):
                return
            if time.time() - _last_use[0] > IDLE and not _alive("window"):
                stop_headless()
                return


def shutdown():
    """The app is closing: the invisible browser goes with it (a visible sign-in window stays open)."""
    try:
        stop_headless()
    except Exception:
        pass


def browser_path():
    if paths.IS_WIN:
        pf, pf86, la = os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", ""), os.environ.get("LOCALAPPDATA", "")
        cands = [os.path.join(b, *p) for p in (("Microsoft", "Edge", "Application", "msedge.exe"),
                                              ("Google", "Chrome", "Application", "chrome.exe"),
                                              ("BraveSoftware", "Brave-Browser", "Application", "brave.exe"))
                 for b in (pf86, pf, la) if b]
    elif paths.IS_MAC:
        cands = [f"/Applications/{a}.app/Contents/MacOS/{a}" for a in
                 ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium")]
    else:
        cands = [shutil.which(x) or "" for x in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge", "brave-browser")]
    return next((c for c in cands if c and os.path.isfile(c)), None)


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _alive(kind):
    p = _procs.get(kind)
    if not p:
        return None
    if (p["proc"] is not None and p["proc"].poll() is None) or _answers(p["port"], 0.5):
        return p
    _procs.pop(kind, None)
    return None


def _launch(kind, app_url=None):
    """Start the browser with the app profile. kind: 'window' (visible) or 'headless'. Returns the DevTools port."""
    exe = browser_path()
    if not exe:
        raise RuntimeError("No Chrome, Edge or Brave was found on this computer. Install one of them to use Accounts.")
    os.makedirs(PROFILE, exist_ok=True)
    port = _take_over(kind, app_url)
    if port:
        return port
    port = _free_port()
    args = [exe, f"--user-data-dir={PROFILE}", f"--remote-debugging-port={port}", f"--remote-allow-origins={_origins()}",
            "--no-first-run", "--no-default-browser-check", "--disable-features=Translate,msEdgeSidebarV2",
            "--disable-quic",         # some networks damage it; the ordinary connection works everywhere
            "--disable-sync", "--password-store=basic" if not paths.IS_WIN else "--disable-background-mode"]
    if kind == "headless":
        args += ["--headless=new", "--window-size=1280,900"]
        try:        # the browser's normal name, learnt the first time (see view)
            with open(UA_FILE, encoding="utf-8") as f:
                ua = f.read().strip()
            if ua and "Headless" not in ua:
                args.append(f"--user-agent={ua}")
        except OSError:
            pass
        args.append("about:blank")
    else:
        args += [f"--app={app_url}" if app_url else "about:blank", "--window-size=1200,860"]
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=NOWINDOW, env=_clean_env())
    end, gone = time.time() + START_WAIT, None
    while time.time() < end:
        if _answers(port, 1):
            # Edge may have handed over to a new process of itself: track whichever one owns the port
            pid = proc.pid if proc.poll() is None else _browser_pid(port)
            _adopt(kind, pid, port)
            if proc.poll() is None:
                _procs[kind]["proc"] = proc
            _remember(port, pid)
            return port
        if proc.poll() is not None:
            gone = gone or time.time()
            if time.time() - gone > 10:       # it never came up: another copy took the request, or it crashed
                port2 = _take_over(kind)
                if port2:
                    return port2
                break
        time.sleep(0.2)
    if proc.poll() is None:
        proc.kill()
    for pid, prt, _ in _scan():           # never leave a half-started browser holding the profile
        if prt == port:
            _kill(pid)
    raise RuntimeError("The browser could not be started.")


def _port():
    """DevTools port of the running profile (visible window first), starting it invisibly if needed."""
    with _lock:
        if own_window():
            raise RuntimeError(IN_WINDOW)
        _last_use[0] = time.time()
        for k in ("window", "headless"):
            p = _alive(k)
            if p:
                return p["port"]
        return _launch("headless")


def stop_headless():
    with _lock:
        p = _alive("headless")
        if p:
            _end(p["pid"], p["port"])
        _procs.pop("headless", None)
        _views.clear()


# --------------------------------------------------------------------------- a site in an ordinary window
IN_WINDOW = "A site is open in its own window. Finish there, then close that window."
_own = {"proc": None, "at": 0.0}


def own_window():
    """Is the app profile open in an ordinary browser window (see open_own_window)?"""
    p = _own["proc"]
    if p is None:
        return False
    if p.poll() is None or time.time() - _own["at"] < 3 or _profile_in_use():
        return True
    _own["proc"] = None
    _cache["at"] = 0
    return False


def open_own_window(url):
    """Some sites refuse to work or to sign in anywhere but in an ordinary window. This is one: the same browser and the
    same profile, not controlled by the app in any way. What is signed in there stays signed in inside the app."""
    exe = browser_path()
    if not exe:
        raise RuntimeError("No Chrome, Edge or Brave was found on this computer. Install one of them to use Accounts.")
    with _lock:
        if own_window():
            raise RuntimeError(IN_WINDOW)
        for k in ("window", "headless"):
            p = _alive(k)
            if p:
                _end(p["pid"], p["port"])
            _procs.pop(k, None)
        _views.clear()
        left = _running()
        if left:
            _end(left[0], left[1])
        os.makedirs(PROFILE, exist_ok=True)
        _own.update(at=time.time(), proc=subprocess.Popen(
            [exe, f"--user-data-dir={PROFILE}", "--no-first-run", "--no-default-browser-check", "--disable-background-mode",
             "--new-window", url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_clean_env()))


def close_own_window():
    """Close that window the way its own X button does, so everything signed in is saved."""
    p = _own["proc"]
    if p is None:
        return
    pids = [p.pid] if p.poll() is None else [x[0] for x in _scan()]
    for pid in pids:
        try:
            if paths.IS_WIN:
                subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, timeout=15, creationflags=NOWINDOW)
            else:
                os.kill(pid, 15)
        except Exception:
            pass
    end = time.time() + 10
    while time.time() < end and own_window():
        time.sleep(0.3)


def _ws(url):
    from websockets.sync.client import connect
    return connect(url, max_size=64 << 20, open_timeout=10, origin="http://127.0.0.1")


class Session:
    """One DevTools connection (browser level or one tab)."""

    def __init__(self, ws_url):
        self.ws, self.n = _ws(ws_url), 0

    def call(self, method, params=None, session=None, timeout=30):
        self.n += 1
        msg = {"id": self.n, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.ws.send(json.dumps(msg))
        end = time.time() + timeout
        while time.time() < end:
            r = json.loads(self.ws.recv(timeout=max(0.1, end - time.time())))
            if r.get("id") == self.n:
                if "error" in r:
                    raise RuntimeError(r["error"].get("message"))
                return r.get("result") or {}
        raise TimeoutError(method)

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def _browser_session(port):
    v = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=5))
    return Session(v["webSocketDebuggerUrl"])


def _cdp(port, method, params):
    s = _browser_session(port)
    try:
        return s.call(method, params)
    finally:
        s.close()


# --------------------------------------------------------------------------- accounts
SITES = {   # id: (name, start page, cookie domain, cookie that means "signed in")
    "youtube": ("YouTube", "https://www.youtube.com/", "youtube.com", ("SAPISID", "__Secure-3PAPISID", "LOGIN_INFO")),
    "facebook": ("Facebook", "https://www.facebook.com/", "facebook.com", ("c_user",)),
    "instagram": ("Instagram", "https://www.instagram.com/", "instagram.com", ("sessionid",)),
    "x": ("X", "https://x.com/", "x.com", ("auth_token",)),
    "tiktok": ("TikTok", "https://www.tiktok.com/", "tiktok.com", ("sessionid", "sessionid_ss")),
    "threads": ("Threads", "https://www.threads.com/", "threads.com", ("sessionid",)),
    "whatsapp": ("WhatsApp", "https://web.whatsapp.com/", "whatsapp.com", ()),
    "snapchat": ("Snapchat", "https://www.snapchat.com/", "snapchat.com", ("sc-a-session", "__Host-sc-a-session")),
    "vimeo": ("Vimeo", "https://vimeo.com/", "vimeo.com", ("vimeo",)),
    "google": ("Google", "https://www.google.com/", "google.com", ("SAPISID", "__Secure-3PAPISID")),
}
# other doors to a site whose front page answers with an error
OTHER_START = {"snapchat": ("https://www.snapchat.com/web", "https://accounts.snapchat.com/v2/login", "https://www.snapchat.com/spotlight")}
_cache = {"at": 0, "cookies": []}


def _belongs(domain, dom):
    """Is this cookie domain the site's own? ("netflix.com" is not "x.com".)"""
    d = (domain or "").lstrip(".").lower()
    return d == dom or d.endswith("." + dom)


_last_status = {}
last_error = [""]      # why the sign-in status could not be read (shown on the Accounts page)


# --------------------------------------------------------------------------- in-app browser
def _accepts_app(port):
    """Can the app's page talk to this browser? (A browser started by an older version may refuse it.)"""
    if not APP_ORIGIN[0]:
        return True
    try:
        v = _answers(port, 2)
        from websockets.sync.client import connect
        connect(v["webSocketDebuggerUrl"], open_timeout=5, origin=APP_ORIGIN[0]).close()
        return True
    except Exception:
        return False


def _major(text):
    import re
    m = re.search(r"(?:Chrome/)?(\d+)\.", text or "") if "Chrome/" not in (text or "") else re.search(r"Chrome/(\d+)", text)
    return m.group(1) if m else ""


def _wrong_name(ver):
    """Does the invisible browser introduce itself wrongly? Either as "Headless", or with the version it had before it
    updated itself: sites then see two versions at once, and strict ones answer "Bad request" or "try another browser"."""
    ua = ver.get("User-Agent") or ""
    return "HeadlessChrome" in ua or (_major(ver.get("Browser")) and _major(ua) != _major(ver.get("Browser")))


def _ua(ver):
    """The browser's normal name (the invisible mode calls itself "HeadlessChrome", which some sign-in pages refuse)."""
    import re
    ua = (ver.get("User-Agent") or "").replace("HeadlessChrome", "Chrome")
    full = (ver.get("Browser") or "").split("/")[-1]
    major = _major(full) or _major(ua) or "130"
    full = full or f"{major}.0.0.0"
    ua = re.sub(r"\b(Chrome|Edg)/[\d.]+", rf"\1/{major}.0.0.0", ua)     # the browser may have updated itself since
    name = "Microsoft Edge" if "Edg/" in ua else "Brave" if "brave" in (browser_path() or "").lower() else "Google Chrome"
    brands = [{"brand": name, "version": major}, {"brand": "Chromium", "version": major}, {"brand": "Not.A/Brand", "version": "99"}]
    import platform
    meta = {"brands": brands, "fullVersionList": [{"brand": b["brand"], "version": full if b["version"] == major else "99.0.0.0"}
                                                  for b in brands],
            "fullVersion": full, "platform": "Windows" if paths.IS_WIN else "macOS" if paths.IS_MAC else "Linux",
            "platformVersion": "10.0.0" if paths.IS_WIN else "14.0.0", "model": "", "mobile": False, "bitness": "64",
            "architecture": "arm" if platform.machine().lower() in ("arm64", "aarch64") else "x86"}
    return ua, meta


def view(site):
    """The page of a site inside the app: where the app's page connects to show it, and what to show."""
    if site not in SITES:
        raise KeyError(site)
    with _lock:
        port = _port()
        if not _accepts_app(port):            # started by an older version: start it again so the app may use it
            for k in ("window", "headless"):
                p = _alive(k)
                if p:
                    _end(p["pid"], p["port"])
                _procs.pop(k, None)
            _views.clear()
            port = _port()
        ver = _answers(port) or {}
        if _wrong_name(ver) and _alive("headless"):
            try:        # first time, or after a browser update: remember the right name and start again with it
                with open(UA_FILE, "w", encoding="utf-8") as f:
                    f.write(_ua(ver)[0])
                stop_headless()
                port = _port()
            except OSError:
                pass
        _last_use[0] = time.time()
        try:
            pages = {t["id"] for t in json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5))
                     if t.get("type") == "page"}
        except Exception:
            pages = set()
        tid, fresh = _views.get(site), False
        if tid not in pages:
            tid, fresh = _cdp(port, "Target.createTarget", {"url": "about:blank"})["targetId"], True
            _views[site] = tid
        ver = _answers(port) or {}
    ua, meta = _ua(ver)
    _cache["at"] = 0
    return {"ws": f"ws://127.0.0.1:{port}/devtools/page/{tid}", "browser_ws": ver.get("webSocketDebuggerUrl"),
            "target": tid, "url": SITES[site][1], "others": list(OTHER_START.get(site, ())), "browser": ver.get("Browser") or "", "fresh": fresh, "ua": ua, "meta": meta,
            "rename": _wrong_name(ver)}         # only when the name could not be fixed at the start: the browser's own is best


def save_page(target, kind, folder):
    """Save an open page as a PDF or as a picture of its whole length. Returns the file."""
    import base64
    import re
    with _lock:
        port = _port()
    tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5))
    tab = next((t for t in tabs if t.get("id") == target and t.get("type") == "page"), None)
    if not tab:
        raise RuntimeError("Open the page first.")
    s = Session(tab["webSocketDebuggerUrl"])
    try:
        if kind == "pdf":
            r = s.call("Page.printToPDF", {"printBackground": True, "preferCSSPageSize": False}, timeout=90)
        else:
            m = s.call("Page.getLayoutMetrics").get("cssContentSize") or {}
            clip = {"x": 0, "y": 0, "width": min(4000, m.get("width") or 1200), "height": min(15000, m.get("height") or 900), "scale": 1}
            r = s.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": True, "clip": clip}, timeout=90)
    finally:
        s.close()
    os.makedirs(folder, exist_ok=True)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", tab.get("title") or "page").strip(" .")[:90] or "page"
    dest, n = os.path.join(folder, f"{name}.{kind}"), 2
    while os.path.exists(dest):
        dest, n = os.path.join(folder, f"{name} ({n}).{kind}"), n + 1
    with open(dest, "wb") as f:
        f.write(base64.b64decode(r["data"]))
    return dest


def touch():
    """The app still shows sites: keep the invisible browser running."""
    _last_use[0] = time.time()
    _cache["at"] = 0


def close_view(site):
    with _lock:
        tid = _views.pop(site, None)
        p = _alive("headless") or _alive("window")
        if tid and p:
            try:
                _cdp(p["port"], "Target.closeTarget", {"targetId": tid})
            except Exception:
                pass


def all_cookies(max_age=20):
    with _lock:
        if time.time() - _cache["at"] < max_age:
            return _cache["cookies"]
        port = _port()
        cookies = _cdp(port, "Storage.getCookies", {}).get("cookies") or []
        _cache.update(at=time.time(), cookies=cookies)
        return cookies


def profile_exists():
    return os.path.isdir(os.path.join(PROFILE, "Default"))


def status():
    """{site: signed in?} - cheap when the profile was never used."""
    if not profile_exists() or not browser_path():
        return {k: False for k in SITES}
    if own_window():
        return {k: _last_status.get(k, False) for k in SITES}
    try:
        cookies = all_cookies()
        last_error[0] = ""
    except Exception as ex:
        last_error[0] = str(ex) or "The browser could not be started."
        return {k: False for k in SITES}
    out = {}
    for k, (_, _, dom, names) in SITES.items():
        mine = [c for c in cookies if _belongs(c.get("domain"), dom)]
        out[k] = any(c["name"] in names for c in mine) if names else bool(mine)
    _last_status.update(out)
    return out


def sign_out(site, cache=False):
    _, _, dom, _ = SITES[site]
    with _lock:
        port = _port()
        origins = {"/".join(SITES[site][1].split("/")[:3])}
        mine = lambda: [c for c in all_cookies(0) if _belongs(c.get("domain"), dom)]
        gone = mine()
        if gone:           # one by one: a single odd cookie must never keep the others from being removed
            origins |= {"https://" + c["domain"].lstrip(".") for c in gone}
            b = _browser_session(port)
            try:
                tid = b.call("Target.createTarget", {"url": "about:blank", "background": True})["targetId"]
                sid = b.call("Target.attachToTarget", {"targetId": tid, "flatten": True})["sessionId"]
                for c in gone:
                    x = {k: c[k] for k in ("name", "domain", "path", "partitionKey") if k in c}
                    try:
                        b.call("Network.deleteCookies", x, session=sid)
                    except Exception:
                        pass
                b.call("Target.closeTarget", {"targetId": tid})
            finally:
                b.close()
        for origin in origins:
            try:        # sites such as WhatsApp keep the sign-in in their own storage, not in cookies
                _cdp(port, "Storage.clearDataForOrigin", {"origin": origin, "storageTypes": "all"})
            except Exception:
                pass
        if cache and _views.get(site):
            try:
                s = Session(f"ws://127.0.0.1:{port}/devtools/page/{_views[site]}")
                s.call("Network.clearBrowserCache")
                s.close()
            except Exception:
                pass
    _cache["at"] = 0


def cookies_file(path, domains=None):
    """Write the profile's cookies (optionally only for some domains) as a Netscape cookies.txt for yt-dlp.
    Returns the number written."""
    rows = []
    for c in all_cookies():
        d = c.get("domain", "")
        if domains and not any(_belongs(d, x) for x in domains):
            continue
        exp = int(c.get("expires") or 0) if not c.get("session") else 0
        rows.append("\t".join([d, "TRUE" if d.startswith(".") else "FALSE", c.get("path", "/"),
                               "TRUE" if c.get("secure") else "FALSE", str(max(exp, 0)), c["name"], c.get("value", "")]))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("# Netscape HTTP Cookie File\n" + "\n".join(rows) + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return len(rows)


def site_for(url):
    u = (url or "").lower()
    for k, (_, _, dom, _) in SITES.items():
        if f"//{dom}" in u or f".{dom}" in u or (k == "x" and "twitter.com" in u) or (k == "threads" and "threads.net" in u) \
                or (k == "youtube" and "youtu.be" in u) or (k == "facebook" and "fb.watch" in u):
            return k
    return None


# --------------------------------------------------------------------------- rendered pages (Threads)
_PAGE_JS = r"""(() => {
  const post = (v) => {            // the post a video belongs to: the nearest link to a post around it
    let a = v.parentElement;
    for (let i = 0; i < 14 && a; i++, a = a.parentElement) {
      const l = a.querySelector && a.querySelector('a[href*="/post/"]');
      if (l) return l.getAttribute('href');
    }
    return '';
  };
  const vids = [...document.querySelectorAll('video')].map(v => ({src: v.currentSrc || v.src || (v.querySelector('source') || {}).src || '',
      poster: v.poster || '', w: v.videoWidth, h: v.videoHeight, d: v.duration || 0, post: post(v)}));
  const meta = (p) => (document.querySelector(`meta[property="${p}"], meta[name="${p}"]`) || {}).content || '';
  return JSON.stringify({vids, title: meta('og:title') || document.title, desc: meta('og:description'),
      image: meta('og:image'), url: location.href});
})()"""


def render_videos(url, wait=12):
    """Open a page invisibly in the app profile and return {title, desc, image, url, videos:[{url,poster,...}]}."""
    with _lock:
        port = _port()
    s = _browser_session(port)
    try:
        tid = s.call("Target.createTarget", {"url": "about:blank", "background": True})["targetId"]
        sid = s.call("Target.attachToTarget", {"targetId": tid, "flatten": True})["sessionId"]
        try:
            s.call("Page.enable", session=sid)
            s.call("Page.navigate", {"url": url}, session=sid)
            end, info = time.time() + wait, {}
            while time.time() < end:
                time.sleep(1)
                r = s.call("Runtime.evaluate", {"expression": _PAGE_JS, "returnByValue": True}, session=sid)
                info = json.loads((r.get("result") or {}).get("value") or "{}")
                vids = [v for v in info.get("vids") or [] if v.get("src", "").startswith("http")]
                if vids and time.time() > end - wait + 3:
                    break
            info["videos"] = [v for v in info.get("vids") or [] if v.get("src", "").startswith("http")]
            return info
        finally:
            try:
                s.call("Target.closeTarget", {"targetId": tid})
            except Exception:
                pass
    finally:
        s.close()
