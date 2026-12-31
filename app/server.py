"""Rit Downloader - local app server + tray icon.

Source:    python app/server.py [--no-browser]
Installed: RitDownloader.exe / Rit Downloader.app
"""
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

# Started from the installer's last page, Windows passes a compatibility setting down to every program the app opens.
# Edge then restarts itself to drop it, which looked like "the browser could not be started". Nothing here needs it.
os.environ.pop("__COMPAT_LAYER", None)

HOST, PORT = "127.0.0.1", int(os.environ.get("RIT_PORT") or 8765)
APP_URL = f"http://{HOST}:{PORT}/"

# ---- helper mode: native folder dialog in its own process ------------------------------
if __name__ == "__main__" and len(sys.argv) >= 4 and sys.argv[1] in ("--pick-folder", "--pick-file", "--pick-files"):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import engine_dialog  # noqa: E402  (tiny module, avoids importing yt-dlp)
    {"--pick-folder": engine_dialog.run, "--pick-file": engine_dialog.run_file,
     "--pick-files": engine_dialog.run_files}[sys.argv[1]](sys.argv[2], sys.argv[3])
    sys.exit(0)

import paths  # noqa: E402
from version import UPDATE_REPO, VERSION  # noqa: E402

# Windowed builds have no console: keep stray output from crashing, log errors to a file.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None or paths.FROZEN:
    sys.stderr = open(os.path.join(paths.DATA, "error.log"), "a", encoding="utf-8", buffering=1)


def already_running():
    try:
        with urllib.request.urlopen(APP_URL + "api/ping", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def open_window(extra=""):
    """Open the UI in a chromeless app window (Edge/Chrome), else the default browser."""
    url = APP_URL + extra
    if paths.IS_WIN:
        cands = [os.path.expandvars(p) for p in (
            r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
            r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
            r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
            r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
            r"%LocalAppData%\Google\Chrome\Application\chrome.exe")]
    elif paths.IS_MAC:
        cands = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                 "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
                 os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")]
    else:
        cands = []
    for exe in cands:
        if os.path.isfile(exe):
            try:
                subprocess.Popen([exe, f"--app={url}", "--window-size=1440,920"])
                return
            except Exception:
                pass
    webbrowser.open(url)


def claim_port():
    """Single instance: only one copy of the app may own the port. (Windows lets two programs share a port
    unless it is claimed exclusively; two copies then split requests and both run the download list.)"""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind((HOST, PORT))
    except OSError:
        s.close()
        raise
    s.listen(1024)
    return s


LISTEN = None
if __name__ == "__main__":
    for _i in range(60 if "--wait-port" in sys.argv else 1):   # after a restart, wait for the old copy to exit
        try:
            LISTEN = claim_port()
            break
        except OSError:
            time.sleep(0.25)
    if LISTEN is None:
        if "--no-browser" not in sys.argv and already_running():
            open_window()          # already running: just show it
        sys.exit(0)

# ---- import the engine (with a safety net for a broken yt-dlp update) -------------------
paths.setup_pylib()
try:
    import engine as E  # noqa: E402
except Exception:
    paths.discard_updates()
    for k in [m for m in sys.modules if m == "yt_dlp" or m.startswith(("yt_dlp.", "yt_dlp_ejs"))]:
        del sys.modules[k]
    sys.path[:] = [p for p in sys.path if paths.UPDATES not in p]
    import engine as E  # noqa: E402

from flask import Flask, abort, jsonify, make_response, request, send_file, send_from_directory  # noqa: E402

import auth  # noqa: E402

app = Flask(__name__, static_folder=paths.STATIC, static_url_path="/static")


@app.before_request
def guard():
    # Block DNS-rebinding and drive-by requests from other websites.
    host = (request.host or "").split(":")[0]
    if host not in ("127.0.0.1", "localhost"):
        abort(403)
    if request.method == "POST":
        origin = request.headers.get("Origin", "")
        if origin and not (origin.startswith(f"http://{HOST}") or origin.startswith("http://localhost")
                           or origin.startswith("chrome-extension://") or origin.startswith("extension://")):
            abort(403)
        if request.path in ("/api/tools/upload", "/api/picture"):
            # raw file bytes: only from the app's own window
            if not origin.startswith(f"http://{HOST}:{PORT}") or request.mimetype != "application/octet-stream":
                abort(403)
        elif not request.is_json:
            abort(415)
    # ---- app lock
    p = request.path
    if not p.startswith("/api/") or p == "/api/ping" or p.startswith("/api/auth/"):
        return None
    token = request.cookies.get(auth.COOKIE)
    if auth.check(token, touch=request.method == "POST"):
        return None
    origin = request.headers.get("Origin", "")
    if p == "/api/download" and origin.startswith(("chrome-extension://", "extension://")) and auth.any_session():
        return None  # browser extension may queue downloads while the app is unlocked
    return jsonify(error="locked", locked=True), 401


@app.after_request
def nocache(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/ping")
def ping():
    return jsonify(ok=True, app="rit-downloader", version=VERSION)


# ---- login / app lock ----------------------------------------------------------------
def _with_cookie(payload, token, remember=False):
    resp = make_response(jsonify(payload))
    resp.set_cookie(auth.COOKIE, token, httponly=True, samesite="Strict", path="/",
                    max_age=auth.REMEMBER_DAYS * 86400 if remember else None)
    return resp


@app.get("/api/auth/status")
def auth_status():
    st = auth.status(request.cookies.get(auth.COOKIE))
    st["language"] = E.settings.get().get("language") or ""
    st["data_dir"] = paths.DATA
    return jsonify(st)


@app.post("/api/auth/touch")
def auth_touch():
    return jsonify(ok=auth.check(request.cookies.get(auth.COOKIE), touch=True))


@app.post("/api/auth/setup")
def auth_setup():
    d = request.get_json() or {}
    token, err = auth.setup(d.get("user"), d.get("password"), d.get("hint", ""))
    if err:
        return jsonify(error=err), 400
    return _with_cookie({"ok": True}, token)


@app.post("/api/auth/login")
def auth_login():
    d = request.get_json() or {}
    token, err, wait = auth.login(d.get("user"), d.get("password"), bool(d.get("remember")))
    if err:
        return jsonify(error=err, wait=wait), 401
    return _with_cookie({"ok": True}, token, bool(d.get("remember")))


@app.post("/api/auth/logout")
def auth_logout():
    auth.logout(request.cookies.get(auth.COOKIE))
    resp = make_response(jsonify(ok=True))
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@app.post("/api/auth/update")
def auth_update():
    token = request.cookies.get(auth.COOKIE)
    if not auth.check(token, touch=True):
        return jsonify(error="locked", locked=True), 401
    d = request.get_json() or {}
    changes = {k: d[k] for k in ("user", "password", "hint", "enabled") if k in d}
    err = auth.update(token, d.get("current"), changes)
    if err:
        return jsonify(error=err), 400
    return jsonify(ok=True, status=auth.status(token))


@app.post("/api/auth/autolock")
def auth_autolock():
    token = request.cookies.get(auth.COOKIE)
    if not auth.check(token, touch=True):
        return jsonify(error="locked", locked=True), 401
    auth.set_auto_lock(int((request.get_json() or {}).get("minutes") or 0))
    return jsonify(ok=True)


@app.get("/api/settings")
def get_settings():
    return jsonify(E.settings.get())


@app.post("/api/settings")
def set_settings():
    return jsonify(E.settings.update(request.get_json() or {}))


@app.get("/api/system")
def system():
    info = E.system_info()
    info["version"] = VERSION
    info["frozen"] = paths.FROZEN
    return jsonify(info)


_app_update = {"checked": 0, "data": None}


@app.get("/api/app-update")
def app_update():
    """Checks the project's GitHub releases for a newer version of the app itself."""
    if not UPDATE_REPO:
        return jsonify(available=False)
    if time.time() - _app_update["checked"] > 6 * 3600:
        _app_update["checked"] = time.time()
        try:
            import json
            with E._urlopen(f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest", 10) as r:
                rel = json.load(r)
            latest = rel["tag_name"].lstrip("v")
            newer = paths.version_of("x-" + latest) > paths.version_of("x-" + VERSION)
            _app_update["data"] = {"available": newer, "latest": latest, "url": rel["html_url"]}
        except Exception:
            _app_update["data"] = None
    return jsonify(_app_update["data"] or {"available": False})


@app.post("/api/browse")
def browse():
    return jsonify(id=E.start_browse(request.get_json() or {}))


@app.get("/api/browse/<bid>")
def browse_poll(bid):
    b = E.browses.get(bid)
    if not b:
        abort(404)
    return jsonify(b.snapshot(int(request.args.get("since", 0))))


@app.post("/api/browse/<bid>/stop")
def browse_stop(bid):
    b = E.browses.get(bid)
    if b:
        b.cancel = True
    return jsonify(ok=True)


@app.post("/api/formats")
def formats():
    url = (request.get_json() or {}).get("url")
    try:
        return jsonify(E.get_formats(url))
    except Exception as ex:
        return jsonify(error=E.clean_error(ex)), 400


@app.post("/api/download")
def download():
    d = request.get_json() or {}
    items = d.get("items") or ([{"url": d["url"], "title": d.get("title", "")}] if d.get("url") else [])
    r = E.manager.add(items, d.get("options"), d.get("group"), force=bool(d.get("force")), schedule_at=d.get("schedule_at"))
    return jsonify(**r, skipped=r["already"] + r["queued"])


# ---- library: what is already downloaded, channel folders, "download new only" ----------
@app.post("/api/library/status")
def library_status():
    vids = (request.get_json() or {}).get("vids") or []
    return jsonify(E.library.status_map(vids[:5000], E.settings.get().get("redownload_deleted")))


@app.get("/api/library")
def library_overview():
    chans = E.library.list_channels()
    for c in chans:
        c["sync"] = E.sync_state.get(c["channel_id"])
    scan = {k: v for k, v in E.scan_state.items() if k != "duplicates"}
    scan["duplicates"] = (E.scan_state.get("duplicates") or [])[:300]
    return jsonify(totals=E.library.totals(), channels=chans, scan=scan,
                   moved={k: v["to"] for k, v in E.sync_state.items() if v.get("state") == "moved"})


@app.post("/api/library/sync")
def library_sync():
    d = request.get_json() or {}
    keys = d.get("keys")
    if keys == "all":
        keys = [c["channel_id"] for c in E.library.list_channels() if c.get("tracked") or c.get("url")
                or c["channel_id"].startswith("name:")]
    E.start_sync(keys or [], download=bool(d.get("download", False)))
    return jsonify(ok=True, keys=keys)


@app.post("/api/library/channel")
def library_channel():
    """Track / update a channel: {key | id+name+url, tracked, auto, opts}."""
    d = request.get_json() or {}
    key = d.get("key") or d.get("id")
    cid = None if (key or "").startswith("name:") else key
    name = d.get("name") or (E.library.get_channel(key) or {}).get("name")
    k = E.library.upsert_channel(cid, name, url=d.get("url"), thumb=d.get("thumb"),
                                 tracked=d.get("tracked"), auto=d.get("auto"), opts=d.get("opts"))
    if d.get("tracked") and not (E.library.get_channel(k) or {}).get("folder"):
        E.library.channel_folder(cid, name, E.settings.get()["download_dir"])
    return jsonify(ok=True, channel=E.library.get_channel(k))


@app.post("/api/library/channel/folder")
def library_channel_folder():
    key = (request.get_json() or {}).get("key")
    ch = E.library.get_channel(key)
    if not ch:
        abort(404)
    p = E.pick_folder(ch.get("folder") or E.settings.get()["download_dir"])
    if p:
        E.library.upsert_channel(None if key.startswith("name:") else key, ch.get("name"), folder=p)
    return jsonify(path=p)


@app.post("/api/library/remove")
def library_remove():
    E.library.remove_channel((request.get_json() or {}).get("key"))
    return jsonify(ok=True)


@app.post("/api/library/scan")
def library_scan():
    d = request.get_json() or {}
    extra = []
    if d.get("pick"):
        p = E.pick_folder(E.settings.get()["download_dir"])
        if not p:
            return jsonify(ok=False)
        extra.append(p)
    threading.Thread(target=E.scan_library, args=(extra,), daemon=True).start()
    return jsonify(ok=True)


@app.get("/api/jobs")
def jobs():
    return jsonify(jobs=E.manager.list(), stats=E.manager.stats(), hold=E.manager.hold_reason,
                   power=E.power_state.get("pending"), power_at=E.power_state.get("at"),
                   clip=E.clip_state if E.clip_state.get("url") or E.clip_state.get("text") else None)


# ---- files: delete (Recycle Bin), list per channel, play -----------------------------------
@app.post("/api/files/delete")
def files_delete():
    d = request.get_json() or {}
    paths = list(d.get("paths") or [])
    for v in d.get("vids") or []:                      # [{vid, mode}] from Browse
        fp = E.library.is_downloaded(v.get("vid"), v.get("mode") or "audio")
        if isinstance(fp, str):
            paths.append(fp)
    return jsonify(E.delete_files(paths, permanent=bool(d.get("permanent"))))


@app.get("/api/library/files")
def library_files():
    return jsonify(files=E.channel_files(request.args.get("key", "")))


@app.post("/api/library/forget")
def library_forget():
    d = request.get_json() or {}
    return jsonify(E.forget_channel(d.get("key"), delete=bool(d.get("delete"))))


@app.get("/api/media")
def media():
    """Stream a downloaded file to the built-in player (only files this app downloaded)."""
    path = request.args.get("path", "")
    if not E.is_known_path(path) or not os.path.isfile(path):
        abort(404)
    return send_file(path, conditional=True)


# ---- player: play every format, and stream online videos without downloading -------------
import streamer  # noqa: E402
streamer.settings_get = lambda: E.settings.get()
from flask import Response, stream_with_context  # noqa: E402


@app.get("/api/play/info")
def play_info():
    path = request.args.get("path", "")
    if not E.is_playable_path(path) or not os.path.isfile(path):
        abort(404)
    p = streamer.plan_local(path)
    return jsonify({k: v for k, v in p.items() if k not in ("v", "a")})


@app.get("/api/play/stream")
def play_stream():
    path = request.args.get("path", "")
    if not E.is_playable_path(path) or not os.path.isfile(path):
        abort(404)
    p = streamer.plan_local(path)
    if p["mode"] == "direct":
        return send_file(path, conditional=True)
    cmd, mime = streamer.local_cmd(path, p, float(request.args.get("t") or 0))
    return Response(stream_with_context(streamer.run_pipe(cmd)), mimetype=mime, headers={"Cache-Control": "no-store"})


@app.get("/api/play/wave")
def play_wave():
    """The shape of the sound, as a picture for the seek bar."""
    path = request.args.get("path", "")
    if not E.is_playable_path(path) or not os.path.isfile(path):
        abort(404)
    png = streamer.waveform(path)
    if not png:
        abort(404)
    return Response(png, mimetype="image/png", headers={"Cache-Control": "private, max-age=3600"})


@app.post("/api/files/savecopy")
def files_savecopy():
    d = request.get_json() or {}
    path, folder = d.get("path") or "", d.get("folder") or ""
    if not E.is_known_path(path) or not os.path.isfile(path):
        return jsonify(error="This file could not be found. It may have been moved or deleted."), 404
    if not os.path.isabs(folder) or not os.path.isdir(folder):
        return jsonify(error="Choose a folder."), 400
    try:
        return jsonify(ok=True, path=E.save_copy(path, folder))
    except OSError as ex:
        return jsonify(error=str(ex.strerror or ex)), 400


def _open_stream(d):
    s = E.settings.get()
    opts = E.ydl_opts_from_args(E.base_args(s) + ["--no-playlist"])
    opts["logger"] = E._QuietLogger()
    q = int(d.get("quality") or s.get("stream_quality") or 720)
    url = d.get("url")
    look = lambda o: streamer.open_remote(url, o, q, bool(d.get("audio")), fresh=bool(d.get("fresh")))
    tube = browserctl.site_for(url) == "youtube"
    if tube and time.time() < _robot[0] and not d.get("retry"):
        raise RuntimeError("Sign in to confirm you're not a bot")      # asked a moment ago: asking again makes it last longer
    try:
        return look(opts)
    except Exception as ex:
        code = E.classify_error(str(ex))[0]
        if code in ("bot", "ratelimit", "age", "private", "members"):
            mine = dict(opts)
            E.account_cookies(s, url, mine)                            # the sign-in from Accounts, when there is one
            if mine.get("cookiefile") and mine.get("cookiefile") != opts.get("cookiefile"):
                try:
                    return look(mine)
                except Exception as ex2:
                    ex, code = ex2, E.classify_error(str(ex2))[0]
        if tube and code == "bot":
            _robot[0] = time.time() + 600
        raise ex


_robot = [0.0]        # until when YouTube is left alone after it asked for a robot check


ROBOT = "YouTube asks this internet connection to prove that you are not a robot. Signing in to YouTube in Accounts solves it."


@app.post("/api/stream/open")
def stream_open():
    d = request.get_json() or {}
    if not d.get("url"):
        return jsonify(error="No link."), 400
    try:
        sess = _open_stream(d)
    except Exception as ex:
        code = E.classify_error(str(ex))[0]
        return jsonify(error=ROBOT if code == "bot" else E.clean_error(ex), code=code), 400
    return jsonify({k: sess.get(k) for k in ("id", "kind", "type", "duration", "title", "thumb", "channel", "vid",
                                             "height", "heights", "quality")})


@app.post("/api/stream/preload")
def stream_preload():
    """Look up the next online item in the background, so it starts at once when its turn comes."""
    d = request.get_json() or {}
    if d.get("url"):
        threading.Thread(target=lambda: _safe(_open_stream, d), daemon=True).start()
    return jsonify(ok=True)


def _safe(fn, *a):
    try:
        fn(*a)
    except Exception:
        pass


@app.get("/api/stream/<sid>")
def stream_play(sid):
    sess = streamer.sessions.get(sid)
    if not sess:
        abort(404)
    if sess["kind"] == "proxy":
        try:
            feed, status, hdrs = streamer.open_feed(sess["src"], sess.get("headers"), request.headers.get("Range"))
        except Exception:
            abort(502)
        hdrs.setdefault("Content-Type", sess.get("mime") or "application/octet-stream")

        def gen():
            try:
                yield from feed
            finally:
                feed.close()
        return Response(stream_with_context(gen()), status=status, headers=hdrs)
    cmd = streamer.remote_cmd(sess, float(request.args.get("t") or 0))
    return Response(stream_with_context(streamer.run_pipe(cmd)), mimetype="video/mp4", headers={"Cache-Control": "no-store"})


@app.post("/api/player/stop")
def player_stop():
    streamer.stop_all()
    return jsonify(ok=True)


@app.get("/api/player/items")
def player_items():
    return jsonify(items=E.player_items())


@app.post("/api/clip/dismiss")
def clip_dismiss():
    E.clip_state.update({"url": None, "text": None})
    return jsonify(ok=True)


@app.post("/api/jobs/action")
def jobs_action():
    d = request.get_json() or {}
    E.manager.action(d.get("ids", []), d.get("action"), d.get("at"))
    return jsonify(ok=True)


@app.post("/api/pick-folder")
def pick_folder():
    p = E.pick_folder(E.settings.get()["download_dir"])
    if p:
        E.settings.update({"download_dir": p})
    return jsonify(path=p, settings=E.settings.get())


@app.post("/api/open")
def open_path():
    d = request.get_json() or {}
    path = d.get("path") or E.settings.get()["download_dir"]
    return jsonify(ok=E.open_path(path, bool(d.get("select"))))


# ---- sign-in (cookies) ------------------------------------------------------------------
@app.post("/api/cookies/test")
def cookies_test():
    st = E.cookie_check(E.settings.get(), force=True)
    return jsonify(status=None if st is None else {k: st.get(k) for k in ("ok", "kind", "name", "count", "youtube", "error")})


@app.post("/api/cookies/file")
def cookies_file():
    cur = E.settings.get().get("cookies_file") or ""
    p = E.pick_file(os.path.dirname(cur) if cur else os.path.join(os.path.expanduser("~"), "Downloads"))
    if p:
        E.settings.update({"cookies_file": p, "cookies_browser": ""})
    st = E.cookie_check(E.settings.get(), force=True) if p else None
    return jsonify(path=p, settings=E.settings.get(),
                   status=None if st is None else {k: st.get(k) for k in ("ok", "kind", "name", "count", "youtube", "error")})


# ---- tools: convert, compress, resize ----------------------------------------------------
import tools  # noqa: E402
import browserctl  # noqa: E402
browserctl.APP_ORIGIN[0] = APP_URL.rstrip("/")       # the app's page shows the sites inside the app
import picsearch  # noqa: E402

tools.on_done = E.tool_done
tools.upload_root = picsearch.UPLOADS
tools.fallback_dir = lambda: os.path.join(E.settings.get()["download_dir"], "Rit Tools")
threading.Thread(target=tools.clean_uploads, args=(picsearch.UPLOADS,), daemon=True).start()


@app.post("/api/tools/add")
def tools_add():
    d = request.get_json() or {}
    files = [f for f in (d.get("files") or []) if isinstance(f, str)][:2000]
    ids = tools.manager.add(d.get("kind") or "convert", files, d.get("opts") or {})
    return jsonify(ok=True, added=len(ids), ids=ids)


@app.get("/api/tools/jobs")
def tools_jobs():
    return jsonify(jobs=tools.manager.list())


@app.post("/api/tools/action")
def tools_action():
    d = request.get_json() or {}
    tools.manager.action(d.get("ids") or [], d.get("action"))
    return jsonify(ok=True)


@app.post("/api/tools/pick")
def tools_pick():
    files = E.pick_files(os.path.expanduser("~"))
    return jsonify(files=E.file_infos(files))


@app.post("/api/tools/info")
def tools_info():
    return jsonify(files=E.file_infos((request.get_json() or {}).get("files") or []))


@app.post("/api/tools/folder")
def tools_folder():
    p = E.pick_folder(E.settings.get()["download_dir"])
    return jsonify(path=p)


def _upload(limit):
    """A file sent from the window (dropped or pasted): saved under the app's data folder."""
    name = os.path.basename(request.args.get("name") or "file")[:120]
    folder = os.path.join(picsearch.UPLOADS, os.urandom(8).hex())
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name or "file")
    size = 0
    with open(path, "wb") as f:
        while True:
            chunk = request.stream.read(1 << 20)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                f.close()
                os.remove(path)
                abort(413)
            f.write(chunk)
    return path


# ---- music separation engine (an add-on, installed when the user asks) ---------------------
import stems  # noqa: E402


@app.get("/api/stems/status")
def stems_status():
    return jsonify(stems.status())


@app.post("/api/stems/folder")
def stems_folder():
    p = ((request.get_json() or {}).get("folder") or "").strip()
    if not p or not os.path.isabs(p):
        return jsonify(error="Choose a folder."), 400
    if stems.status()["installing"]:
        return jsonify(error="Wait for the installation to finish."), 400
    c = stems._conf()
    c["stems_dir"] = p
    stems._save_conf(c)
    return jsonify(stems.status())


@app.post("/api/stems/install")
def stems_install():
    stems.install()
    return jsonify(ok=True)


@app.post("/api/stems/cancel")
def stems_cancel():
    stems.cancel_install()
    return jsonify(ok=True)


@app.post("/api/stems/remove")
def stems_remove():
    try:
        stems.remove()
    except RuntimeError as ex:
        return jsonify(error=str(ex)), 400
    return jsonify(ok=True)


@app.post("/api/tools/upload")
def tools_upload():
    return jsonify(files=E.file_infos([_upload(20 << 30)]))


# ---- search by picture --------------------------------------------------------------------
@app.post("/api/picture")
def picture_upload():
    data = request.get_data(cache=False)
    if not data or len(data) > 40 << 20:
        return jsonify(error="Choose a picture (up to 40 MB)."), 400
    try:
        tok, _ = picsearch.save_upload(data, request.args.get("name") or "picture.png")
    except ValueError as ex:
        return jsonify(error=str(ex)), 400
    return jsonify(token=tok)


@app.post("/api/picture/lens")
def picture_lens():
    tok = (request.get_json() or {}).get("token")
    if not picsearch.path_of(tok):
        abort(404)
    webbrowser.open(f"{APP_URL}lens/{tok}")
    return jsonify(ok=True)


@app.get("/lens/<tok>")
def lens_page(tok):
    if not picsearch.path_of(tok):
        abort(404)
    return picsearch.LENS_PAGE % tok


@app.get("/lens/<tok>/image")
def lens_image(tok):
    p = picsearch.path_of(tok)
    if not p:
        abort(404)
    return send_file(p)


# ---- accounts: sign in to social sites in the app's own browser profile ---------------------
@app.get("/api/accounts")
def accounts():
    st = browserctl.status()
    seen = sorted(set(E.settings.get().get("accounts_seen") or []) | {k for k, v in st.items() if v})
    seen = [k for k in seen if st.get(k, True)]           # signed out on the site itself: stop using it
    if seen != (E.settings.get().get("accounts_seen") or []):
        E.settings.update({"accounts_seen": seen})
    return jsonify(status=st, sites={k: {"name": v[0], "url": v[1]} for k, v in browserctl.SITES.items()},
                   browser=bool(browserctl.browser_path()), used=seen, error=browserctl.last_error[0])


@app.post("/api/accounts/view")
def accounts_view():
    """A site inside the app: where the page connects to show it (the app's own private browser profile)."""
    site = (request.get_json() or {}).get("site")
    if site not in browserctl.SITES:
        abort(400)
    try:
        v = browserctl.view(site)
    except Exception as ex:
        return jsonify(error=str(ex) or "The browser could not be started.", window=browserctl.own_window()), 400
    v["downloads"] = os.path.join(E.settings.get()["download_dir"], "Rit Accounts")
    return jsonify(v)


@app.post("/api/accounts/ping")
def accounts_ping():
    browserctl.touch()
    return jsonify(ok=True)


@app.post("/api/accounts/closeview")
def accounts_closeview():
    site = (request.get_json() or {}).get("site")
    if site in browserctl.SITES:
        browserctl.close_view(site)
    return jsonify(ok=True)


@app.get("/api/accounts/window")
def accounts_window():
    return jsonify(open=browserctl.own_window())


@app.post("/api/accounts/window")
def accounts_window_set():
    """A site in an ordinary window of the app's browser profile, for sites that refuse to work any other way."""
    d = request.get_json() or {}
    if d.get("close"):
        browserctl.close_own_window()
        return jsonify(open=browserctl.own_window())
    site, url = d.get("site"), str(d.get("url") or "")
    if site not in browserctl.SITES:
        abort(400)
    try:
        browserctl.open_own_window(url if url.startswith("https://") else browserctl.SITES[site][1])
    except Exception as ex:
        return jsonify(error=str(ex) or "The browser could not be started."), 400
    return jsonify(open=True)


@app.post("/api/accounts/repair")
def accounts_repair():
    """A site that keeps answering with an error: forget what it saved here and start clean (signs out of it)."""
    site = (request.get_json() or {}).get("site")
    if site not in browserctl.SITES:
        return jsonify(error="Unknown site."), 400
    try:
        browserctl.sign_out(site, cache=True)
    except Exception as ex:
        return jsonify(error=str(ex) or "The browser could not be started."), 400
    return jsonify(ok=True)


@app.post("/api/accounts/savepage")
def accounts_savepage():
    """The open page as a PDF or a full-length picture, in the "Rit Accounts" folder."""
    d = request.get_json() or {}
    folder = os.path.join(E.settings.get()["download_dir"], "Rit Accounts")
    try:
        path = browserctl.save_page(d.get("target"), "png" if d.get("kind") == "png" else "pdf", folder)
    except Exception as ex:
        return jsonify(error=str(ex) or "This page could not be saved."), 400
    return jsonify(ok=True, path=path)


@app.post("/api/accounts/signout")
def accounts_signout():
    site = (request.get_json() or {}).get("site")
    if site not in browserctl.SITES:
        abort(400)
    try:
        browserctl.sign_out(site)
    except Exception as ex:
        return jsonify(error=str(ex)), 400
    E.settings.update({"accounts_seen": [k for k in E.settings.get().get("accounts_seen") or [] if k != site]})
    return jsonify(ok=True)


# ---- library: get the sound of a video you have (or the video of a sound) -------------------
@app.post("/api/library/companion")
def library_companion():
    d = request.get_json() or {}
    return jsonify(E.companion(d.get("path"), d.get("want"), d.get("vid"), d.get("options") or {}))


@app.post("/api/power/cancel")
def power_cancel():
    E.cancel_power_action()
    return jsonify(ok=True)


@app.post("/api/update-ytdlp")
def update_ytdlp():
    ok, out = E.update_ytdlp()
    return jsonify(ok=ok, output=out, restart=ok and "up to date" not in out)


@app.post("/api/install-ffmpeg")
def install_ffmpeg():
    try:
        ok = E.install_ffmpeg()
    except Exception as ex:
        return jsonify(ok=False, output=str(ex))
    return jsonify(ok=ok)


def _exit():
    """Leave cleanly: save the download list and stop converters first."""
    try:
        E.manager.flush()
        streamer.stop_all()
        browserctl.shutdown()
    finally:
        os._exit(0)


def _restart():
    time.sleep(0.6)
    E.manager.flush()          # the new copy reads the list when it starts
    browserctl.shutdown()      # ...and must be able to open the browser profile again
    cmd = [sys.executable] if paths.FROZEN else [sys.executable, os.path.abspath(__file__)]
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(cmd + ["--no-browser", "--wait-port", "--resume-jobs"], creationflags=flags, close_fds=True)
    os._exit(0)


@app.post("/api/restart")
def restart():
    threading.Thread(target=_restart, daemon=True).start()
    return jsonify(ok=True)


@app.post("/api/quit")
def quit_app():
    threading.Thread(target=lambda: (time.sleep(0.5), _exit()), daemon=True).start()
    return jsonify(ok=True)


# ---- tray / menu-bar icon --------------------------------------------------------------
def run_tray():
    """Blocks on the main thread. Returns False if no tray is possible."""
    try:
        import pystray
        from PIL import Image
    except Exception:
        return False
    try:
        img = Image.open(os.path.join(paths.STATIC, "icon.png"))
        menu = pystray.Menu(
            pystray.MenuItem("Open Rit Downloader", lambda: open_window(), default=True),
            pystray.MenuItem("Open downloads folder", lambda: E.open_path(E.settings.get()["download_dir"])),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit (stops downloads)", lambda icon: (icon.stop(), _exit())),
        )
        icon = pystray.Icon("RitDownloader", img, f"Rit Downloader {VERSION}", menu)
        E.notifier = lambda title, msg: icon.notify(msg, title)
        icon.run()
        return True
    except Exception as ex:
        print("tray failed:", ex, file=sys.stderr)
        return False


def main():
    from waitress import serve
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, open_window).start()
    if "--no-tray" in sys.argv:
        serve(app, sockets=[LISTEN], threads=32, ident="rit", channel_timeout=300)
        return
    t = threading.Thread(target=lambda: serve(app, sockets=[LISTEN], threads=32, ident="rit", channel_timeout=300), daemon=True)
    t.start()
    if not run_tray():
        t.join()
    _exit()


if __name__ == "__main__":
    main()
