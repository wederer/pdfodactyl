"""The documents being worked on, shared by the review page and batch mode."""

from __future__ import annotations

import secrets
import threading
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path

import pymupdf

from . import config, detect, filename, learn, redact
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
    name_removed: list[str] = field(default_factory=list)  # taken out of the output file name
    custom_name: str | None = None  # typed on the review page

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
        self.out_dir = out_dir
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
        self._name_output(d)

    # -- the output file name ------------------------------------------------------

    def _name_terms(self, d: DocState, cands: list[Candidate] | None = None) -> list[str]:
        a = d.analysis
        if a is None:
            return filename.terms(self.profile)
        extra = []
        for name in [a.supplier.name if a.supplier else a.supplier_guess] + (a.supplier.always if a.supplier else []):
            if name:
                extra += [name, *name.split()]
        return filename.terms(self.profile, a.candidates if cands is None else cands, extra)

    def _name_output(self, d: DocState) -> None:
        """Name the copy after the original, minus any names or addresses in it."""
        folder = self.out_dir or d.path.parent
        if d.custom_name:
            d.out = folder / d.custom_name
            return
        stem, d.name_removed = filename.clean(unicodedata.normalize("NFC", d.path.stem), self._name_terms(d))
        out = folder / f"{stem}{redact.SUFFIX}.pdf"
        taken = {o.out for o in self.docs if o is not d}
        n = 2
        while out in taken:  # two originals may clean up to the same name
            out = folder / f"{stem} {n}{redact.SUFFIX}.pdf"
            n += 1
        d.out = out

    def _check_name(self, d: DocState, cands: list[Candidate], report: redact.Report) -> None:
        found = filename.found_in(d.out.stem, self._name_terms(d, cands))
        report.checks.append(
            redact.Check(
                "The file name gives nothing away",
                not found,
                ("it contains " + ", ".join(repr(f) for f in found)) if found else "",
            )
        )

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
            "nameRemoved": d.name_removed,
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

    def apply(
        self,
        doc_id: int,
        enabled: dict[str, bool],
        manual: list[dict],
        remember: dict | None,
        out_name: str | None = None,
    ) -> dict:
        with self.lock:
            d = self.docs[doc_id]
            a = d.analysis
            if a is None:
                raise ValueError(d.error or "document could not be read")
            if out_name and filename.sanitise(out_name) != d.out.name:
                d.custom_name = filename.sanitise(out_name)
                self._name_output(d)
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
        if d.out.resolve() == d.path.resolve():
            raise ValueError("The blacked-out copy would replace the original. Choose another file name.")
        report = redact.redact(d.path, boxes, d.out, self.profile)
        self._check_name(d, cands, report)
        return report
