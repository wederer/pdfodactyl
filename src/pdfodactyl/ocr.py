"""Read text that the PDF cannot give back: scanned pages and fonts without a text mapping.

Some programs embed text in fonts that have no Unicode table. The words look
normal on screen but extract as garbage, so plain text search cannot find a
name printed that way. Those areas (and pages that are only a scanned image)
are rendered and read with tesseract instead.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

import pymupdf

_CACHE: dict[str, list[tuple[pymupdf.Rect, str]]] = {}


@lru_cache(maxsize=1)
def tesseract() -> str | None:
    found = shutil.which("tesseract")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract", "/usr/bin/tesseract"):
        if Path(candidate).exists():
            return candidate
    return None


@lru_cache(maxsize=1)
def languages() -> str:
    cmd = tesseract()
    if not cmd:
        return "eng"
    try:
        out = subprocess.run([cmd, "--list-langs"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return "eng"
    have = set(out.split())
    return "deu+eng" if "deu" in have else "eng"


def has_german() -> bool:
    return languages().startswith("deu")


def read_region(page: pymupdf.Page, rect: pymupdf.Rect, dpi: int = 300) -> list[tuple[pymupdf.Rect, str]]:
    """Words in an area of the page, in page coordinates. Empty if tesseract is missing."""
    cmd = tesseract()
    rect = pymupdf.Rect(rect) & page.rect
    if not cmd or rect.is_empty:
        return []
    pix = page.get_pixmap(clip=rect, dpi=dpi, colorspace=pymupdf.csGRAY)
    png = pix.tobytes("png")
    key = hashlib.sha1(png).hexdigest() + languages()
    if key in _CACHE:
        cached = _CACHE[key]
        return [(pymupdf.Rect(r) + (rect.x0, rect.y0, rect.x0, rect.y0), t) for r, t in cached]
    psm = "6" if rect.height < 0.5 * page.rect.height else "3"
    try:
        proc = subprocess.run(
            [cmd, "stdin", "stdout", "-l", languages(), "--psm", psm, "tsv"],
            input=png,
            capture_output=True,
            timeout=180,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    scale = 72.0 / dpi
    local: list[tuple[pymupdf.Rect, str]] = []
    for row in proc.stdout.decode("utf-8", "replace").splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12 or cols[0] != "5":
            continue
        text = cols[11].strip()
        try:
            conf = float(cols[10])
            left, top, width, height = (int(v) for v in cols[6:10])
        except ValueError:
            continue
        if not text or conf < 30:
            continue
        local.append(
            (pymupdf.Rect(left * scale, top * scale, (left + width) * scale, (top + height) * scale), text)
        )
    _CACHE[key] = local
    return [(pymupdf.Rect(r) + (rect.x0, rect.y0, rect.x0, rect.y0), t) for r, t in local]


def _garbage_ratio(text: str) -> float:
    if not text:
        return 0.0
    bad = sum(1 for ch in text if (ord(ch) < 32 and ch not in "\t\n\r") or ch == "�" or 0xE000 <= ord(ch) <= 0xF8FF)
    return bad / len(text)


def unreadable_regions(page: pymupdf.Page) -> list[pymupdf.Rect]:
    """Areas printed in a font whose characters cannot be extracted as real text."""
    spans = [
        s
        for block in page.get_text("dict").get("blocks", [])
        for line in block.get("lines", [])
        for s in line.get("spans", [])
    ]
    by_font: dict[str, str] = {}
    for s in spans:
        by_font[s["font"]] = by_font.get(s["font"], "") + s["text"]
    bad_fonts = {f for f, text in by_font.items() if len(text) >= 5 and _garbage_ratio(text) >= 0.3}
    rects = [pymupdf.Rect(s["bbox"]) & page.rect for s in spans if s["font"] in bad_fonts]
    rects = [r for r in rects if not r.is_empty]
    # merge neighbouring glyph boxes into areas
    merged = True
    while merged:
        merged = False
        out: list[pymupdf.Rect] = []
        for r in rects:
            for i, o in enumerate(out):
                if (o + (-24, -6, 24, 6)).intersects(r):
                    out[i] = pymupdf.Rect(o) | r
                    merged = True
                    break
            else:
                out.append(pymupdf.Rect(r))
        rects = out
    return [r + (-1, -1, 1, 1) for r in rects]


def is_scanned(page: pymupdf.Page) -> bool:
    if page.get_text("text").strip():
        return False
    area = page.rect.width * page.rect.height
    covered = sum(
        (pymupdf.Rect(i["bbox"]) & page.rect).width * (pymupdf.Rect(i["bbox"]) & page.rect).height
        for i in page.get_image_info()
    )
    return covered >= 0.3 * area
