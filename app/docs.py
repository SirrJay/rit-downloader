"""Documents: convert PDF, Word, Excel, PowerPoint, text and web pages to each other, and PDF tools
(merge, split, compress, protect, unlock, pages as pictures).

The best converter on the computer is used:
  1. Microsoft Office (Windows), driven invisibly. PDF to Word uses Word's own "PDF reflow", which keeps the
     layout, tables and pictures. Macros in the files are switched off.
  2. LibreOffice, when it is installed (Windows, macOS, Linux).
  3. Built-in converters: PDF pages as pictures, PDF text, Word to PDF / text / web page, text and web pages to PDF
     (through the app's own browser) and to Word. These keep the content; Office keeps the exact look.
"""
import glob
import io
import os
import shutil
import subprocess
import tempfile
import threading
import time

import paths

NOWINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

PDF_EXT = {"pdf"}
WORD_EXT = {"docx", "doc", "docm", "dotx", "odt", "rtf", "txt", "md", "markdown", "html", "htm", "xml", "wpd", "wps"}
SLIDE_EXT = {"pptx", "ppt", "pptm", "ppsx", "pps", "odp", "key"}
SHEET_EXT = {"xlsx", "xls", "xlsm", "xlsb", "ods", "csv", "tsv"}
EBOOK_EXT = {"epub"}
DOC_EXT = PDF_EXT | WORD_EXT | SLIDE_EXT | SHEET_EXT | EBOOK_EXT

# what each kind of document can become
TARGETS = {
    "pdf": ["docx", "doc", "odt", "rtf", "txt", "html", "png", "jpg"],
    "word": ["pdf", "docx", "doc", "odt", "rtf", "txt", "html"],
    "slides": ["pdf", "pptx", "ppt", "odp", "png", "jpg"],
    "sheet": ["pdf", "xlsx", "xls", "ods", "csv"],
    "ebook": ["pdf", "docx", "txt", "html"],
}
DOC_TARGETS = ["pdf", "docx", "doc", "odt", "rtf", "txt", "html", "pptx", "ppt", "odp", "xlsx", "xls", "ods", "csv", "png", "jpg"]


def group_of(path):
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    if ext in PDF_EXT:
        return "pdf"
    if ext in WORD_EXT:
        return "word"
    if ext in SLIDE_EXT:
        return "slides"
    if ext in SHEET_EXT:
        return "sheet"
    if ext in EBOOK_EXT:
        return "ebook"
    return None


# --------------------------------------------------------------------------- which converters this computer has
_found = {}


def _office_installed(prog):
    if not paths.IS_WIN:
        return False
    try:
        import winreg
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog + r"\CLSID"))
        return True
    except OSError:
        return False


def soffice():
    if "soffice" not in _found:
        c = [shutil.which("soffice"), shutil.which("libreoffice")]
        if paths.IS_WIN:
            for b in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
                c.append(os.path.join(b, "LibreOffice", "program", "soffice.exe"))
        elif paths.IS_MAC:
            c.append("/Applications/LibreOffice.app/Contents/MacOS/soffice")
        _found["soffice"] = next((x for x in c if x and os.path.isfile(x)), None)
    return _found["soffice"]


def engines():
    """{"word": bool, "excel": bool, "powerpoint": bool, "libreoffice": path or None}"""
    if "office" not in _found:
        _found["office"] = {"word": _office_installed("Word.Application"), "excel": _office_installed("Excel.Application"),
                            "powerpoint": _office_installed("PowerPoint.Application")}
    return dict(_found["office"], libreoffice=soffice())


# --------------------------------------------------------------------------- Microsoft Office (Windows)
_PS = r"""
param([string]$App, [string]$In, [string]$Out, [int]$Fmt)
$ErrorActionPreference = 'Stop'
$m = [Type]::Missing
$o = $null
try {
  if ($App -eq 'word') {
    $o = New-Object -ComObject Word.Application
    $o.Visible = $false; $o.DisplayAlerts = 0
    try { $o.AutomationSecurity = 3 } catch {}
    $d = $o.Documents.Open($In, $false, $true, $false)
    if ($Fmt -eq 2) { $d.SaveAs2($Out, 2, $m, $m, $false, $m, $m, $m, $m, $m, $m, 65001) }
    elseif ($Fmt -eq 17) { $d.ExportAsFixedFormat($Out, 17, $false, 0) }
    else { $d.SaveAs2($Out, $Fmt) }
    $d.Close(0)
  } elseif ($App -eq 'excel') {
    $o = New-Object -ComObject Excel.Application
    $o.Visible = $false; $o.DisplayAlerts = $false
    try { $o.AutomationSecurity = 3 } catch {}
    $b = $o.Workbooks.Open($In, 0, $true)
    if ($Fmt -eq -1) { $b.ExportAsFixedFormat(0, $Out) } else { $b.SaveAs($Out, $Fmt) }
    $b.Close($false)
  } else {
    $o = New-Object -ComObject PowerPoint.Application
    try { $o.AutomationSecurity = 3 } catch {}
    $p = $o.Presentations.Open($In, -1, 0, 0)
    $p.SaveAs($Out, $Fmt)
    $p.Close()
  }
  'OK'
} catch {
  [Console]::Error.WriteLine($_.Exception.Message); exit 3
} finally {
  if ($o) { try { $o.Quit() } catch {}; [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($o) }
}
"""
WORD_FMT = {"docx": 16, "doc": 0, "rtf": 6, "txt": 2, "html": 10, "pdf": 17, "odt": 23}
EXCEL_FMT = {"pdf": -1, "xlsx": 51, "xls": 56, "csv": 6, "ods": 60}
PPT_FMT = {"pdf": 32, "pptx": 24, "ppt": 1, "odp": 35}
_EXE = {"word": "WINWORD.EXE", "excel": "EXCEL.EXE", "powerpoint": "POWERPNT.EXE"}
_office_lock = threading.Lock()       # one Office conversion at a time: Office does not like being driven twice at once


def _automation_pids(app):
    """Running copies of this Office program (the one the app starts is the one that was not there before)."""
    import ctypes
    from ctypes import wintypes as W

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", W.DWORD), ("cntUsage", W.DWORD), ("th32ProcessID", W.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", W.DWORD), ("cntThreads", W.DWORD), ("th32ParentProcessID", W.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", W.DWORD), ("szExeFile", ctypes.c_wchar * 260)]
    k = ctypes.WinDLL("kernel32")
    k.CreateToolhelp32Snapshot.restype = W.HANDLE
    snap = k.CreateToolhelp32Snapshot(0x2, 0)                 # TH32CS_SNAPPROCESS
    out, e = set(), PE()
    e.dwSize = ctypes.sizeof(PE)
    try:
        ok = k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.szExeFile.upper() == _EXE[app]:
                out.add(int(e.th32ProcessID))
            ok = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return out


def _answer_dialogs(pids, stop):
    """Office invisible still asks things ("Word will now convert your PDF...", "it caused a serious error last time,
    open it anyway?"). Nobody can see those questions, so the usual answer is given, only in the Office the app started."""
    import ctypes
    from ctypes import wintypes as W
    u = ctypes.WinDLL("user32")
    CB = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)

    def txt(h):
        b = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(h, b, 256)
        return b.value.replace("&", "").strip().lower()

    def cls(h):
        b = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, b, 64)
        return b.value

    def on_top(h, _):
        pid = W.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids() and cls(h) == "#32770":
            buttons = []
            u.EnumChildWindows(h, CB(lambda c, _: (buttons.append(c) if cls(c) == "Button" else None) or True), 0)
            names = {txt(b): b for b in buttons}
            for want in ("ok", "yes", "open", "continue", "convert"):
                if want in names:
                    u.SendMessageW(names[want], 0x00F5, 0, 0)         # BM_CLICK
                    break
        return True
    while not stop.is_set():
        try:
            u.EnumWindows(CB(on_top), 0)
        except Exception:
            pass
        stop.wait(0.4)


def office_convert(app, src, dest, fmt, timeout=900):
    with _office_lock:
        before = _automation_pids(app)
        script = os.path.join(tempfile.gettempdir(), "rit-office.ps1")
        with open(script, "w", encoding="utf-8-sig") as f:
            f.write(_PS)
        mine = set()

        def pids():
            return mine
        stop = threading.Event()

        def find_mine():         # the Office started for this file (not one the user has open)
            while not stop.is_set() and not mine:
                mine.update(_automation_pids(app) - before)
                stop.wait(0.6)
        threading.Thread(target=find_mine, daemon=True).start()
        threading.Thread(target=_answer_dialogs, args=(pids, stop), daemon=True).start()
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script,
                                "-App", app, "-In", os.path.abspath(src), "-Out", os.path.abspath(dest), "-Fmt", str(fmt)],
                               capture_output=True, text=True, timeout=timeout, creationflags=NOWINDOW)
        except subprocess.TimeoutExpired:
            r = None
        finally:
            stop.set()
            time.sleep(0.5)
            for pid in mine | (_automation_pids(app) - before):     # never leave an invisible Office running
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NOWINDOW)
        if r is None:
            raise RuntimeError("Office took too long with this file.")
        if r.returncode or not os.path.exists(dest):
            msg = (r.stderr or r.stdout or "").strip().splitlines()
            raise RuntimeError((msg[-1] if msg else "Office could not convert this file.")[:300])


# --------------------------------------------------------------------------- LibreOffice
LO_FILTER = {"txt": "txt:Text (encoded):UTF8", "csv": "csv:Text - txt - csv (StarCalc):44,34,76,1", "html": "html"}


def lo_convert(src, dest, target, group):
    exe = soffice()
    out_dir = tempfile.mkdtemp(prefix="rit-lo-")
    profile = tempfile.mkdtemp(prefix="rit-lo-profile-")
    try:
        args = [exe, "--headless", "--norestore", "--nolockcheck", f"-env:UserInstallation=file:///{profile.replace(os.sep, '/')}"]
        if group == "pdf":
            args.append("--infilter=writer_pdf_import")
        args += ["--convert-to", LO_FILTER.get(target, target), "--outdir", out_dir, src]
        r = subprocess.run(args, capture_output=True, text=True, timeout=900, creationflags=NOWINDOW)
        made = glob.glob(os.path.join(out_dir, "*"))
        if not made:
            raise RuntimeError(((r.stderr or r.stdout or "").strip() or "LibreOffice could not convert this file.")[-300:])
        shutil.move(made[0], dest)
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
        shutil.rmtree(profile, ignore_errors=True)


# --------------------------------------------------------------------------- built-in converters
def pdf_pages_to_images(src, folder, fmt="png", dpi=200, progress=None):
    from pdfword import PDFIUM_LOCK
    with PDFIUM_LOCK:
        return _pages_to_images(src, folder, fmt, dpi, progress)


def _pages_to_images(src, folder, fmt, dpi, progress):
    import pypdfium2 as pdfium
    os.makedirs(folder, exist_ok=True)
    doc = pdfium.PdfDocument(src)
    n = len(doc)
    width = max(2, len(str(n)))
    try:
        for i in range(n):
            img = doc[i].render(scale=dpi / 72).to_pil()
            p = os.path.join(folder, f"page-{i + 1:0{width}d}.{fmt}")
            if fmt == "jpg":
                img.convert("RGB").save(p, "JPEG", quality=92, optimize=True, dpi=(dpi, dpi))
            else:
                img.save(p, "PNG", optimize=True, dpi=(dpi, dpi))
            if progress:
                progress((i + 1) / n * 100)
    finally:
        doc.close()
    return n


def pdf_text(src):
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(src)
    try:
        return [doc[i].get_textpage().get_text_range() for i in range(len(doc))]
    finally:
        doc.close()


def _docx_from_text(text, dest, markdown=False):
    import docx
    d = docx.Document()
    for line in text.replace("\r\n", "\n").split("\n"):
        s = line.rstrip()
        if markdown and s.startswith("#"):
            level = min(4, len(s) - len(s.lstrip("#")))
            d.add_heading(s.lstrip("#").strip(), level=level)
        elif markdown and s.lstrip().startswith(("- ", "* ")):
            d.add_paragraph(s.lstrip()[2:], style="List Bullet")
        else:
            d.add_paragraph(s)
    d.save(dest)


def _read_text(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeError:
            continue
    return raw.decode("utf-8", "replace")


def _html_of(src):
    """A web page made from a document, for the built-in converters."""
    import html as H
    ext = src.rsplit(".", 1)[-1].lower()
    if ext in ("docx", "docm", "dotx"):
        import mammoth
        with open(src, "rb") as f:
            body = mammoth.convert_to_html(f).value
    elif ext in ("md", "markdown"):
        import markdown
        body = markdown.markdown(_read_text(src), extensions=["tables", "fenced_code"])
    elif ext in ("html", "htm"):
        return _read_text(src)
    elif ext == "txt":
        body = f"<pre>{H.escape(_read_text(src))}</pre>"
    else:
        raise RuntimeError("Microsoft Office or LibreOffice is needed for this file.")
    return ("<!doctype html><html><head><meta charset='utf-8'><style>body{font-family:Calibri,Arial,sans-serif;font-size:11pt;"
            "line-height:1.4;margin:0}table{border-collapse:collapse}td,th{border:1px solid #999;padding:4px 8px}"
            "img{max-width:100%}pre{white-space:pre-wrap;font-family:Consolas,monospace;font-size:10pt}</style></head>"
            f"<body>{body}</body></html>")


def html_to_pdf(html, dest):
    """Print a web page to PDF with the app's own browser (A4, real margins, backgrounds kept)."""
    import base64
    import browserctl
    with browserctl._lock:
        port = browserctl._port()
    s = browserctl._browser_session(port)
    try:
        tid = s.call("Target.createTarget", {"url": "about:blank", "background": True})["targetId"]
        sid = s.call("Target.attachToTarget", {"targetId": tid, "flatten": True})["sessionId"]
        try:
            s.call("Page.enable", session=sid)
            fid = s.call("Page.getFrameTree", session=sid)["frameTree"]["frame"]["id"]
            s.call("Page.setDocumentContent", {"frameId": fid, "html": html}, session=sid)
            time.sleep(0.6)                                   # pictures inside the page
            data = s.call("Page.printToPDF", {"printBackground": True, "paperWidth": 8.27, "paperHeight": 11.69,
                                              "marginTop": 0.8, "marginBottom": 0.8, "marginLeft": 0.8, "marginRight": 0.8,
                                              "preferCSSPageSize": True}, session=sid, timeout=180)["data"]
        finally:
            try:
                s.call("Target.closeTarget", {"targetId": tid})
            except Exception:
                pass
    finally:
        s.close()
    with open(dest, "wb") as f:
        f.write(base64.b64decode(data))


def builtin_convert(src, dest, target, group, progress=None):
    """Returns a note about what was kept, or raises when this needs Office / LibreOffice."""
    ext = src.rsplit(".", 1)[-1].lower()
    if group == "pdf":
        if target == "txt":
            with open(dest, "w", encoding="utf-8") as f:
                f.write("\n\n\f".join(pdf_text(src)))
            return "Text only"
    elif group == "word":
        if target == "pdf":
            html_to_pdf(_html_of(src), dest)
            return "Made with the built-in converter: install Microsoft Word or LibreOffice for the exact look"
        if target == "html" and ext not in ("html", "htm"):
            with open(dest, "w", encoding="utf-8") as f:
                f.write(_html_of(src))
            return None
        if target == "txt":
            if ext in ("docx", "docm", "dotx"):
                import mammoth
                with open(src, "rb") as f:
                    text = mammoth.extract_raw_text(f).value
            elif ext in ("html", "htm"):
                import re
                import html as H
                text = H.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", "", _read_text(src))))
            else:
                text = _read_text(src)
            with open(dest, "w", encoding="utf-8") as f:
                f.write(text)
            return None
        if target == "docx" and ext in ("txt", "md", "markdown"):
            _docx_from_text(_read_text(src), dest, markdown=ext != "txt")
            return None
    elif group == "sheet" and target == "pdf" and ext in ("csv", "tsv"):
        import csv
        import html as H
        rows = list(csv.reader(io.StringIO(_read_text(src)), delimiter="\t" if ext == "tsv" else ","))
        html_to_pdf("<!doctype html><meta charset='utf-8'><style>table{border-collapse:collapse;font:9pt Calibri,Arial}"
                    "td{border:1px solid #aaa;padding:2px 6px}</style><table>" +
                    "".join("<tr>" + "".join(f"<td>{H.escape(c)}</td>" for c in r) + "</tr>" for r in rows) + "</table>", dest)
        return None
    raise RuntimeError("Microsoft Office or LibreOffice is needed for this conversion. Install LibreOffice (free), then try again.")


def convert(src, dest, target, progress=None, stage=None):
    """Convert one document. Returns a note for the results list (or None)."""
    group = group_of(src)
    if not group or target not in TARGETS.get(group, []):
        raise RuntimeError("This file cannot become that format.")
    ext = src.rsplit(".", 1)[-1].lower()
    say = stage or (lambda s: None)
    # pages / slides as pictures: as a PDF first, then each page
    if target in ("png", "jpg"):
        pdf, tmp = src, None
        if group != "pdf":
            tmp = os.path.join(tempfile.mkdtemp(prefix="rit-doc-"), "pages.pdf")
            convert(src, tmp, "pdf", stage=stage)
            pdf = tmp
        try:
            say("Making the pictures...")
            n = pdf_pages_to_images(pdf, dest, target, progress=progress)
        finally:
            if tmp:
                shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)
        return f"{n} pages" if n != 1 else "1 page"
    # PDF to a document you can edit: rebuilt by the app itself (fast, no Office needed, keeps the look)
    if group == "pdf" and target in ("docx", "doc", "odt", "rtf", "html"):
        import pdfword
        say("Reading the PDF...")
        tmp = dest if target == "docx" else os.path.join(tempfile.mkdtemp(prefix="rit-doc-"), "document.docx")
        try:
            n, scanned = pdfword.convert(src, tmp, progress)
            note = (f"{scanned} of {n} pages are scans (pictures of text) and stay pictures" if scanned else None)
            if target == "html":
                import mammoth
                with open(tmp, "rb") as f:
                    body = mammoth.convert_to_html(f).value
                with open(dest, "w", encoding="utf-8") as f:
                    f.write("<!doctype html><html><head><meta charset='utf-8'></head><body>" + body + "</body></html>")
            elif target != "docx":
                convert(tmp, dest, target, stage=stage)
            return note
        finally:
            if tmp != dest:
                shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)
    eng = engines()
    app = {"pdf": None, "word": "word", "ebook": None, "slides": "powerpoint", "sheet": "excel"}[group]
    fmts = {"word": WORD_FMT, "excel": EXCEL_FMT, "powerpoint": PPT_FMT}.get(app, {})
    errors = []
    if app and eng.get(app) and target in fmts and ext not in ("md", "markdown"):
        try:
            say({"word": "Converting with Microsoft Word...", "excel": "Converting with Microsoft Excel...",
                 "powerpoint": "Converting with Microsoft PowerPoint..."}[app])
            office_convert(app, src, dest, fmts[target], timeout=min(1800, 180 + os.path.getsize(src) / 50000))
            return None
        except Exception as ex:
            errors.append(str(ex))
    if eng.get("libreoffice"):
        try:
            say("Converting with LibreOffice...")
            lo_convert(src, dest, target, group)
            return None
        except Exception as ex:
            errors.append(str(ex))
    try:
        say("Converting...")
        return builtin_convert(src, dest, target, group, progress)
    except Exception as ex:
        if errors:
            raise RuntimeError(errors[0]) from ex
        raise


# --------------------------------------------------------------------------- PDF tools
def merge(files, dest):
    """Join PDFs and pictures, in this order, into one PDF."""
    from pypdf import PdfWriter
    from PIL import Image
    w = PdfWriter()
    for f in files:
        if f.lower().endswith(".pdf"):
            w.append(f)
        else:
            buf = io.BytesIO()
            im = Image.open(f)
            im = im.convert("RGB") if im.mode not in ("RGB", "L") else im
            im.save(buf, "PDF", resolution=float((im.info.get("dpi") or (150, 150))[0] or 150), quality=95)
            buf.seek(0)
            w.append(buf)
    with open(dest, "wb") as fh:
        w.write(fh)
    return len(w.pages)


def image_to_pdf(src, dest):
    return merge([src], dest)


def parse_ranges(text, n):
    """ "1-3, 5, 8-" -> [[0,1,2],[4],[7..n-1]] (pages counted from 1). Empty: every page on its own."""
    text = (text or "").replace(" ", "")
    if not text:
        return [[i] for i in range(n)]
    out = []
    for part in text.split(","):
        if not part:
            continue
        a, _, b = part.partition("-")
        lo = int(a) if a else 1
        hi = (int(b) if b else n) if "-" in part else lo
        lo, hi = max(1, lo), min(n, hi)
        if lo > hi:
            raise RuntimeError("These pages are not in the PDF.")
        out.append(list(range(lo - 1, hi)))
    return out


def split(src, folder, ranges=""):
    from pypdf import PdfReader, PdfWriter
    r = PdfReader(src)
    if r.is_encrypted:
        raise RuntimeError("This PDF has a password. Unlock it first.")
    groups = parse_ranges(ranges, len(r.pages))
    os.makedirs(folder, exist_ok=True)
    width = max(2, len(str(len(r.pages))))
    for g in groups:
        w = PdfWriter()
        for i in g:
            w.add_page(r.pages[i])
        name = f"pages {g[0] + 1:0{width}d}-{g[-1] + 1:0{width}d}.pdf" if len(g) > 1 else f"page {g[0] + 1:0{width}d}.pdf"
        with open(os.path.join(folder, name), "wb") as fh:
            w.write(fh)
    return len(groups)


def compress(src, dest, target_bytes=None, percent=None):
    """Make a PDF smaller: pictures in it are made lighter (only as much as needed), the rest is packed tighter.
    Text stays sharp, because it is not a picture."""
    from pypdf import PdfReader, PdfWriter
    from PIL import Image
    size = os.path.getsize(src)
    if percent:
        target_bytes = size * percent / 100
    steps = [(85, 2600), (75, 2000), (62, 1600), (50, 1300), (40, 1000), (30, 800)]
    best = None
    for q, edge in steps:
        r = PdfReader(src)
        if r.is_encrypted:
            raise RuntimeError("This PDF has a password. Unlock it first.")
        w = PdfWriter(clone_from=r)
        for page in w.pages:
            for img in page.images:
                try:
                    pic = img.image
                    if pic.mode in ("1",):
                        continue                                   # scanned black-and-white text: already tiny
                    if max(pic.size) > edge:
                        pic.thumbnail((edge, edge), Image.LANCZOS)
                    if pic.mode not in ("RGB", "L"):
                        pic = pic.convert("RGB")
                    img.replace(pic, quality=q)
                except Exception:
                    continue
            page.compress_content_streams()
        w.compress_identical_objects()
        buf = io.BytesIO()
        w.write(buf)
        data = buf.getvalue()
        if not best or len(data) < len(best[0]):
            best = (data, q)
        if not target_bytes or len(data) <= target_bytes:
            break
    if best[0] and len(best[0]) >= size:          # nothing to gain: keep the original as it is
        shutil.copy2(src, dest)
        return "This PDF is already as small as it can be without losing quality, so it was copied unchanged"
    with open(dest, "wb") as fh:
        fh.write(best[0])
    if target_bytes and len(best[0]) > target_bytes:
        return "As small as possible while the text stays readable"
    return f"Pictures at quality {best[1]}"


def protect(src, dest, password):
    from pypdf import PdfReader, PdfWriter
    if not password:
        raise RuntimeError("Type the password to use.")
    r = PdfReader(src)
    if r.is_encrypted:
        raise RuntimeError("This PDF already has a password.")
    w = PdfWriter(clone_from=r)
    w.encrypt(user_password=password, owner_password=None, algorithm="AES-256")
    with open(dest, "wb") as fh:
        w.write(fh)


def unlock(src, dest, password):
    from pypdf import PdfReader, PdfWriter
    r = PdfReader(src)
    if not r.is_encrypted:
        raise RuntimeError("This PDF has no password.")
    if not r.decrypt(password or ""):
        raise RuntimeError("The password is not right.")
    w = PdfWriter(clone_from=r)
    with open(dest, "wb") as fh:
        w.write(fh)


def page_count(path):
    try:
        if path.lower().endswith(".pdf"):
            from pypdf import PdfReader
            return len(PdfReader(path).pages)
    except Exception:
        pass
    return None
