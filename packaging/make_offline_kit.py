"""Build the offline installer kit: one folder (and one zip) with every installer, a "Start here" guide,
the browser extension and SHA-256 checksums. Copy it to a USB stick, a shared drive or any website.

  # from files already built (used by GitHub Actions)
  python packaging/make_offline_kit.py --from-dir dist --version 1.6.0 --out build/kit

  # from a published GitHub release
  python packaging/make_offline_kit.py --release v1.6.0 --out "F:/Rit Downloader Installers"
"""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import ssl
import sys
import urllib.request
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
REPO = "SirrJay/rit-downloader"
SITE = "https://sirrjay.github.io/rit-downloader/"
FILES = {
    "RitDownloader-Setup-Windows.exe": "Windows",
    "RitDownloader-Portable-Windows.zip": "Windows",
    "RitDownloader-macOS-AppleSilicon.dmg": "Mac",
    "RitDownloader-macOS-Intel.dmg": "Mac",
}


def _ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(4 << 20), b""):
            h.update(b)
    return h.hexdigest()


def fetch_release(tag, dest):
    os.makedirs(dest, exist_ok=True)
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/tags/{tag}",
                                 headers={"User-Agent": "rit-kit", "Accept": "application/vnd.github+json"})
    rel = json.load(urllib.request.urlopen(req, context=_ctx(), timeout=30))
    for a in rel["assets"]:
        if a["name"] not in FILES:
            continue
        out = os.path.join(dest, a["name"])
        if os.path.isfile(out) and os.path.getsize(out) == a["size"]:
            print("  have", a["name"])
            continue
        print(f"  downloading {a['name']} ({human(a['size'])})...")
        with urllib.request.urlopen(urllib.request.Request(a["browser_download_url"], headers={"User-Agent": "rit-kit"}),
                                    context=_ctx(), timeout=120) as r, open(out + ".part", "wb") as f:
            shutil.copyfileobj(r, f, 4 << 20)
        os.replace(out + ".part", out)
    return tag.lstrip("v")


def build(src_dir, version, out_root, make_zip=True):
    kit = os.path.join(out_root, f"Rit Downloader {version}")
    if os.path.isdir(kit):
        shutil.rmtree(kit)
    os.makedirs(os.path.join(kit, "Windows"))
    os.makedirs(os.path.join(kit, "Mac"))
    sizes, sums = {}, []
    for name, sub in FILES.items():
        src = os.path.join(src_dir, name)
        if not os.path.isfile(src):
            print("  MISSING", name, "- skipped")
            continue
        dst = os.path.join(kit, sub, name)
        shutil.copy2(src, dst)
        sizes[name] = human(os.path.getsize(dst))
        sums.append(f"{sha256(dst)}  {sub}/{name}")
    # browser extension
    ext_zip = os.path.join(kit, "Browser-extension.zip")
    with zipfile.ZipFile(ext_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for f in os.listdir(os.path.join(ROOT, "extension")):
            z.write(os.path.join(ROOT, "extension", f), os.path.join("Rit Downloader extension", f))
    sums.append(f"{sha256(ext_zip)}  Browser-extension.zip")
    # guide
    html = open(os.path.join(ROOT, "packaging", "offline", "Start-here.html"), encoding="utf-8").read()
    for k, v in {"{{VERSION}}": version, "{{DATE}}": datetime.date.today().isoformat(), "{{SITE}}": SITE,
                 "{{SIZE_WIN_SETUP}}": sizes.get("RitDownloader-Setup-Windows.exe", "-"),
                 "{{SIZE_WIN_ZIP}}": sizes.get("RitDownloader-Portable-Windows.zip", "-"),
                 "{{SIZE_MAC_ARM}}": sizes.get("RitDownloader-macOS-AppleSilicon.dmg", "-"),
                 "{{SIZE_MAC_INTEL}}": sizes.get("RitDownloader-macOS-Intel.dmg", "-")}.items():
        html = html.replace(k, v)
    with open(os.path.join(kit, "Start here.html"), "w", encoding="utf-8") as f:
        f.write(html)
    with open(os.path.join(kit, "SHA256SUMS.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(sums) + "\n")
    with open(os.path.join(kit, "READ ME.txt"), "w", encoding="utf-8") as f:
        f.write(f"Rit Downloader {version} - offline installers\r\n\r\n"
                "Open \"Start here.html\" for step-by-step instructions.\r\n\r\n"
                "Windows 10/11 (64-bit): Windows\\RitDownloader-Setup-Windows.exe\r\n"
                "   (or Windows\\RitDownloader-Portable-Windows.zip - no installation needed)\r\n"
                "Mac with Apple Silicon (M1-M4): Mac/RitDownloader-macOS-AppleSilicon.dmg\r\n"
                "Mac with Intel processor:      Mac/RitDownloader-macOS-Intel.dmg\r\n\r\n"
                "No internet connection is needed to install.\r\n"
                f"Updates: {SITE}\r\n")
    print("kit folder:", kit)
    if make_zip:
        zpath = os.path.join(out_root, f"RitDownloader-{version}-Offline-Installers.zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:   # installers are already compressed
            for dp, _, fn in os.walk(kit):
                for f in fn:
                    full = os.path.join(dp, f)
                    z.write(full, os.path.relpath(full, out_root))
        print("kit zip:   ", zpath, human(os.path.getsize(zpath)))
    return kit


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-dir")
    ap.add_argument("--release")
    ap.add_argument("--version")
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "kit"))
    ap.add_argument("--no-zip", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    if a.release:
        cache = os.path.join(a.out, "_downloads")
        version = fetch_release(a.release, cache)
        build(cache, a.version or version, a.out, not a.no_zip)
    elif a.from_dir:
        if not a.version:
            sys.exit("--version is required with --from-dir")
        build(a.from_dir, a.version, a.out, not a.no_zip)
    else:
        sys.exit("use --release vX.Y.Z or --from-dir DIR --version X.Y.Z")
