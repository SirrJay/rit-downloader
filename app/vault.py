"""Lock and unlock files with a password, in standard formats that open everywhere (nothing home-made).

Lock:    PDF -> PDF with a password (AES-256); Word / Excel / PowerPoint -> the same file, opened with a password in
         Office (AES-256); anything else -> a ZIP with a password (AES-256), which 7-Zip, WinRAR and others open.
Unlock:  the same formats, plus older Office files, 7z archives and ZIPs with the old ZIP encryption.
The password is always needed: files are never cracked. Originals are never changed.
"""
import os
import shutil
import zlib

OOXML = {"docx", "docm", "dotx", "xlsx", "xlsm", "pptx", "pptm", "ppsx"}
WRONG = "The password is not right."
NOT_LOCKED = "This file is not locked with a password."
UNKNOWN = "This kind of locked file cannot be opened here. PDF, Word, Excel, PowerPoint, ZIP and 7z files can."


def _ext(p):
    return p.rsplit(".", 1)[-1].lower() if "." in os.path.basename(p) else ""


def kind(path):
    """What the file really is, from its first bytes: pdf | office | zip | 7z | None."""
    with open(path, "rb") as f:
        head = f.read(1024)
    if b"%PDF-" in head:
        return "pdf"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "office"
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7z"
    if head.startswith(b"PK"):
        return "zip"
    return None


def _copy(fi, fo, tick, chunk=1 << 20):
    while True:
        b = fi.read(chunk)
        if not b:
            return
        fo.write(b)
        tick(len(b))


def _room(folder, need):
    free = shutil.disk_usage(folder).free
    if need > free - (200 << 20):
        raise RuntimeError("There is not enough free space for the unlocked files.")


# --------------------------------------------------------------------------- lock
def lock_kind(path):
    e = _ext(path)
    return "pdf" if e == "pdf" else "office" if e in OOXML else "zip"


def lock_office(src, dest, password):
    import msoffcrypto
    if kind(src) != "zip":
        raise RuntimeError("This file already has a password.")
    with open(src, "rb") as f, open(dest, "wb") as out:
        msoffcrypto.OfficeFile(f).encrypt(password, out)


def lock_zip(files, dest, password, progress):
    import pyzipper
    from pyzipper.zipfile_aes import AESZipInfo
    total, done = sum(os.path.getsize(f) for f in files) or 1, [0]

    def tick(n):
        done[0] += n
        progress(100 * done[0] / total)
    used = set()
    with pyzipper.AESZipFile(dest, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES, allowZip64=True) as z:
        z.setpassword(password.encode("utf-8"))
        for f in files:
            stem, dot = os.path.splitext(os.path.basename(f))
            name, n = stem + dot, 2
            while name.lower() in used:
                name, n = f"{stem} ({n}){dot}", n + 1
            used.add(name.lower())
            info = AESZipInfo.from_file(f, name)
            info.compress_type = pyzipper.ZIP_DEFLATED
            with open(f, "rb") as fi, z.open(info, "w", force_zip64=True) as fo:
                _copy(fi, fo, tick)


# --------------------------------------------------------------------------- unlock
def unlock_office(src, dest, password):
    import msoffcrypto
    with open(src, "rb") as f:
        try:
            o = msoffcrypto.OfficeFile(f)
            locked = o.is_encrypted()
        except Exception:
            raise RuntimeError(UNKNOWN) from None
        if not locked:
            raise RuntimeError(NOT_LOCKED)
        try:
            o.load_key(password=password)
            with open(dest, "wb") as out:
                o.decrypt(out)
        except Exception:
            raise RuntimeError(WRONG) from None


def _inside(folder, name):
    """Where an archive member goes: always inside the folder, whatever its name says."""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".", "..")]
    parts = ["".join("_" if c in ':*?"<>|' or ord(c) < 32 else c for c in p).rstrip(". ") or "_" for p in parts]
    p = os.path.abspath(os.path.join(folder, *parts)) if parts else None
    return p if p and p.startswith(os.path.abspath(folder) + os.sep) else None


def zip_locked(src):
    import zipfile
    with zipfile.ZipFile(src) as z:
        return any(i.flag_bits & 1 for i in z.infolist())


def unlock_zip(src, folder, password, progress):
    import pyzipper
    with pyzipper.AESZipFile(src) as z:
        items = [i for i in z.infolist() if not i.is_dir()]
        if not any(i.flag_bits & 1 for i in items):
            raise RuntimeError(NOT_LOCKED)
        total, done = sum(i.file_size for i in items) or 1, [0]
        _room(os.path.dirname(folder), total)

        def tick(n):
            done[0] += n
            if done[0] > total + (64 << 20):         # the archive lied about its size
                raise RuntimeError("This archive is damaged.")
            progress(100 * done[0] / total)
        for i in items:
            dest = _inside(folder, i.filename)
            if not dest:
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            pw = _zip_password(z, i, password) if i.flag_bits & 1 else None
            try:
                with z.open(i, pwd=pw) as fi, open(dest, "wb") as fo:
                    _copy(fi, fo, tick)
            except (pyzipper.BadZipFile, zlib.error, EOFError) as ex:
                # the old ZIP encryption only notices a wrong password once the content does not add up
                raise RuntimeError(WRONG if i.compress_type != 99 and i.flag_bits & 1 else "This archive is damaged.") from ex
        return len(items)


def _zip_password(z, info, password):
    last = None
    for enc in ("utf-8", "cp437", "cp1252"):         # archives made by other programs use other alphabets
        try:
            pw = password.encode(enc)
        except UnicodeEncodeError:
            continue
        if pw == last:
            continue
        last = pw
        try:
            with z.open(info, pwd=pw) as f:
                f.read(1)
            return pw
        except NotImplementedError:
            raise RuntimeError(UNKNOWN) from None
        except (RuntimeError, zlib.error, EOFError):
            continue
        except Exception:
            continue
    raise RuntimeError(WRONG)


def unlock_7z(src, folder, password, progress):
    import py7zr
    try:
        with py7zr.SevenZipFile(src, password=password) as z:
            if not z.password_protected:
                raise RuntimeError(NOT_LOCKED)
            files = [f for f in z.list() if not f.is_directory]
            total = sum(f.uncompressed or 0 for f in files)
            _room(os.path.dirname(folder), total)
            if any(not _inside(folder, f.filename) for f in files):
                raise RuntimeError("This archive is damaged.")
            os.makedirs(folder, exist_ok=True)
            progress(10)
            z.extractall(path=folder)               # py7zr refuses names that would leave the folder
            progress(100)
            return len(files)
    except RuntimeError:
        raise
    except py7zr.exceptions.UnsupportedCompressionMethodError:
        raise RuntimeError(UNKNOWN) from None
    except Exception:
        raise RuntimeError(WRONG) from None
