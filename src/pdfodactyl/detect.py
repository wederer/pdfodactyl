"""Find the areas of a PDF that should be blacked out.

Every finding is a Candidate: one or more rectangles on a page, with a category
and a reason. Nothing is removed here; the review page (or batch mode) decides
which candidates to apply.

Sources, most reliable first:
  profile         your own details from profile.toml
  template-*      what you chose for this supplier last time
  pattern         contact and bank data: e-mail, phone, IBAN, BIC, VAT ID, ...
  label           values after "Verkäufer:", "i. A.", "BV:", ...
  company/meta    the supplier's name, from its legal form or the file properties
  header/footer/address   layout areas, for suppliers seen for the first time
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pymupdf

from .config import Identifiers, Profile, Supplier, find_supplier
from .textindex import Hit, Line, PageText, compact, fold, phone_digits, rect_tuple, tokens

CATEGORIES = {
    "you": "Your details",
    "person": "People",
    "supplier": "Supplier name",
    "contact": "Contact & bank data",
    "layout": "Letterhead & layout",
}
PRIORITY = {"you": 5, "person": 4, "supplier": 3, "contact": 2, "layout": 1}

# -- patterns --------------------------------------------------------------------

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}", re.I)
WEB_RE = re.compile(
    r"(?:https?://[^\s]+|\bwww\.[\w-]+(?:\.[\w-]+)+[^\s]*|\b[\w-]{3,}\.(?:de|com|at|ch|eu|net|org|info|biz|bayern)\b(?![@.\w]))",
    re.I,
)
PHONE_LABEL_RE = re.compile(
    r"\b(?:Tel(?:efon)?|Fon|Phone|Fax|Telefax|Mobil(?:funk)?|Handy|Mob)\b\.?\s*:?\s*(?P<v>(?:\+|00)?\d[\d ()/.\-]{4,}\d)",
    re.I,
)
PHONE_RE = re.compile(
    r"(?<![\w,.])(?:(?:\+49|0049)\s?(?:\(0\)\s?)?\d{2,5}|0\d{2,5}|\(0\d{2,5}\))(?:\s?[/-]\s?|\s)\d[\d \-]{2,}\d(?![\w,.])"
)
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){2,7}(?:\s?[A-Z0-9]{1,3})?\b")
BIC_RE = re.compile(r"\b[A-Z]{4}(?:DE|AT|CH|LI|LU|NL|BE|FR|IT|ES|PL|CZ|DK|SE)[A-Z0-9]{2}(?:[A-Z0-9]{3})?\b")
VAT_RE = re.compile(r"\b(?:DE\s?\d{3}\s?\d{3}\s?\d{3}|ATU\s?\d{8})\b")
TAXNO_RE = re.compile(r"(?:St(?:euer)?\.?-?\s?Nr\.?|Steuernummer)\s*:?\s*(?P<v>\d{2,3}\s?/\s?\d{3}\s?/\s?\d{4,5})", re.I)
REGISTER_RE = re.compile(r"\bHR\s?[AB]\s?\d{2,6}\b|\b(?:Amtsgericht|Registergericht)\s+[A-ZÄÖÜ][\wäöüß.\-]+")

PERSON_LABEL_RE = re.compile(
    r"(?:\b(?:Verkäufer|Ansprechpartner|Sachbearbeiter|Bearbeiter|Kundenberater|Fachberater|Berater|Vertreter|"
    r"Bauleiter|Projektleiter|Monteur|Inhaber|Geschäftsführer)(?:in)?\s*:|\bi\.\s?[AV]\.|\bppa\.)",
    re.I,
)
SITE_LABEL_RE = re.compile(
    r"\b(?:BV|Bauvorhaben|Baustelle|Lieferadresse|Lieferanschrift|Leistungsort|Montageort|Objekt(?:adresse)?)"
    r"(?:\s*/\s*[\wäöüß]+)?\s*:",
    re.I,
)
GREETING_RE = re.compile(r"^(?:mit\s+)?(?:freundlichen|freundlichem|besten|beste|herzlichen|viele)\s+gr(?:ü|ue)(?:ß|ss)(?:en|e)?\s*,?$", re.I)
COMPANY_RE = re.compile(
    r"(?i:\bgmbh\b(?:\s?&\s?co\.?\s?kg\b)?)|\b(?:AG|KG|OHG|UG|GbR)\b(?!\s*[\d,.=:/])|\be\.\s?K\.(?!\s*\d)"
)
SEPARATOR_RE = re.compile(r"\s(?:\||I|·|•|–|—|-)\s|,\s")
HONORIFIC = {"herr", "herrn", "frau", "hr", "fr", "dr", "dipl", "ing", "prof"}
STOP_TOKENS = {
    "gmbh", "mbh", "und", "the", "fenster", "holz", "haus", "technik", "service", "handel", "handwerk",
    "schreinerei", "tischlerei", "zimmerei", "elektro", "sanitaer", "heizung", "baustoffe", "fensterbau",
    "metallbau", "werkstatt", "partner", "gruppe", "group", "international", "deutschland", "bayern",
    "soehne", "sohn", "bauunternehmen", "innenausbau", "strasse", "str", "weg", "platz",
}
DOC_WORDS = {
    "angebot", "rechnung", "auftrag", "auftragsbestaetigung", "lieferschein", "dokument", "document",
    "untitled", "unbenannt", "microsoft", "word", "excel", "writer", "pdf", "scan", "seite", "page",
    "abschlagsrechnung", "schlussrechnung", "kostenvoranschlag", "gutschrift", "mahnung", "kopie", "admin",
    "user", "benutzer", "owner",
}


def iban_valid(value: str) -> bool:
    s = compact(value)
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", s):
        return False
    rearranged = s[4:] + s[:4]
    digits = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(digits) % 97 == 1


# -- data model ------------------------------------------------------------------


@dataclass
class Candidate:
    page: int
    rects: list[tuple[float, float, float, float]]
    category: str
    label: str
    text: str
    source: str
    enabled: bool = True
    id: str = ""
    zone: int | None = None  # index into the supplier's zones, for template areas

    def to_json(self) -> dict:
        return asdict(self)


@dataclass
class Analysis:
    path: Path
    page_sizes: list[tuple[float, float]]
    candidates: list[Candidate]
    identifiers: Identifiers
    supplier: Supplier | None
    supplier_guess: str
    warnings: list[str] = field(default_factory=list)


class _Collector:
    def __init__(self) -> None:
        self.items: list[Candidate] = []

    def add(self, page: int, hit: Hit, category: str, label: str, source: str, text: str | None = None) -> None:
        rects = [rect_tuple(r) for r in hit.rects if not r.is_empty]
        if rects:
            self.items.append(Candidate(page, rects, category, label, (text or hit.text).strip(), source))

    def add_rect(self, page: int, rect: pymupdf.Rect, category: str, label: str, source: str, text: str = "") -> None:
        if not rect.is_empty and rect.width > 1 and rect.height > 1:
            self.items.append(Candidate(page, [rect_tuple(rect)], category, label, text.strip(), source))


# -- main entry ------------------------------------------------------------------


def analyse(path: Path, profile: Profile, suppliers: list[Supplier]) -> Analysis:
    doc = pymupdf.open(path)
    try:
        return _analyse(doc, Path(path), profile, suppliers)
    finally:
        doc.close()


def _analyse(doc: pymupdf.Document, path: Path, profile: Profile, suppliers: list[Supplier]) -> Analysis:
    pages = [PageText(p) for p in doc]
    found = _Collector()
    ids = Identifiers()
    warnings: list[str] = []

    for pt in pages:
        if pt.ocr_missing:
            warnings.append(
                f"Page {pt.number + 1} has text that can only be read with OCR, and tesseract is not installed "
                "(brew install tesseract). Check that page by eye and mark areas by hand."
            )
        elif not pt.has_text and pt.page.get_images():
            warnings.append(f"Page {pt.number + 1} has no readable text (scanned?). Mark areas on it by hand.")

    _profile(pages, profile, found)
    _patterns(pages, profile, found, ids)
    person_names = _labels(pages, found)
    _person_names(pages, person_names, found)
    companies = _companies(pages, found)
    meta_names = _metadata(doc, pages, found)
    for domain in ids.domains:
        stem = domain.removeprefix("www.").split(".")[0]
        if len(stem) >= 5 and stem not in STOP_TOKENS:
            for pt in pages:
                for hit in pt.find_phrase(stem):
                    found.add(pt.number, hit, "supplier", "Supplier name", "company")

    supplier = find_supplier(ids, suppliers)
    if supplier:
        _apply_template(pages, supplier, found)
    else:
        _layout(pages, found, companies)

    keep = {" ".join(tokens(k)) for k in profile.keep + (supplier.keep if supplier else [])}
    candidates = _tidy(found.items)
    for c in candidates:
        if c.source != "profile" and " ".join(tokens(c.text)) in keep:
            c.enabled = False
        elif c.source == "profile" and " ".join(tokens(c.text)) in {" ".join(tokens(k)) for k in profile.keep}:
            c.enabled = False
    for i, c in enumerate(candidates):
        c.id = f"c{i + 1}"

    guess = supplier.name if supplier else _guess_name(companies, meta_names, ids)
    return Analysis(
        path=path,
        page_sizes=[(p.width, p.height) for p in pages],
        candidates=candidates,
        identifiers=ids,
        supplier=supplier,
        supplier_guess=guess,
        warnings=warnings,
    )


# -- individual detectors --------------------------------------------------------


def _profile(pages: list[PageText], profile: Profile, found: _Collector) -> None:
    name_parts = [p for p in profile.phrases() if p not in profile.addresses + profile.emails + profile.other]
    labelled = (
        [(p, "Name") for p in name_parts]
        + [(p, "Address") for p in profile.addresses]
        + [(p, "E-mail") for p in profile.emails]
        + [(p, "Your details") for p in profile.other]
    )
    for pt in pages:
        for phrase, label in labelled:
            for hit in pt.find_phrase(phrase):
                found.add(pt.number, hit, "you", label, "profile")
        for phone in profile.phones:
            for hit in pt.find_sequence(phone_digits(phone), phone_digits):
                found.add(pt.number, hit, "you", "Phone", "profile")
        for iban in profile.ibans:
            for hit in pt.find_sequence(compact(iban), compact):
                found.add(pt.number, hit, "you", "IBAN", "profile")


def _patterns(pages: list[PageText], profile: Profile, found: _Collector, ids: Identifiers) -> None:
    for pt in pages:
        for hit, m, _ in pt.regex(EMAIL_RE):
            found.add(pt.number, hit, "contact", "E-mail", "pattern")
            if not profile.owns_identifier(m.group(0)):
                ids.add_email(m.group(0))
        for hit, m, _ in pt.regex(WEB_RE):
            found.add(pt.number, hit, "contact", "Website", "pattern")
            domain = re.sub(r"^(?:https?://)?(?:www\.)?", "", m.group(0).lower()).split("/")[0].strip(".,;:")
            if "." in domain and not profile.owns_identifier(domain):
                ids.domains.add(domain)
        for hit, _, _ in pt.regex(PHONE_LABEL_RE, "v"):
            found.add(pt.number, hit, "contact", "Phone/fax", "pattern")
        for hit, _, _ in pt.regex(PHONE_RE):
            found.add(pt.number, hit, "contact", "Phone/fax", "pattern")
        iban_lines = set()
        for hit, m, line in pt.regex(IBAN_RE):
            value = _valid_iban_prefix(m.group(0))
            if value:
                found.add(pt.number, hit, "contact", "IBAN", "pattern")
                iban_lines.add(id(line))
                if not profile.owns_identifier(value):
                    ids.ibans.add(value)
        for hit, _, line in pt.regex(BIC_RE):
            if id(line) in iban_lines or re.search(r"\b(?:BIC|SWIFT)\b", line.text):
                found.add(pt.number, hit, "contact", "BIC", "pattern")
        for hit, m, _ in pt.regex(VAT_RE):
            found.add(pt.number, hit, "contact", "VAT ID", "pattern")
            ids.vat_ids.add(compact(m.group(0)))
        for hit, _, _ in pt.regex(TAXNO_RE, "v"):
            found.add(pt.number, hit, "contact", "Tax number", "pattern")
        for hit, _, _ in pt.regex(REGISTER_RE):
            found.add(pt.number, hit, "contact", "Company register", "pattern")


def _valid_iban_prefix(text: str) -> str | None:
    s = compact(text)
    for end in range(len(s), 14, -1):
        if iban_valid(s[:end]):
            return s[:end]
    return None


def _value_after(pt: PageText, line: Line, end: int, below: bool = True) -> tuple[Line, list[int]] | None:
    """The words following a label: rest of the line, the segment to its right, or the line below."""
    line._build()
    idx = [i for i, (a, _) in enumerate(line._offsets) if a >= end]  # type: ignore[union-attr]
    if idx:
        return line, idx
    right = pt.right_of(line)
    if right is not None:
        return right, list(range(len(right.words)))
    if below:
        under = pt.below(line)
        if under is not None:
            return under, list(range(len(under.words)))
    return None


def _name_words(line: Line, idx: list[int]) -> list[int]:
    """Keep only the name part of a label value: stop at phone, e-mail or digits."""
    keep = []
    for i in idx:
        w = line.words[i].text
        if re.match(r"^(?:Tel|Fax|E-?Mail|Mobil|Handy|Telefon)\b", w, re.I) or re.search(r"[\d@]", w):
            break
        keep.append(i)
    if not any(re.search(r"[^\W\d_]{2,}", line.words[i].text) for i in keep):
        return []
    return keep[:5]


def _labels(pages: list[PageText], found: _Collector) -> list[str]:
    names = []
    for pt in pages:
        for line in list(pt.lines):
            text = line.text
            for m in PERSON_LABEL_RE.finditer(text):
                value = _value_after(pt, line, m.end(), below=False)
                if value:
                    vline, idx = value
                    idx = _name_words(vline, idx)
                    if idx:
                        li = pt.line_index(vline)
                        hit = pt._hit_from([(li, i) for i in idx])
                        found.add(pt.number, hit, "person", "Name", "label")
                        names.append(hit.text)
            for m in SITE_LABEL_RE.finditer(text):
                value = _value_after(pt, line, m.end())
                if value:
                    vline, idx = value
                    li = pt.line_index(vline)
                    hit = pt._hit_from([(li, i) for i in idx])
                    if re.search(r"\w{3,}", hit.text):
                        found.add(pt.number, hit, "you", "Building site", "label")
            if GREETING_RE.match(text.strip()):
                under = pt.below(line, x_tolerance=30)
                for _ in range(2):
                    if under is None or len(under.words) > 5 or re.search(r"\d", under.text):
                        break
                    if PERSON_LABEL_RE.match(under.text):
                        break  # "i. A. Name": the label rule above already has it
                    ui = pt.line_index(under)
                    hit = pt._hit_from([(ui, i) for i in range(len(under.words))])
                    found.add(pt.number, hit, "person", "Signature", "label")
                    names.append(re.sub(r"^\s*i\.\s?[AV]\.\s*", "", hit.text, flags=re.I))
                    under = pt.below(under, x_tolerance=30)
    return names


def _person_names(pages: list[PageText], names: list[str], found: _Collector) -> None:
    """A name found after a label is blacked out everywhere else in the document too."""
    phrases = set()
    for name in names:
        toks = [t for t in tokens(name) if t not in HONORIFIC and not t.isdigit()]
        if 2 <= len(toks) <= 4:
            phrases.add(" ".join(toks))
            if len(toks[-1]) >= 4:
                phrases.add(toks[-1])
    for phrase in phrases:
        for pt in pages:
            for hit in pt.find_phrase(phrase):
                found.add(pt.number, hit, "person", "Name", "label")


def _companies(pages: list[PageText], found: _Collector) -> list[str]:
    """Company names recognised by their legal form (GmbH, KG, ...), searched everywhere."""
    names: list[str] = []
    for pt in pages:
        for line in pt.lines:
            # only the letterhead and footer: company names in item texts are
            # usually manufacturers, which belong to the offer
            cy = (line.rect.y0 + line.rect.y1) / 2
            if 0.22 * pt.height < cy < 0.8 * pt.height:
                continue
            for m in COMPANY_RE.finditer(line.text):
                before = line.text[: m.start()]
                cut = 0
                for sep in SEPARATOR_RE.finditer(before):
                    cut = sep.end()
                words = before[cut:].split()[-4:]
                if not words:
                    continue
                name = " ".join(words + [m.group(0)])
                if name not in names:
                    names.append(name)
    searched = set()
    for name in names:
        for phrase in [name] + [t for t in tokens(name) if len(t) >= 4 and t not in STOP_TOKENS and not t.isdigit()]:
            key = " ".join(tokens(phrase))
            if key in searched:
                continue
            searched.add(key)
            for pt in pages:
                for hit in pt.find_phrase(phrase):
                    found.add(pt.number, hit, "supplier", "Supplier name", "company")
    return names


def _metadata(doc: pymupdf.Document, pages: list[PageText], found: _Collector) -> list[str]:
    """Names hidden in the file properties (author, title) usually belong to the supplier."""
    meta = doc.metadata or {}
    phrases: list[str] = []
    for key in ("author", "title", "subject"):
        value = (meta.get(key) or "").strip()
        if not value:
            continue
        user = re.search(r"[\\/](?:Users|home|Dokumente und Einstellungen)[\\/]([^\\/]+)", value, re.I)
        if user:
            phrases.append(user.group(1))
            continue
        if re.search(r"[\\/]|\.\w{2,4}$", value):
            continue
        for part in re.split(r"\s[–—\-|]\s|[|;,]", value):
            part = part.strip()
            if part:
                phrases.append(part)
    out = []
    for phrase in phrases:
        toks = tokens(phrase)
        useful = [t for t in toks if len(t) >= 4 and t not in DOC_WORDS and t not in STOP_TOKENS and not t.isdigit()]
        if not useful:
            continue
        out.append(phrase)
        for p in {phrase, *useful}:
            for pt in pages:
                for hit in pt.find_phrase(p):
                    found.add(pt.number, hit, "supplier", "From file properties", "metadata")
    return out


def _apply_template(pages: list[PageText], supplier: Supplier, found: _Collector) -> None:
    n = len(pages)
    for pt in pages:
        page_rect = pt.page.rect
        for zi, z in enumerate(supplier.zones):
            if z.applies_to(pt.number, n):
                r = pymupdf.Rect(z.rect) & page_rect
                text = pt.page.get_textbox(r) if not r.is_empty else ""
                found.add_rect(pt.number, r, "layout", z.label, "template-zone", " ".join(text.split())[:200])
                if found.items and found.items[-1].source == "template-zone":
                    found.items[-1].zone = zi
        for phrase in supplier.always:
            for hit in pt.find_phrase(phrase):
                found.add(pt.number, hit, "supplier", "Remembered text", "template-text")


# -- layout heuristics for suppliers seen for the first time -----------------------


@dataclass
class _El:
    rect: pymupdf.Rect
    kind: str  # text | image | graphic
    strong: bool = False  # contact or bank data
    weak: bool = False  # the company's name
    text: str = ""

    @property
    def signal(self) -> bool:
        return self.strong or self.weak


def _line_signals(text: str, company_tokens: set[str]) -> tuple[bool, bool]:
    strong = any(r.search(text) for r in (EMAIL_RE, WEB_RE, PHONE_RE, PHONE_LABEL_RE, VAT_RE, REGISTER_RE))
    if not strong:
        m = IBAN_RE.search(text)
        strong = bool(m and _valid_iban_prefix(m.group(0)))
    weak = bool(COMPANY_RE.search(text)) or bool(company_tokens & set(tokens(text)))
    return strong, weak


def _elements(pt: PageText, company_tokens: set[str]) -> list[_El]:
    page = pt.page
    area = pt.width * pt.height
    els = [
        _El(line.rect, "text", *_line_signals(line.text, company_tokens), text=line.text)
        for line in pt.lines
        if line.visible
    ]
    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"]) & page.rect
        if not r.is_empty and r.width * r.height < 0.5 * area:
            els.append(_El(r, "image"))
    for d in page.get_drawings():
        r = pymupdf.Rect(d["rect"]) & page.rect
        if r.is_empty or r.width * r.height > 0.5 * area:
            continue
        if d.get("fill") in ((1, 1, 1), (1.0, 1.0, 1.0)) and not d.get("color"):
            continue
        els.append(_El(r, "graphic"))
    return els


def _clusters(els: list[_El], gap: float, from_bottom: bool) -> list[list[_El]]:
    if not els:
        return []
    order = sorted(els, key=lambda e: -e.rect.y1 if from_bottom else e.rect.y0)
    clusters = [[order[0]]]
    edge = order[0].rect.y0 if from_bottom else order[0].rect.y1
    for e in order[1:]:
        near = (edge - e.rect.y1 <= gap) if from_bottom else (e.rect.y0 - edge <= gap)
        if near:
            clusters[-1].append(e)
            edge = min(edge, e.rect.y0) if from_bottom else max(edge, e.rect.y1)
        else:
            clusters.append([e])
            edge = e.rect.y0 if from_bottom else e.rect.y1
    return clusters


def _union(els: list[_El]) -> pymupdf.Rect:
    r = pymupdf.Rect(els[0].rect)
    for e in els[1:]:
        r |= e.rect
    return r


def _layout(pages: list[PageText], found: _Collector, companies: list[str]) -> None:
    company_tokens = {t for c in companies for t in tokens(c) if len(t) >= 4 and t not in STOP_TOKENS}
    first_address = ""
    for pt in pages:
        H = pt.height
        els = _elements(pt, company_tokens)
        header_rects = []
        top = [e for e in els if e.rect.y1 <= 0.2 * H]
        for i, cl in enumerate(_clusters(top, 12, from_bottom=False)):
            graphic = any(e.kind != "text" for e in cl)
            signal = any(e.signal for e in cl)
            if not (signal or (i == 0 and graphic)):
                break
            r = _union(cl)
            if r.height < 3 and not signal:
                continue
            header_rects.append(r)
            text = " ".join(e.text for e in cl if e.text)
            found.add_rect(pt.number, r + (-2, -2, 2, 2), "layout", "Letterhead", "header", text)
        bottom = [e for e in els if e.rect.y0 >= 0.8 * H]
        for i, cl in enumerate(_clusters(bottom, 10, from_bottom=True)):
            graphic = any(e.kind == "image" for e in cl)
            # the lowest block may be recognised by the company name alone; blocks
            # above it (often a greeting and signature) need real contact data
            signal = any(e.signal for e in cl) if i == 0 else any(e.strong for e in cl)
            if not (signal or (i == 0 and graphic)):
                break
            text = " ".join(e.text for e in sorted(cl, key=lambda e: (e.rect.y0, e.rect.x0)) if e.text)
            found.add_rect(pt.number, _union(cl) + (-2, -2, 2, 2), "layout", "Footer", "footer", text)
        _contact_blocks(pt, found)
        block = _address_block(pt, header_rects)
        if block:
            rect, text = block
            key = " ".join(tokens(text))
            if pt.number == 0:
                first_address = key
            # later pages only repeat the address window if it says the same thing
            if pt.number == 0 or key == first_address:
                found.add_rect(pt.number, rect + (-2, -2, 2, 2), "layout", "Address block", "address", text)


def _address_block(pt: PageText, exclude: list[pymupdf.Rect]) -> tuple[pymupdf.Rect, str] | None:
    """The recipient address window of a DIN 5008 letter (left, upper third of the page)."""
    H = pt.height
    picked: list[Line] = []
    for line in pt.lines:
        if not line.visible:
            continue
        r = line.rect
        cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
        if r.x0 >= 25 and cx <= 310 and r.x1 <= 330 and 0.09 * H <= cy <= 0.31 * H:
            if not any(e.contains(r) for e in exclude):
                picked.append(line)
    if len(picked) < 2:
        return None
    r = pymupdf.Rect(picked[0].rect)
    for line in picked[1:]:
        r |= line.rect
    return r, " ".join(line.text for line in picked)


CONTACT_LINE_RE = re.compile(
    r"^(?:Verkäufer|Ansprechpartner|Sachbearbeiter|Bearbeiter|Kundenberater|Berater|Vertreter|Tel(?:efon)?|"
    r"Telefax|Fax|E-?Mail|Mobil|Handy|Durchwahl|Internet|Web)(?:in)?\b\.?\s*:?",
    re.I,
)


def _contact_blocks(pt: PageText, found: _Collector) -> None:
    """A stack of 'Verkäufer: / Telefon: / E-Mail:' lines, blacked out as one block."""
    starts = [line for line in pt.lines if line.visible and CONTACT_LINE_RE.match(line.text)]
    used: set[int] = set()
    for i, first in enumerate(starts):
        if i in used:
            continue
        group = [first]
        for j in range(i + 1, len(starts)):
            cand, last = starts[j], group[-1]
            gap = cand.rect.y0 - last.rect.y1
            if abs(cand.rect.x0 - first.rect.x0) <= 4 and -1 <= gap <= 1.2 * max(last.rect.height, 8):
                group.append(cand)
                used.add(j)
        if len(group) < 3:
            continue
        r = pymupdf.Rect(group[0].rect)
        for line in group:
            r |= line.rect
            right = pt.right_of(line)
            if right is not None:
                r |= right.rect
        text = " ".join(line.text for line in group)
        found.add_rect(pt.number, r + (-2, -2, 2, 2), "layout", "Contact block", "contact-block", text)


# -- tidying ---------------------------------------------------------------------


def _contained(inner: tuple, outer: tuple, tol: float = 1.5) -> bool:
    return (
        inner[0] >= outer[0] - tol
        and inner[1] >= outer[1] - tol
        and inner[2] <= outer[2] + tol
        and inner[3] <= outer[3] + tol
    )


def _tidy(items: list[Candidate]) -> list[Candidate]:
    # 1. drop exact duplicates, keeping the more specific category
    seen: dict[tuple, Candidate] = {}
    for c in items:
        key = (c.page, tuple(c.rects))
        prev = seen.get(key)
        if prev is None or PRIORITY[c.category] > PRIORITY[prev.category]:
            seen[key] = c
    items = list(seen.values())

    # 2. drop a finding that lies inside another one of equal or higher priority.
    #    Layout areas never swallow detailed findings, so switching a layout area
    #    off still leaves your name and the supplier's phone number blacked out.
    by_page: dict[int, list[Candidate]] = {}
    for c in items:
        by_page.setdefault(c.page, []).append(c)
    def inside(a: Candidate, b: Candidate) -> bool:
        return all(any(_contained(ra, rb) for rb in b.rects) for ra in a.rects)

    kept: list[Candidate] = []
    for page, cands in sorted(by_page.items()):
        for ia, a in enumerate(cands):
            swallowed = False
            for ib, b in enumerate(cands):
                if ia == ib:
                    continue
                if b.category == "layout" and a.category != "layout":
                    continue
                if PRIORITY[b.category] < PRIORITY[a.category]:
                    continue
                if inside(a, b):
                    if inside(b, a) and PRIORITY[b.category] == PRIORITY[a.category] and ib > ia:
                        continue  # the same area found twice: keep the first
                    swallowed = True
                    break
            if not swallowed:
                kept.append(a)

    # 3. merge neighbouring pieces of your own details on one line ("Name - Street - Town")
    merged: list[Candidate] = []
    for c in sorted(kept, key=lambda c: (c.page, c.rects[0][1], c.rects[0][0])):
        last = merged[-1] if merged else None
        if (
            last
            and c.category == "you"
            and last.category == "you"
            and last.page == c.page
            and len(c.rects) == 1
            and len(last.rects) == 1
            and abs((c.rects[0][1] + c.rects[0][3]) / 2 - (last.rects[0][1] + last.rects[0][3]) / 2) < 3
            and 0 <= c.rects[0][0] - last.rects[0][2] < 14
        ):
            a, b = last.rects[0], c.rects[0]
            last.rects = [(min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))]
            last.text = f"{last.text} {c.text}"
            if last.label != c.label:
                last.label = "Your details"
            continue
        merged.append(c)
    merged.sort(key=lambda c: (c.page, c.rects[0][1], c.rects[0][0]))
    return merged


def _pretty(name: str) -> str:
    if not name.isupper():
        return name
    fixed = {"GMBH": "GmbH", "MBH": "mbH", "CO.": "Co.", "KG": "KG", "AG": "AG", "UG": "UG", "OHG": "OHG", "GBR": "GbR"}
    return " ".join(fixed.get(w, w.capitalize()) for w in name.split())


def _guess_name(companies: list[str], meta_names: list[str], ids: Identifiers) -> str:
    if companies:
        return _pretty(companies[0])
    for name in meta_names:
        if 1 <= len(name.split()) <= 4 and not re.search(r"\d", name):
            return name
    if ids.domains:
        return sorted(ids.domains)[0].removeprefix("www.").split(".")[0].capitalize()
    return ""


def summarise(c: Candidate) -> str:
    return f"p{c.page + 1} {c.category:<8} {c.label:<22} {fold(c.text)[:60]}"
