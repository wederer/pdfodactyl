"""The documents being worked on, shared by the review page and batch mode."""

from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path

import pymupdf

from . import config, detect, learn, redact
from .detect import CATEGORIES, Analysis, Candidate

RENDER_ZOOM = 2.0


@dataclass
class DocState:
    id: int
    path: Path
    out: Path
    analysis: Analysis | None = None
    error: str | None = None
    report: redact.Report | None = None
    supplier_file: Path | None = None
    images: dict[int, bytes] = field(default_factory=dict)

    @property
    def done(self) -> bool:
        return self.report is not None


def _words_in(page: pymupdf.Page, rect: tuple[float, float, float, float]) -> str:
    """Whole words whose centre lies in the box, one line per text line."""
    r = pymupdf.Rect(rect)
    lines: dict[tuple[int, int], list[str]] = {}
    for x0, y0, x1, y1, text, block, line, _ in page.get_text("words"):
        if r.contains(pymupdf.Point((x0 + x1) / 2, (y0 + y1) / 2)):
            lines.setdefault((block, line), []).append(text)
    return "\n".join(" ".join(ws) for ws in lines.values())


class Session:
    def __init__(self, paths: list[Path], out_dir: Path | None = None):
        self.lock = threading.RLock()
        self.token = secrets.token_urlsafe(16)
        self.profile = config.load_profile()
        self.suppliers = config.load_suppliers()
        self.docs = [DocState(i, p, redact.output_path(p, out_dir)) for i, p in enumerate(paths)]
        for d in self.docs:
            self._analyse(d)

    def _analyse(self, d: DocState) -> None:
        try:
            d.analysis = detect.analyse(d.path, self.profile, self.suppliers)
            d.error = None
        except Exception as exc:  # a broken or protected file should not stop the others
            d.analysis = None
            d.error = f"{type(exc).__name__}: {exc}"

    # -- JSON for the review page ------------------------------------------------

    def state(self) -> dict:
        with self.lock:
            return {
                "token": self.token,
                "categories": CATEGORIES,
                "profile": {
                    "path": str(self.profile.path),
                    "empty": self.profile.empty,
                },
                "docs": [self._doc_json(d) for d in self.docs],
            }

    def _doc_json(self, d: DocState) -> dict:
        a = d.analysis
        out = {
            "id": d.id,
            "name": d.path.name,
            "path": str(d.path),
            "out": str(d.out),
            "outName": d.out.name,
            "error": d.error,
            "done": d.done,
            "report": d.report.to_json() if d.report else None,
            "supplierFile": str(d.supplier_file) if d.supplier_file else None,
        }
        if a:
            out.update(
                {
                    "pages": [{"w": w, "h": h} for w, h in a.page_sizes],
                    "candidates": [c.to_json() for c in a.candidates],
                    "supplier": {
                        "known": a.supplier is not None,
                        "name": a.supplier.name if a.supplier else a.supplier_guess,
                        "file": str(a.supplier.path) if a.supplier and a.supplier.path else None,
                    },
                    "warnings": a.warnings,
                }
            )
        return out

    def page_png(self, doc_id: int, page: int) -> bytes:
        with self.lock:
            d = self.docs[doc_id]
            if page not in d.images:
                with pymupdf.open(d.path) as doc:
                    pix = doc[page].get_pixmap(matrix=pymupdf.Matrix(RENDER_ZOOM, RENDER_ZOOM))
                    d.images[page] = pix.tobytes("png")
            return d.images[page]

    # -- applying ------------------------------------------------------------------

    def apply(self, doc_id: int, enabled: dict[str, bool], manual: list[dict], remember: dict | None) -> dict:
        with self.lock:
            d = self.docs[doc_id]
            a = d.analysis
            if a is None:
                raise ValueError(d.error or "document could not be read")
            cands = [replace(c, enabled=enabled.get(c.id, c.enabled)) for c in a.candidates]
            boxes_manual = self._manual_boxes(d, manual)
            d.report = self._redact(d, cands, boxes_manual)
            if remember and remember.get("enabled"):
                supplier = learn.learn(a.supplier, (remember.get("name") or "").strip(), a, cands, boxes_manual, self.profile)
                d.supplier_file = config.save_supplier(supplier)
                self.suppliers = config.load_suppliers()
                for other in self.docs:  # documents still waiting may now match this supplier
                    if not other.done and other is not d:
                        self._analyse(other)
            return self._doc_json(d)

    def apply_all_enabled(self, d: DocState) -> redact.Report:
        with self.lock:
            assert d.analysis is not None
            d.report = self._redact(d, d.analysis.candidates, [])
            return d.report

    def _manual_boxes(self, d: DocState, manual: list[dict]) -> list[learn.ManualBox]:
        out = []
        with pymupdf.open(d.path) as doc:
            for m in manual:
                page = int(m["page"])
                rect = tuple(float(v) for v in m["rect"])
                if not 0 <= page < len(doc) or len(rect) != 4:
                    continue
                out.append(learn.ManualBox(page, rect, bool(m.get("allPages")), _words_in(doc[page], rect)))  # type: ignore[arg-type]
        return out

    def _redact(self, d: DocState, cands: list[Candidate], manual: list[learn.ManualBox]) -> redact.Report:
        assert d.analysis is not None
        boxes = [redact.Box(c.page, r, c.text) for c in cands if c.enabled for r in c.rects]
        for m in manual:
            pages = range(len(d.analysis.page_sizes)) if m.all_pages else [m.page]
            for p in pages:
                boxes.append(redact.Box(p, m.rect, m.text if p == m.page else ""))
        return redact.redact(d.path, boxes, d.out, self.profile)
