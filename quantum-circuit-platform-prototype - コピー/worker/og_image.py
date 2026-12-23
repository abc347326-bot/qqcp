"""OGP card generation: sanitized circuit SVG -> 1200x630 PNG.

X and Slack do not reliably preview SVG og:images, so the share image is
a PNG.  It is rasterised from the *sanitized* SVG (the same allowlisted
subset the ingest API stores), never from the original repo file, by
drawing the small element set our renderer emits (rect/line/circle/path/
text) with Pillow.  Generation happens in the worker (GitHub Actions),
because the edge function cannot rasterise; the PNG is uploaded with the
record and stored content-addressed in R2.

If Pillow is unavailable this returns None and ingest proceeds without an
OGP image -- the detail page then has no preview image rather than a
broken one.
"""
from __future__ import annotations

import io
import re
import textwrap
import xml.etree.ElementTree as ET

WIDTH, HEIGHT = 1200, 630
_FONT_CANDIDATES = [
    # CJK first: paper titles may be Japanese; DejaVu alone renders tofu.
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
]
_FONT_MONO = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansMono-Regular.ttf",
]


def _font(ImageFont, size: int, mono: bool = False):
    for path in (_FONT_MONO if mono else _FONT_CANDIDATES):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _num(value, default=0.0) -> float:
    try:
        return float(re.sub(r"[^0-9.\-]", "", str(value)))
    except ValueError:
        return default


def _draw_svg(draw, svg_text: str, box, ImageFont) -> None:
    """Draw the sanitized-SVG subset scaled into box=(x, y, w, h)."""
    root = ET.fromstring(svg_text)
    vb = root.get("viewBox", "").split()
    src_w = _num(vb[2]) if len(vb) == 4 else _num(root.get("width"), 600)
    src_h = _num(vb[3]) if len(vb) == 4 else _num(root.get("height"), 200)
    if src_w <= 0 or src_h <= 0:
        return
    bx, by, bw, bh = box
    scale = min(bw / src_w, bh / src_h)
    ox = bx + (bw - src_w * scale) / 2
    oy = by + (bh - src_h * scale) / 2

    def X(v): return ox + _num(v) * scale
    def Y(v): return oy + _num(v) * scale
    def S(v): return _num(v) * scale

    for elem in root.iter():
        name, a = _local(elem.tag), elem.attrib
        fill = a.get("fill", "#111111")
        stroke = a.get("stroke", fill)
        if name == "rect":
            x, y, w, h = X(a.get("x", 0)), Y(a.get("y", 0)), S(a.get("width", 0)), S(a.get("height", 0))
            if w >= WIDTH * 0.9 and h >= HEIGHT * 0.5:
                continue  # full-canvas background; card already has one
            draw.rounded_rectangle([x, y, x + w, y + h], radius=max(2, S(4)),
                                   fill=fill if fill != "none" else None,
                                   outline=stroke, width=max(1, int(scale)))
        elif name == "line":
            draw.line([X(a.get("x1", 0)), Y(a.get("y1", 0)),
                       X(a.get("x2", 0)), Y(a.get("y2", 0))],
                      fill=stroke, width=max(1, int(scale)))
        elif name == "circle":
            cx, cy, r = X(a.get("cx", 0)), Y(a.get("cy", 0)), max(2.0, S(a.get("r", 0)))
            draw.ellipse([cx - r, cy - r, cx + r, cy + r],
                         fill=fill if fill != "none" else None,
                         outline=stroke, width=max(1, int(scale)))
        elif name == "path":
            pts = re.findall(r"([ML])\s*([0-9.\-]+)[,\s]+([0-9.\-]+)", a.get("d", ""))
            current = None
            for cmd, px, py in pts:
                point = (X(px), Y(py))
                if cmd == "L" and current:
                    draw.line([current, point], fill=stroke, width=max(1, int(scale)))
                current = point
        elif name == "text" and elem.text:
            size = max(10, int(_num(a.get("font-size"), 12) * scale))
            font = _font(ImageFont, size, mono=True)
            x, y = X(a.get("x", 0)), Y(a.get("y", 0))
            anchor = a.get("text-anchor", "start")
            text = elem.text
            tw = draw.textlength(text, font=font)
            if anchor == "middle":
                x -= tw / 2
            draw.text((x, y - size / 2), text, font=font, fill=fill)


def make_og_png(svg_text: str, title: str, subtitle: str,
                footer: str) -> bytes | None:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    img = Image.new("RGB", (WIDTH, HEIGHT), "#0f172a")
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, WIDTH, 10], fill="#4c6ef5")
    # Title (wrapped, truncated), subtitle, circuit panel, footer.
    title_font = _font(ImageFont, 44)
    # Wrap by measured pixel width, not character count (CJK titles too).
    lines, current = [], ""
    # Split long unspaced runs (CJK titles) into per-character tokens.
    tokens = []
    for word in title.split():
        if draw.textlength(word, font=title_font) > WIDTH - 128:
            tokens.extend(list(word))
        else:
            tokens.append(word)
    for word in tokens:
        sep = "" if (current and ord(current[-1]) > 0x2E7F and len(word) == 1) \
            else (" " if current else "")
        trial = current + sep + word
        if draw.textlength(trial, font=title_font) <= WIDTH - 128 or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    lines = lines[:2]
    if lines and draw.textlength(lines[-1], font=title_font) > WIDTH - 128:
        while lines[-1] and draw.textlength(lines[-1] + "…", font=title_font) > WIDTH - 128:
            lines[-1] = lines[-1][:-1]
        lines[-1] += "…"
    y = 44
    for line in lines:
        draw.text((64, y), line, font=title_font, fill="#f8fafc")
        y += 56
    draw.text((64, y + 6), subtitle, font=_font(ImageFont, 30), fill="#93c5fd")
    panel_y = y + 64
    draw.rounded_rectangle([56, panel_y, WIDTH - 56, HEIGHT - 84],
                           radius=18, fill="#ffffff")
    _draw_svg(draw, svg_text, (80, panel_y + 18, WIDTH - 160,
                               HEIGHT - 84 - panel_y - 36), ImageFont)
    draw.text((64, HEIGHT - 58), footer, font=_font(ImageFont, 26, mono=True),
              fill="#cbd5e1")
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
