"""The words on a page, grouped into visual lines, with forgiving text search.

PDF text comes in whatever order the producing program wrote it. A label such
as "Telefon:" and its value are often separate blocks, and the same address
can be printed as "Mühlweg 2" or "Muehlweg 2". Everything here works on
visual lines (words that sit on the same baseline next to each other) and on
folded tokens (lower case, umlauts spelled out, punctuation dropped).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Iterator

import pymupdf

Rect = tuple[float, float, float, float]

_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "é": "e", "è": "e", "á": "a", "à": "a"})
_TOKEN_RE = re.compile(r"[^\W_]+")

ROW_TOLERANCE = 3.0  # points: words whose vertical centres differ less share a row
SEGMENT_GAP = 20.0  # points: a wider horizontal gap starts a new line segment


def fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().translate(_FOLD)


def tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(fold(text))


def phone_digits(text: str) -> str:
    """Digits of a phone number in national form: +49 171 2345 and 0171-2345 agree."""
    t = re.sub(r"\(0\)", "", text)
    t = re.sub(r"[^\d+]", "", t)
    if t.startswith("+49"):
        t = "0" + t[3:]
    elif t.startswith("0049"):
        t = "0" + t[4:]
    elif t.startswith("+"):
        t = "00" + t[1:]
    return re.sub(r"\D", "", t)


def compact(text: str) -> str:
    """Letters and digits only, upper case: for IBANs and VAT IDs."""
    return re.sub(r"[^A-Za-z0-9]", "", text).upper()


@dataclass
class Word:
    rect: pymupdf.Rect
    text: str
    visible: bool = True


@dataclass
class Line:
    """Words on one baseline without a large gap between them."""

    words: list[Word]
    row: int = 0
    _text: str | None = field(default=None, repr=False)
    _offsets: list[tuple[int, int]] | None = field(default=None, repr=False)

    @property
    def rect(self) -> pymupdf.Rect:
        r = pymupdf.Rect(self.words[0].rect)
        for w in self.words[1:]:
            r |= w.rect
        return r

    @property
    def visible(self) -> bool:
        return any(w.visible for w in self.words)

    @property
    def text(self) -> str:
        self._build()
        return self._text  # type: ignore[return-value]

    def _build(self) -> None:
        if self._text is not None:
            return
        parts, offsets, pos = [], [], 0
        for w in self.words:
            offsets.append((pos, pos + len(w.text)))
            parts.append(w.text)
            pos += len(w.text) + 1
        self._text = " ".join(parts)
        self._offsets = offsets

    def words_in_span(self, start: int, end: int) -> list[int]:
        """Indexes of the words that overlap the character span [start, end)."""
        self._build()
        return [i for i, (a, b) in enumerate(self._offsets) if a < end and b > start]  # type: ignore[union-attr]

    def rect_of(self, indexes: list[int]) -> pymupdf.Rect:
        r = pymupdf.Rect(self.words[indexes[0]].rect)
        for i in indexes[1:]:
            r |= self.words[i].rect
        return r


@dataclass
class Hit:
    """A match on one page: one rectangle per visual line it touches."""

    rects: list[pymupdf.Rect]
    text: str


def _invisible_rects(page: pymupdf.Page) -> list[pymupdf.Rect]:
    """Text a reader cannot see: render mode 'invisible', fully transparent, or white."""
    out = []
    try:
        for span in page.get_texttrace():
            white = all(c > 0.97 for c in (span.get("color") or (0, 0, 0))[:3])
            if span.get("type") == 3 or span.get("opacity", 1) == 0 or white:
                out.append(pymupdf.Rect(span["bbox"]))
    except Exception:  # very old or odd files: treat everything as visible
        pass
    return out


class PageText:
    def __init__(self, page: pymupdf.Page, use_ocr: bool = True):
        from . import ocr

        self.page = page
        self.number = page.number
        self.width = page.rect.width
        self.height = page.rect.height
        hidden = _invisible_rects(page)
        self.ocr_regions: list[pymupdf.Rect] = []
        self.ocr_missing = False  # unreadable text found, but tesseract is not installed
        if use_ocr:
            self.ocr_regions = [page.rect] if ocr.is_scanned(page) else ocr.unreadable_regions(page)
        words = []
        for x0, y0, x1, y1, text, *_ in page.get_text("words"):
            if not text.strip():
                continue
            r = pymupdf.Rect(x0, y0, x1, y1)
            centre = pymupdf.Point((x0 + x1) / 2, (y0 + y1) / 2)
            if any(reg.contains(centre) for reg in self.ocr_regions):
                continue  # garbage characters; replaced by what OCR reads below
            words.append(Word(r, text, not any(h.contains(centre) for h in hidden)))
        for region in self.ocr_regions:
            read = ocr.read_region(page, region)
            if not read and ocr.tesseract() is None:
                self.ocr_missing = True
            words += [Word(r, t) for r, t in read]
        self.lines = _group_lines(words)
        self.rows: list[list[Line]] = []
        for line in self.lines:
            if line.row == len(self.rows):
                self.rows.append([])
            self.rows[line.row].append(line)
        self._stream: list[tuple[str, int, int]] | None = None

    @property
    def has_text(self) -> bool:
        return bool(self.lines)

    # -- searching ---------------------------------------------------------

    def _token_stream(self) -> list[tuple[str, int, int]]:
        if self._stream is None:
            stream = []
            for li, line in enumerate(self.lines):
                for wi, w in enumerate(line.words):
                    for t in tokens(w.text):
                        stream.append((t, li, wi))
            self._stream = stream
        return self._stream

    def find_phrase(self, phrase: str) -> list[Hit]:
        """Every place where the phrase's tokens appear in a row, in reading order."""
        want = tokens(phrase)
        if not want:
            return []
        stream = self._token_stream()
        hits = []
        n = len(want)
        for i in range(len(stream) - n + 1):
            if stream[i][0] != want[0]:
                continue
            if all(stream[i + k][0] == want[k] for k in range(1, n)):
                hits.append(self._hit_from([(li, wi) for _, li, wi in stream[i : i + n]]))
        return hits

    def find_sequence(self, target: str, key: Callable[[str], str], max_words: int = 8) -> list[Hit]:
        """Runs of neighbouring words on one line whose combined key equals target.

        Used for phone numbers and IBANs, which are split into words differently
        in every document.
        """
        if not target:
            return []
        hits = []
        for li, line in enumerate(self.lines):
            n = len(line.words)
            for i in range(n):
                if not re.search(r"[\d+]", line.words[i].text):
                    continue
                acc = ""
                for j in range(i, min(n, i + max_words)):
                    acc += line.words[j].text + " "
                    value = key(acc)
                    if value == target:
                        hits.append(self._hit_from([(li, k) for k in range(i, j + 1)]))
                        break
                    if len(value) > len(target) + 4:
                        break
        return hits

    def regex(self, pattern: re.Pattern[str], group: int | str = 0) -> Iterator[tuple[Hit, re.Match[str], Line]]:
        for li, line in enumerate(self.lines):
            for m in pattern.finditer(line.text):
                start, end = m.span(group)
                if start < 0 or start == end:
                    continue
                idx = line.words_in_span(start, end)
                if idx:
                    yield self._hit_from([(li, i) for i in idx]), m, line

    def _hit_from(self, refs: list[tuple[int, int]]) -> Hit:
        by_line: dict[int, list[int]] = {}
        for li, wi in refs:
            by_line.setdefault(li, [])
            if wi not in by_line[li]:
                by_line[li].append(wi)
        rects, texts = [], []
        for li, idx in by_line.items():
            line = self.lines[li]
            idx.sort()
            rects.append(line.rect_of(idx))
            texts.append(" ".join(line.words[i].text for i in idx))
        return Hit(rects, " ".join(texts))

    # -- geometry helpers --------------------------------------------------

    def line_index(self, line: Line) -> int:
        return self.lines.index(line)

    def right_of(self, line: Line, max_gap: float = 40.0) -> Line | None:
        """The next segment on the same row, if it starts close enough."""
        row = self.rows[line.row]
        i = row.index(line)
        if i + 1 < len(row) and row[i + 1].rect.x0 - line.rect.x1 <= max_gap:
            return row[i + 1]
        return None

    def below(self, line: Line, x_tolerance: float = 20.0) -> Line | None:
        """The segment directly under this one, starting at about the same x."""
        r = line.rect
        limit = r.y1 + 1.8 * max(r.height, 8)
        for row in self.rows[line.row + 1 :]:
            for seg in row:
                sr = seg.rect
                if sr.y0 > limit:
                    return None
                if abs(sr.x0 - r.x0) <= x_tolerance:
                    return seg
        return None


def _group_lines(words: list[Word]) -> list[Line]:
    if not words:
        return []
    words = sorted(words, key=lambda w: ((w.rect.y0 + w.rect.y1) / 2, w.rect.x0))
    rows: list[list[Word]] = []
    centre = None
    for w in words:
        c = (w.rect.y0 + w.rect.y1) / 2
        if rows and centre is not None and abs(c - centre) <= ROW_TOLERANCE:
            rows[-1].append(w)
        else:
            rows.append([w])
            centre = c
    lines: list[Line] = []
    for ri, row in enumerate(rows):
        row.sort(key=lambda w: w.rect.x0)
        seg = [row[0]]
        for w in row[1:]:
            if w.rect.x0 - seg[-1].rect.x1 > SEGMENT_GAP:
                lines.append(Line(seg, ri))
                seg = [w]
            else:
                seg.append(w)
        lines.append(Line(seg, ri))
    return lines


def rect_tuple(r: pymupdf.Rect) -> Rect:
    return (round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2))
