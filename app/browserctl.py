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
_lock = threading.RLock()
_procs = {}            # "window" / "headless" -> (Popen, port)
_last_use = [0.0]      # the invisible browser closes by itself after IDLE seconds without use
IDLE = 90
_job = [None]


def _tie_to_app(proc):
    """Windows: put the invisible browser in a job that closes it when the app ends, even after a crash."""
    if not paths.IS_WIN:
        return
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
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
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            job = k32.CreateJobObjectW(None, None)
            info = EXT()
            info.basic.LimitFlags = 0x2000                      # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info))
            _job[0] = job
        k32.AssignProcessToJobObject(wintypes.HANDLE(_job[0]), wintypes.HANDLE(int(proc._handle)))
    except Exception:
        pass


def _close_stale():
    """An invisible browser left over from an earlier run still holds the profile: close it first."""
    try:
        with open(os.path.join(PROFILE, "DevToolsActivePort"), encoding="utf-8") as f:
            port = int(f.readline().strip())
    except (OSError, ValueError):
        return
    if any(p[1] == port for p in _procs.values()):
        return
    try:
        ver = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).read())
    except Exception:
        return
    if "headless" in (ver.get("User-Agent") or "").lower():
        try:
            _cdp(port, "Browser.close", {})
            time.sleep(1)
        except Exception:
            pass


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
    return p if p and p[0].poll() is None else None


def _launch(kind, urls=(), app_url=None):
    """Start the browser with the app profile. kind: 'window' (visible) or 'headless'. Returns the DevTools port."""
    exe = browser_path()
    if not exe:
        raise RuntimeError("No Chrome, Edge or Brave was found on this computer. Install one of them to use Accounts.")
    os.makedirs(PROFILE, exist_ok=True)
    _close_stale()
    port = _free_port()
    args = [exe, f"--user-data-dir={PROFILE}", f"--remote-debugging-port={port}", "--remote-allow-origins=http://127.0.0.1",
            "--no-first-run", "--no-default-browser-check", "--disable-features=Translate,msEdgeSidebarV2",
            "--disable-sync", "--password-store=basic" if not paths.IS_WIN else "--disable-background-mode"]
    if kind == "headless":
        args += ["--headless=new", "--mute-audio", "--window-size=1280,900", "about:blank"]
    elif app_url:
        args += [f"--app={app_url}", "--window-size=1200,860"]
    else:
        args += list(urls)
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=NOWINDOW)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).read()
            _procs[kind] = (proc, port)
            if kind == "headless":
                _tie_to_app(proc)
                _last_use[0] = time.time()
                threading.Thread(target=_watch_idle, daemon=True).start()
            return port
        except Exception:
            if proc.poll() is not None:
                break
            time.sleep(0.15)
    proc.kill()
    raise RuntimeError("The browser could not be started.")


def _port():
    """DevTools port of the running profile (visible window first), starting it invisibly if needed."""
    with _lock:
        _last_use[0] = time.time()
        for k in ("window", "headless"):
            p = _alive(k)
            if p:
                return p[1]
        return _launch("headless")


def stop_headless():
    with _lock:
        p = _alive("headless")
        if p:
            try:
                _cdp(p[1], "Browser.close", {})
            except Exception:
                pass
            try:
                p[0].wait(5)
            except Exception:
                p[0].kill()
        _procs.pop("headless", None)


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
}
_cache = {"at": 0, "cookies": []}


def open_site(site):
    """Open a site in its own window of the app profile (the window shares the profile's sign-ins)."""
    url = SITES[site][1] if site in SITES else site
    with _lock:
        if _alive("window"):
            port = _procs["window"][1]
            try:
                _cdp(port, "Target.createTarget", {"url": url, "newWindow": True})
                return
            except Exception:
                pass
        stop_headless()                   # one browser per profile: the visible one takes over
        _launch("window", app_url=url)
    _cache["at"] = 0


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
    try:
        cookies = all_cookies()
    except Exception:
        return {k: False for k in SITES}
    out = {}
    for k, (_, _, dom, names) in SITES.items():
        mine = [c for c in cookies if c.get("domain", "").lstrip(".").endswith(dom)]
        out[k] = any(c["name"] in names for c in mine) if names else bool(mine)
    return out


def sign_out(site):
    _, _, dom, _ = SITES[site]
    with _lock:
        port = _port()
        for c in all_cookies(0):
            if c.get("domain", "").lstrip(".").endswith(dom):
                _cdp(port, "Network.deleteCookies", {"name": c["name"], "domain": c["domain"], "path": c.get("path", "/")})
        origin = "/".join(SITES[site][1].split("/")[:3])
        try:        # sites such as WhatsApp keep the sign-in in their own storage, not in cookies
            _cdp(port, "Storage.clearDataForOrigin", {"origin": origin, "storageTypes": "all"})
        except Exception:
            pass
    _cache["at"] = 0


def cookies_file(path, domains=None):
    """Write the profile's cookies (optionally only for some domains) as a Netscape cookies.txt for yt-dlp.
    Returns the number written."""
    rows = []
    for c in all_cookies():
        d = c.get("domain", "")
        if domains and not any(d.lstrip(".").endswith(x) for x in domains):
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
