"""Find a video from a picture: a screenshot, a photo of a screen, a thumbnail or a poster.

1. Text in the picture is read on this computer (Windows' own text recognition, or Apple Vision on a Mac);
   nothing is sent anywhere for this. Links in the picture are used directly.
2. The biggest text (usually the title) and any channel name become a search.
3. The thumbnails of the results are compared with the picture, so the exact video comes first, marked as a match.
If the picture has no text, the user can send it to Google Lens with one click (only when they choose to).
"""
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import paths

NOWINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
UPLOADS = os.path.join(paths.DATA, "uploads")

_PS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$m = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Op($op, [Type]$t) { $task = $m.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(-1) | Out-Null; $task.Result }
[Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
$f = Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($args[0])) ([Windows.Storage.StorageFile])
$s = Wait-Op ($f.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$d = Wait-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder])
$b = Wait-Op ($d.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$e = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $e) { $e = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage((New-Object Windows.Globalization.Language 'en')) }
$r = Wait-Op ($e.RecognizeAsync($b)) ([Windows.Media.Ocr.OcrResult])
$out = foreach ($l in $r.Lines) {
  $ws = @($l.Words); if ($ws.Count -eq 0) { continue }
  $h = ($ws | ForEach-Object { $_.BoundingRect.Height } | Measure-Object -Average).Average
  [pscustomobject]@{ t = $l.Text; h = [double]$h; y = [double]$ws[0].BoundingRect.Y; x = [double]$ws[0].BoundingRect.X }
}
[Console]::OutputEncoding = [Text.Encoding]::UTF8
ConvertTo-Json -Compress -InputObject @($out)
"""

_MAC = r"""use framework "Vision"
use framework "Foundation"
use scripting additions
on run argv
  set u to current application's NSURL's fileURLWithPath:(item 1 of argv)
  set req to current application's VNRecognizeTextRequest's alloc()'s init()
  req's setRecognitionLevel:0
  set h to current application's VNImageRequestHandler's alloc()'s initWithURL:u options:(current application's NSDictionary's dictionary())
  h's performRequests:{req} |error|:(missing value)
  set out to ""
  repeat with o in (req's results() as list)
    set c to (o's topCandidates:1)'s firstObject()
    set bb to o's boundingBox()
    set hh to (item 2 of item 2 of bb) as real
    set yy to (item 2 of item 1 of bb) as real
    set out to out & ((c's |string|()) as text) & tab & hh & tab & (1 - yy) & linefeed
  end repeat
  return out
end run"""


def _prepare(src):
    """A PNG copy that text recognition reads well (small pictures are enlarged)."""
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
    w, h = im.size
    f = 1.0
    if max(w, h) < 1400:
        f = min(3.0, 1400 / max(w, h))
    if max(w, h) * f > 9000:
        f = 9000 / max(w, h)
    if f != 1.0:
        im = im.resize((int(w * f), int(h * f)), Image.LANCZOS)
    fd, out = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    im.save(out)
    return out, im.size[1]


def read_text(path):
    """Lines of text in the picture: [{t, h (relative size), y (0 top - 1 bottom)}]."""
    png, height = _prepare(path)
    try:
        if paths.IS_WIN:
            script = os.path.join(paths.DATA, "read-text.ps1")      # -File: so the picture's path reaches the script
            if not os.path.isfile(script) or open(script, encoding="utf-8-sig").read() != _PS:
                with open(script, "w", encoding="utf-8-sig") as f:
                    f.write(_PS)
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                "-File", script, png], capture_output=True, creationflags=NOWINDOW, timeout=90)
            raw = r.stdout.decode("utf-8", "replace").strip()
            lines = json.loads(raw) if raw.startswith(("[", "{")) else []
            lines = lines if isinstance(lines, list) else [lines]
            return [{"t": x["t"], "h": x["h"] / height, "y": x["y"] / height} for x in lines if x and x.get("t")]
        if paths.IS_MAC:
            r = subprocess.run(["osascript", "-l", "AppleScript", "-e", _MAC, png], capture_output=True, text=True, timeout=90)
            out = []
            for ln in r.stdout.splitlines():
                p = ln.split("\t")
                if len(p) >= 3 and p[0].strip():
                    try:
                        out.append({"t": p[0].strip(), "h": float(p[1].replace(",", ".")), "y": float(p[2].replace(",", "."))})
                    except ValueError:
                        pass
            return out
    except Exception:
        return []
    finally:
        try:
            os.remove(png)
        except OSError:
            pass
    return []


NOISE = re.compile(r"""^(subscribe|subscribed|join|share|download|save|clip|thanks|like|dislike|reply|comments?|views?|
    live|watch later|add to queue|more|skip|ad|sponsored|home|shorts|library|you|search|explore|trending|
    up next|recommended|playlist|mix|autoplay|related|for you|following|all|news|music|gaming|
    \d[\d.,]*\s*[kmb]?\s*(views?|subscribers?|likes?|comments?|watching)|\d+\s*(seconds?|minutes?|hours?|days?|weeks?|months?|years?)\s*ago|
    [\d:]+|\W+)$""", re.I | re.X)
URL = re.compile(r"(?:https?://|www\.)[^\s]+|(?:youtu\.be|youtube\.com|tiktok\.com|facebook\.com|fb\.watch|instagram\.com|vimeo\.com|threads\.(?:net|com)|x\.com)/[^\s]+", re.I)


def build_query(lines):
    """The words most likely to be the title (biggest text first), plus a channel name if one is shown."""
    links = []
    for ln in lines:
        for m in URL.findall(ln["t"]):
            u = m.rstrip(".,)")
            links.append(u if u.lower().startswith("http") else "https://" + u)
    good = []
    for ln in lines:
        t = re.sub(r"\s+", " ", ln["t"]).strip(" •|·-")
        t = re.sub(r"\b\d[\d.,]*\s*[KMB]?\s*(views?|subscribers?)\b.*$", "", t, flags=re.I).strip()
        if len(t) < 3 or NOISE.match(t) or URL.search(t):
            continue
        if sum(c.isalpha() for c in t) < 3:
            continue
        good.append({**ln, "t": t})
    if not good:
        return "", links, None
    # the title: the biggest line that reads like a sentence (logos and stickers are big but only a word or two),
    # with lines of almost the same size right next to it
    sentences = [g for g in good if len(g["t"].split()) >= 3] or good
    head = max(sentences, key=lambda g: g["h"])
    title = sorted([g for g in sentences if g["h"] >= head["h"] * 0.85 and abs(g["y"] - head["y"]) < head["h"] * 4],
                   key=lambda g: g["y"])
    words = " ".join(g["t"] for g in title).split()
    if len(words) < 3:                        # a short headline: add the next biggest lines
        rest = sorted([g for g in good if g not in title], key=lambda g: -g["h"])[:2]
        words += " ".join(g["t"] for g in rest).split()
    handle = next((m.group(0) for g in good for m in [re.search(r"@[\w.]{3,}", g["t"])] if m), None)
    q = " ".join(words[:14])
    if handle and handle.lower() not in q.lower():
        q += " " + handle
    return q, links, handle


def _dhash(im, size=16):
    from PIL import Image
    g = im.convert("L").resize((size + 1, size), Image.LANCZOS)
    px = list(g.getdata())
    bits = 0
    for r in range(size):
        for c in range(size):
            bits = (bits << 1) | (px[r * (size + 1) + c] > px[r * (size + 1) + c + 1])
    return bits


def _crops(im):
    """The picture itself and every 16:9 area inside it where a video frame could be (screenshots show a lot more,
    phone photos of a screen are tilted a little): many sizes and positions, searched on a small copy."""
    from PIL import Image
    im = im.copy()
    im.thumbnail((640, 640), Image.LANCZOS)
    w, h = im.size
    out = [im]
    for i in range(15):
        scale = 1.0 - i * 0.05
        cw = int(w * scale)
        ch = int(cw * 9 / 16)
        if ch > h:
            ch = int(h * scale)
            cw = int(ch * 16 / 9)
        if cw < 64 or ch < 36:
            continue
        steps = 2 + i // 2
        for ix in range(steps + 1):
            for iy in range(steps + 1):
                x, y = int((w - cw) * ix / steps), int((h - ch) * iy / steps)
                out.append(im.crop((x, y, x + cw, y + ch)))
    return out


def similarity(picture_path, thumb_urls):
    """{url: 0..1} how alike the picture and each thumbnail are (1 = the same image)."""
    from PIL import Image, ImageOps
    import requests
    im = ImageOps.exif_transpose(Image.open(picture_path)).convert("RGB")
    hashes = [_dhash(c) for c in _crops(im)]

    def one(u):
        try:
            r = requests.get(u, timeout=10)
            t = Image.open(io.BytesIO(r.content)).convert("RGB")
            w, h = t.size
            if h and w / h < 1.5:                 # 4:3 thumbnails have black bars: use the picture area only
                t = t.crop((0, int(h * 0.125), w, int(h * 0.875)))
            th = _dhash(t)
            best = min(bin(th ^ x).count("1") for x in hashes)
            return u, max(0.0, 1 - best / 128)    # 0 = unrelated (half the bits differ), 1 = the same picture
        except Exception:
            return u, 0.0
    with ThreadPoolExecutor(8) as ex:
        return dict(ex.map(one, [u for u in thumb_urls if u]))


def save_upload(data, name="picture"):
    os.makedirs(UPLOADS, exist_ok=True)
    tok = uuid.uuid4().hex
    ext = (os.path.splitext(name)[1] or ".png").lower()[:6]
    p = os.path.join(UPLOADS, tok + ext)
    with open(p, "wb") as f:
        f.write(data)
    from PIL import Image
    try:
        Image.open(p).verify()
    except Exception:
        os.remove(p)
        raise ValueError("This file is not a picture.")
    return tok, p


def path_of(tok):
    if not re.fullmatch(r"[0-9a-f]{32}", tok or ""):
        return None
    for n in os.listdir(UPLOADS) if os.path.isdir(UPLOADS) else []:
        if n.startswith(tok):
            return os.path.join(UPLOADS, n)
    return None


LENS_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Google Lens</title>
<style>body{font:16px system-ui,sans-serif;background:#111;color:#eee;display:grid;place-items:center;height:100vh;margin:0}</style></head>
<body><form id="f" method="POST" enctype="multipart/form-data" action="https://lens.google.com/v3/upload">
<input type="file" name="encoded_image" id="i" hidden></form><p>Opening Google Lens...</p>
<script>
fetch("/lens/%s/image").then(r => r.blob()).then(b => {
  const dt = new DataTransfer(); dt.items.add(new File([b], "picture" + (b.type === "image/png" ? ".png" : ".jpg"), {type: b.type}));
  const i = document.getElementById("i"); i.files = dt.files; document.getElementById("f").submit();
});
</script></body></html>"""


_lock = threading.Lock()
