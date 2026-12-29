"""PDF to an editable Word document (.docx), without Microsoft Office.

Reads every character of the PDF with its position, size, weight, slant and colour (PDFium), then rebuilds the
document the way a person would retype it: lines become paragraphs, large text becomes headings, bullets become
lists, centred lines stay centred, bold / italic / colours / sizes are kept, pictures are put back where they were
(in their original quality), and every page keeps its size and starts on a new page in Word.
"""
import ctypes
import io
import os
import re
import threading
from collections import Counter

BULLETS = "•●▪■◦○◆◇►▸‣⁃–-*·"
_NUM = re.compile(r"^\(?([0-9]{1,3}|[a-zA-Z]|[ivxlcIVXLC]{1,5})[.)]\s+")


class Run:
    __slots__ = ("text", "size", "bold", "italic", "color", "font")

    def __init__(self, text, size, bold, italic, color, font):
        self.text, self.size, self.bold, self.italic, self.color, self.font = text, size, bold, italic, color, font


class Line:
    def __init__(self):
        self.runs, self.l, self.r, self.top, self.bottom = [], 1e9, -1e9, -1e9, 1e9

    @property
    def text(self):
        return "".join(r.text for r in self.runs)

    @property
    def size(self):
        c = Counter()
        for r in self.runs:
            c[r.size] += len(r.text.strip())
        return c.most_common(1)[0][0] if c else 0


def _font_name(raw):
    name = raw.split("+", 1)[-1]                          # subset prefix "ABCDEF+Calibri-Bold"
    name = re.split(r"[-,]", name)[0]
    name = re.sub(r"(MT|PS|Std|Pro)$", "", name)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).strip() or "Calibri"


def _page_lines(page, textpage):
    import pypdfium2.raw as R
    tp = textpage.raw
    n = textpage.count_chars()
    lines, cur, run = [], Line(), None
    last_r = [None]
    buf = (ctypes.c_char * 256)()
    flags = ctypes.c_int()
    r_, g_, b_, a_ = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
    last_font = {}
    mtx = R.FS_MATRIX()

    def end_line():
        nonlocal cur, run
        if cur.runs and cur.text.strip():
            lines.append(cur)
        cur, run = Line(), None
        last_r[0] = None
    for i in range(n):
        ch = chr(R.FPDFText_GetUnicode(tp, i) or 32)
        if ch in "\r\n":
            if ch == "\n":
                end_line()
            continue
        if ch == "\x02":                                   # soft hyphen at a line end
            ch = "-"
        scale = 1.0
        if R.FPDFText_GetMatrix(tp, i, ctypes.byref(mtx)):
            scale = abs(mtx.a * mtx.d - mtx.b * mtx.c) ** 0.5 or 1.0
        size = round(R.FPDFText_GetFontSize(tp, i) * scale * 2) / 2
        weight = R.FPDFText_GetFontWeight(tp, i)
        R.FPDFText_GetFontInfo(tp, i, buf, 256, ctypes.byref(flags))
        fname = buf.value.decode("latin-1", "replace")
        font = last_font.get(fname) or last_font.setdefault(fname, _font_name(fname))
        low = fname.lower()
        bold = weight >= 600 or "bold" in low or "black" in low or "heavy" in low
        italic = bool(flags.value & 64) or "italic" in low or "oblique" in low
        color = None
        if R.FPDFText_GetFillColor(tp, i, ctypes.byref(r_), ctypes.byref(g_), ctypes.byref(b_), ctypes.byref(a_)):
            if max(r_.value, g_.value, b_.value) > 60:
                color = (r_.value, g_.value, b_.value)
        if not ch.isspace():
            lft, btm, rgt, top = textpage.get_charbox(i)
            if cur.runs and btm < cur.bottom - max(size, cur.size or size) * 0.9:   # dropped to a new line without a break
                end_line()
            if last_r[0] is not None and lft - last_r[0] > max(size, 4) * 1.6 and run:
                run.text = run.text.rstrip() + "\t"                 # a wide gap: table columns, or a tab
            last_r[0] = rgt
            cur.l, cur.r = min(cur.l, lft), max(cur.r, rgt)
            cur.top, cur.bottom = max(cur.top, top), min(cur.bottom, btm)
        key = (size, bold, italic, color, font)
        if run and (run.size, run.bold, run.italic, run.color, run.font) == key or (run and ch.isspace()):
            run.text += ch
        else:
            run = Run(ch, size, bold, italic, color, font)
            cur.runs.append(run)
    end_line()
    return lines


def _mark_bullets(lines, shapes):
    """A small dot or square just before a line, drawn as a shape (not a letter): that line is a list item."""
    for ln in lines:
        h = ln.top - ln.bottom
        for l, b, r, t in shapes:
            w, hh = r - l, t - b
            if 1.5 <= w <= 9 and 1.5 <= hh <= 9 and abs(w - hh) < 2.5 and 0 <= ln.l - r <= 24 \
                    and ln.bottom - h * 0.3 <= (b + t) / 2 <= ln.top + h * 0.3:
                ln.bullet = True
                break


def _merge(vals, tol=2.5):
    out = []
    for v in sorted(vals):
        if not out or v - out[-1] > tol:
            out.append(v)
    return out


def _tables(shapes, textpage):
    """Tables drawn with borders: their rows and columns, and the text of every cell."""
    rules = []                                                     # thin lines: (kind, l, b, r, t)
    for l, b, r, t in shapes:
        if t - b <= 2.5 and r - l >= 6:
            rules.append(("h", l, b, r, t))
        elif r - l <= 2.5 and t - b >= 5:
            rules.append(("v", l, b, r, t))
        elif r - l >= 10 and t - b >= 8 and r - l < 2000:      # a cell drawn as an outlined box: its four sides
            rules += [("h", l, b, r, b), ("h", l, t, r, t), ("v", l, b, l, t), ("v", r, b, r, t)]
    if len(rules) < 4:
        return []
    parent = list(range(len(rules)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, (_, l1, b1, r1, t1) in enumerate(rules):               # rules that touch belong to the same table
        for j in range(i + 1, len(rules)):
            _, l2, b2, r2, t2 = rules[j]
            if l1 <= r2 + 3 and l2 <= r1 + 3 and b1 <= t2 + 3 and b2 <= t1 + 3:
                parent[find(i)] = find(j)
    groups = {}
    for i, rule in enumerate(rules):
        groups.setdefault(find(i), []).append(rule)
    out = []
    for g in groups.values():
        cols = _merge([(l + r) / 2 for k, l, b, r, t in g if k == "v"])
        rows = _merge([(b + t) / 2 for k, l, b, r, t in g if k == "h"])
        if len(cols) < 2 or len(rows) < 2 or len(cols) > 40 or len(rows) > 400:
            continue
        rows = rows[::-1]                                          # top to bottom
        cells = []
        for ri in range(len(rows) - 1):
            row = []
            for ci in range(len(cols) - 1):
                txt = textpage.get_text_bounded(left=cols[ci] + 0.5, bottom=rows[ri + 1] + 0.5,
                                                right=cols[ci + 1] - 0.5, top=rows[ri] - 0.5)
                row.append(" ".join(txt.split()))
            cells.append(row)
        if sum(1 for r in cells for c in r if c) >= 2:            # a real table, not a box around one paragraph
            out.append({"top": rows[0], "bottom": rows[-1], "l": cols[0], "r": cols[-1], "cells": cells,
                        "widths": [cols[i + 1] - cols[i] for i in range(len(cols) - 1)]})
    return out


def _inside(ln, tb):
    cy = (ln.top + ln.bottom) / 2
    return tb["bottom"] - 1 <= cy <= tb["top"] + 1 and ln.l >= tb["l"] - 2 and ln.r <= tb["r"] + 2


def _add_table(d, tb, body):
    from docx.shared import Pt
    rows, cols = len(tb["cells"]), len(tb["widths"])
    table = d.add_table(rows=rows, cols=cols)
    table.style = "Table Grid"
    for ri, row in enumerate(tb["cells"]):
        for ci, text in enumerate(row):
            cell = table.cell(ri, ci)
            cell.width = Pt(tb["widths"][ci])
            cell.text = text
            for par in cell.paragraphs:
                for run in par.runs:
                    run.font.size = Pt(body)
                    if ri == 0:
                        run.bold = True
    d.add_paragraph()


def _paragraphs(lines, body, width, left_margin, right_edge):
    paras, cur = [], []

    def flush():
        if cur:
            paras.append(list(cur))
            cur.clear()
    prev = None
    for ln in lines:
        t = ln.text.strip()
        if prev is not None:
            gap = prev.bottom - ln.top
            lh = max(prev.size, ln.size, 1)
            new = (gap > lh * 0.75                                     # a blank line between them
                   or abs(ln.size - prev.size) > max(1.0, body * 0.12)  # a heading starts or ends
                   or t[:1] in BULLETS and t[1:2] == " " or _NUM.match(t) and prev.r < right_edge - width * 0.08
                   or prev.r < right_edge - width * 0.18 and prev.text.rstrip()[-1:] in ".:!?\"”)"   # short last line
                   or prev.r < right_edge - width * 0.3                       # a short line: list items, addresses, poems
                   or "\t" in prev.text or "\t" in ln.text                    # table rows
                   or ln.l > prev.l + width * 0.06 and prev.r < right_edge - width * 0.05)            # indented first line
            if new or ln.top > prev.top + lh:                         # back up the page: a new column
                flush()
        cur.append(ln)
        prev = ln
    flush()
    return paras


PDFIUM_LOCK = threading.RLock()        # the PDF engine (pdfium) must not be used by two jobs at once


def convert(src, dest, progress=None):
    with PDFIUM_LOCK:
        return _convert(src, dest, progress)


def _convert(src, dest, progress=None):
    import pypdfium2 as pdfium
    import pypdfium2.raw as R
    import docx
    from docx.enum.section import WD_SECTION
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, RGBColor

    pdf = pdfium.PdfDocument(src)
    d = docx.Document()
    st = d.styles["Normal"]
    st.paragraph_format.space_after = Pt(4)
    n = len(pdf)
    pages = []
    sizes = Counter()
    fonts = Counter()
    for i in range(n):
        page = pdf[i]
        tp = page.get_textpage()
        lines = _page_lines(page, tp)
        for ln in lines:
            for r in ln.runs:
                sizes[r.size] += len(r.text.strip())
                fonts[r.font] += len(r.text.strip())
        pics, shapes = [], []
        for obj in page.get_objects(max_depth=3):
            try:
                if obj.type == R.FPDF_PAGEOBJ_IMAGE:
                    l, b, r, t = obj.get_bounds()
                    if (r - l) >= 12 and (t - b) >= 12:
                        pics.append((t, b, l, r, obj))
                elif obj.type == R.FPDF_PAGEOBJ_PATH:
                    shapes.append(obj.get_bounds())
            except Exception:
                continue
        _mark_bullets(lines, shapes)
        tables = _tables(shapes, tp)
        if tables:
            lines = [ln for ln in lines if not any(_inside(ln, tb) for tb in tables)]
        pages.append((page, tp, lines, pics, tables))
        if progress:
            progress((i + 1) / n * 40)
    body = sizes.most_common(1)[0][0] if sizes else 11
    if fonts:
        st.font.name = fonts.most_common(1)[0][0]
    st.font.size = Pt(body)

    for pi, (page, tp, lines, pics, tables) in enumerate(pages):
        w, h = page.get_size()
        sec = d.sections[0] if pi == 0 else d.add_section(WD_SECTION.NEW_PAGE)
        sec.page_width, sec.page_height = Pt(w), Pt(h)
        xs = [ln.l for ln in lines] or [72]
        xr = [ln.r for ln in lines] or [w - 72]
        left = max(18, min(min(xs), w * 0.3))
        right_edge = max(xr)
        sec.left_margin = Pt(min(left, 108))
        sec.right_margin = Pt(max(18, min(w - right_edge, 108)))
        top_text = max([ln.top for ln in lines] + [t for t, *_ in pics] or [h - 72])
        sec.top_margin = Pt(max(18, min(h - top_text - 2, 108)))
        sec.bottom_margin = Pt(36)
        width = max(1, right_edge - left)
        paras = _paragraphs(lines, body, width, left, right_edge)
        pics.sort(key=lambda p: -p[0])
        # text in reading order; each picture and table goes before the first paragraph that starts below it
        ordered = []
        queue = sorted([("i", p[0], p) for p in pics] + [("t", tb["top"], tb) for tb in tables], key=lambda x: -x[1])
        for p in paras:
            while queue and queue[0][1] >= p[0].top - 2:
                k, _, item = queue.pop(0)
                ordered.append((k, item))
            ordered.append(("p", p))
        ordered += [(k, item) for k, _, item in queue]
        for kind, p in ordered:
            if kind == "t":
                _add_table(d, p, body)
                continue
            if kind == "i":
                t, b, l, r, obj = p
                try:
                    img = obj.get_bitmap(render=True).to_pil()
                    buf = io.BytesIO()
                    filters = obj.get_filters()
                    if "DCTDecode" in filters and img.mode in ("RGB", "L"):
                        img.save(buf, "JPEG", quality=95)
                    else:
                        img.save(buf, "PNG")
                    buf.seek(0)
                    par = d.add_paragraph()
                    if abs((l + r) / 2 - w / 2) < w * 0.08 and l > left + 20:
                        par.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    par.add_run().add_picture(buf, width=Pt(min(r - l, w - 36)))
                except Exception:
                    continue
                continue
            text = " ".join(ln.text.strip() for ln in p)
            if not text.strip():
                continue
            size = Counter()
            for ln in p:
                for r in ln.runs:
                    size[r.size] += len(r.text.strip())
            psize = size.most_common(1)[0][0] if size else body
            first = p[0].text.strip()
            all_bold = all(r.bold or not r.text.strip() for ln in p for r in ln.runs)
            style = None
            if psize >= body * 1.8:
                style = "Heading 1"
            elif psize >= body * 1.4:
                style = "Heading 2"
            elif psize >= body * 1.15 and len(text) < 160 and "\t" not in text:
                style = "Heading 3"
            elif all_bold and len(text) < 90 and len(p) == 1 and not text.endswith((".", ",")) and "\t" not in text:
                style = "Heading 4"
            marker = ""
            if not style and getattr(p[0], "bullet", False):
                style = "List Bullet"
            elif not style and first[:1] in BULLETS and first[1:2] == " ":
                style, marker = "List Bullet", first[:2]
            elif not style and _NUM.match(first):
                style, marker = "List Number", _NUM.match(first).group(0)
            par = d.add_paragraph(style=style) if style else d.add_paragraph()
            centred = all(abs((ln.l + ln.r) / 2 - (left + right_edge) / 2) < width * 0.06 and ln.l > left + width * 0.08 for ln in p)
            if centred:
                par.alignment = WD_ALIGN_PARAGRAPH.CENTER
            elif not style and p[0].l > left + width * 0.03:
                par.paragraph_format.first_line_indent = Pt(min(p[0].l - left, 72))
            skip = len(marker)
            for li, ln in enumerate(p):
                for ri, r in enumerate(ln.runs):
                    t = r.text
                    if skip:
                        cut = min(skip, len(t))
                        t, skip = t[cut:], skip - cut
                        if not t:
                            continue
                    if li and ri == 0:                                # joining two lines of one paragraph
                        prev_text = par.runs[-1].text if par.runs else ""
                        if prev_text.endswith("-") and t[:1].islower():
                            par.runs[-1].text = prev_text[:-1]
                        elif not prev_text.endswith(" "):
                            t = " " + t.lstrip()
                    run = par.add_run(t)
                    if style and style.startswith("Heading"):
                        run.font.size = Pt(r.size)
                        run.bold = r.bold
                        run.italic = r.italic or None
                        run.font.color.rgb = RGBColor(*(r.color or (0, 0, 0)))
                        if r.font:
                            run.font.name = r.font
                        continue
                    run.bold = r.bold or None
                    run.italic = r.italic or None
                    if abs(r.size - body) >= 0.5 and r.size > 3:
                        run.font.size = Pt(r.size)
                    if r.color:
                        run.font.color.rgb = RGBColor(*r.color)
                    if r.font and r.font != st.font.name:
                        run.font.name = r.font
        if not lines and not pics and not tables:           # a scanned page: keep it as a picture
            img = page.render(scale=150 / 72).to_pil()
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=90)
            buf.seek(0)
            d.add_paragraph().add_run().add_picture(buf, width=Pt(w - 72))
        if progress:
            progress(40 + (pi + 1) / n * 60)
    d.core_properties.title = os.path.splitext(os.path.basename(src))[0]
    d.save(dest)
    pdf.close()
    scanned = sum(1 for _, _, lines, pics, tables in pages if not lines and not tables)
    return n, scanned
