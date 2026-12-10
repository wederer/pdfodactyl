"""Black out areas for real, clean the file, and check the result.

Redaction here removes what lies under each box (text, image pixels and
vector graphics fully inside it) instead of drawing a rectangle over it. The
file is then stripped of everything else that can carry names: document
properties, XMP metadata, comments, links, attachments, form data, hidden
text and the old versions kept by incremental saves.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from . import metadata, ocr
from .config import Profile
from .detect import EMAIL_RE, IBAN_RE, PHONE_RE, VAT_RE, _valid_iban_prefix
from .textindex import PageText, compact, phone_digits, tokens

SUFFIX = "_geschwärzt"


@dataclass
class Box:
    page: int
    rect: tuple[float, float, float, float]
    text: str = ""  # what was under it, for the leak check


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class Report:
    output: Path
    checks: list[Check] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    def to_json(self) -> dict:
        return {
            "output": str(self.output),
            "ok": self.ok,
            "checks": [c.__dict__ for c in self.checks],
            "warnings": self.warnings,
        }


def output_path(src: Path, out_dir: Path | None = None) -> Path:
    stem = unicodedata.normalize("NFC", src.stem)
    return (out_dir or src.parent) / f"{stem}{SUFFIX}.pdf"


def is_output(path: Path) -> bool:
    return unicodedata.normalize("NFC", path.stem).endswith(SUFFIX)


def redact(src: Path, boxes: list[Box], dest: Path, profile: Profile) -> Report:
    doc = pymupdf.open(src)
    if doc.needs_pass:
        raise ValueError(f"{src.name} is password protected; open it once and save an unprotected copy first.")
    try:
        # Bake comments and form fields into the page so their visible part can be
        # blacked out too; their hidden text (popup notes, field names) is dropped.
        try:
            doc.bake(annots=True, widgets=True)
        except Exception:
            pass
        by_page: dict[int, list[Box]] = {}
        for b in boxes:
            if 0 <= b.page < len(doc):
                by_page.setdefault(b.page, []).append(b)
        flattened = []
        for pno, page_boxes in by_page.items():
            # Fonts without a text mapping often report huge character boxes, so
            # removing one word would also remove its neighbours. Such pages are
            # turned into an image first; the boxes then blank the image pixels.
            regions = ocr.unreadable_regions(doc[pno])
            if any(reg.intersects(pymupdf.Rect(b.rect)) for reg in regions for b in page_boxes):
                for b in page_boxes:
                    if not b.text:
                        b.text = doc[pno].get_textbox(pymupdf.Rect(b.rect))
                _flatten(doc, pno)
                flattened.append(pno + 1)
        for pno, page_boxes in by_page.items():
            page = doc[pno]
            for b in page_boxes:
                if not b.text:
                    b.text = page.get_textbox(pymupdf.Rect(b.rect))
                page.add_redact_annot(pymupdf.Rect(b.rect), fill=(0, 0, 0), cross_out=False)
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                text=pymupdf.PDF_REDACT_TEXT_REMOVE,
            )
        doc.scrub(
            attached_files=True,
            clean_pages=True,
            embedded_files=True,
            hidden_text=True,
            javascript=True,
            metadata=True,
            redactions=False,
            remove_links=True,
            reset_fields=True,
            reset_responses=True,
            thumbnails=True,
            xml_metadata=True,
        )
        doc.set_metadata({})
        doc.del_xml_metadata()
        metadata.strip(doc)
        doc.set_toc([])
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".tmp.pdf")
        doc.save(tmp, garbage=4, deflate=True, clean=True, encryption=pymupdf.PDF_ENCRYPT_NONE, no_new_id=True)
    finally:
        doc.close()
    tmp.replace(dest)
    report = verify(dest, boxes, profile)
    if flattened:
        pages = ", ".join(map(str, flattened))
        report.warnings.insert(
            0,
            f"Page {pages} uses a font that can't be blacked out word by word, so it was turned into an image "
            "(its text can no longer be selected).",
        )
    return report


def _flatten(doc: pymupdf.Document, pno: int, dpi: int = 200) -> None:
    page = doc[pno]
    pix = page.get_pixmap(dpi=dpi)
    width, height = page.rect.width, page.rect.height
    doc.delete_page(pno)
    new = doc.new_page(pno, width=width, height=height)
    new.insert_image(new.rect, pixmap=pix)


# -- checking ---------------------------------------------------------------------


def _secret_lines(boxes: list[Box]) -> list[str]:
    """Lines of blacked-out text that are distinctive enough to search for."""
    out = []
    for b in boxes:
        for line in b.text.splitlines():
            toks = tokens(line)
            if sum(len(t) for t in toks) >= 6 and any(len(t) >= 4 and not t.isdigit() for t in toks):
                out.append(" ".join(line.split()))
    return sorted(set(out))


def verify(path: Path, boxes: list[Box], profile: Profile) -> Report:
    report = Report(output=path)
    doc = pymupdf.open(path)
    try:
        pages = [PageText(p) for p in doc]

        # 1. nothing readable is left under any box
        leftovers = []
        for b in boxes:
            if 0 <= b.page < len(doc):
                left = doc[b.page].get_textbox(pymupdf.Rect(b.rect)).strip()
                if left:
                    leftovers.append(f"page {b.page + 1}: {left[:40]!r}")
        report.checks.append(
            Check("Text under the boxes is gone", not leftovers, "; ".join(leftovers[:5]))
        )

        # 2. your own details appear nowhere
        found = []
        for pt in pages:
            for phrase in profile.phrases():
                if pt.find_phrase(phrase) and " ".join(tokens(phrase)) not in {" ".join(tokens(k)) for k in profile.keep}:
                    found.append(f"{phrase!r} on page {pt.number + 1}")
            for phone in profile.phones:
                if pt.find_sequence(phone_digits(phone), phone_digits):
                    found.append(f"phone {phone!r} on page {pt.number + 1}")
            for iban in profile.ibans:
                if pt.find_sequence(compact(iban), compact):
                    found.append(f"IBAN on page {pt.number + 1}")
        if profile.empty:
            report.checks.append(Check("Your details appear nowhere", True, "no profile set up, so not checked"))
        else:
            report.checks.append(Check("Your details appear nowhere", not found, "; ".join(found[:5])))

        # 3. the file carries no properties, attachments, links or comments
        meta = {k: v for k, v in (doc.metadata or {}).items() if v and k not in ("format", "encryption")}
        xml = doc.xref_xml_metadata()
        report.checks.append(
            Check(
                "File properties are empty",
                not meta and not xml,
                ", ".join(f"{k}={v!r}" for k, v in meta.items()) + (" XMP metadata" if xml else ""),
            )
        )
        hidden = metadata.find(doc)
        report.checks.append(Check("No hidden metadata in pages or images", not hidden, "; ".join(hidden[:5])))
        extras = []
        if doc.embfile_count():
            extras.append(f"{doc.embfile_count()} attachments")
        for page in doc:
            if page.get_links():
                extras.append(f"links on page {page.number + 1}")
            if list(page.annots()):
                extras.append(f"comments on page {page.number + 1}")
        report.checks.append(Check("No links, comments or attachments", not extras, "; ".join(extras[:5])))

        # warnings: blacked-out text that is still readable somewhere else
        for line in _secret_lines(boxes):
            pages_with = [pt.number + 1 for pt in pages if pt.find_phrase(line)]
            if pages_with:
                report.warnings.append(
                    f"{line!r} was blacked out but is still readable on page {', '.join(map(str, pages_with))}"
                )
        missing_ocr = [pt.number + 1 for pt in pages if pt.ocr_missing]
        if missing_ocr:
            report.warnings.append(
                f"Pages {missing_ocr} contain text that can only be read with OCR, and tesseract is not installed."
            )
    finally:
        doc.close()
    return report


# -- auditing any PDF ---------------------------------------------------------------


def audit(path: Path, profile: Profile, suppliers: list | None = None) -> list[str]:
    """Everything in a PDF that could identify someone. Used by `pdfodactyl check`."""
    from .detect import CATEGORIES, analyse

    findings = []
    doc = pymupdf.open(path)
    try:
        meta = {k: v for k, v in (doc.metadata or {}).items() if v and k not in ("format", "encryption")}
        if meta:
            findings.append("File properties: " + "; ".join(f"{k} = {v!r}" for k, v in meta.items()))
        if doc.xref_xml_metadata():
            findings.append("XMP metadata present")
        if doc.embfile_count():
            findings.append(f"{doc.embfile_count()} attached files")
        findings += metadata.find(doc)
        for page in doc:
            n = page.number + 1
            for link in page.get_links():
                if link.get("uri"):
                    findings.append(f"page {n}: link to {link['uri']!r}")
            for annot in page.annots():
                if annot.type[1] == "Redact" and not page.get_textbox(annot.rect).strip():
                    continue  # an applied redaction whose marker was left behind
                content = (annot.info or {}).get("content") or ""
                findings.append(f"page {n}: {annot.type[1]} comment {content[:40]!r}")
            hidden = [
                "".join(chr(c[0]) for c in s["chars"])
                for s in page.get_texttrace()
                if s.get("type") == 3 or s.get("opacity", 1) == 0
            ]
            hidden_text = " ".join(h for h in hidden if h.strip())
            if re.search(r"\w{3,}", hidden_text):
                findings.append(f"page {n}: invisible text {hidden_text[:50]!r}")
    finally:
        doc.close()
    analysis = analyse(path, profile, suppliers or [])
    from . import filename

    extra = [analysis.supplier.name if analysis.supplier else analysis.supplier_guess]
    in_name = filename.found_in(path.stem, filename.terms(profile, analysis.candidates, [*extra, *extra[0].split()]))
    if in_name:
        findings.insert(0, "File name contains " + ", ".join(repr(x) for x in in_name))
    for c in analysis.candidates:
        if c.category != "layout":
            findings.append(f"page {c.page + 1}: {CATEGORIES[c.category]} ({c.label}) {c.text[:60]!r}")
    findings += analysis.warnings
    return findings
