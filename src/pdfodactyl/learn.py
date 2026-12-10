"""Turn a finished review into a supplier file, so the next document starts from it."""

from __future__ import annotations

import copy
from dataclasses import dataclass

import pymupdf

from .config import Profile, Supplier, Zone, slugify
from .detect import Analysis, Candidate
from .textindex import tokens

LAYOUT_SOURCES = {"header", "footer", "address", "contact-block"}
TEXT_SOURCES = {"company", "metadata", "label", "template-text"}


@dataclass
class ManualBox:
    page: int
    rect: tuple[float, float, float, float]
    all_pages: bool = False
    text: str = ""


def _key(text: str) -> str:
    return " ".join(tokens(text))


def _iou(a: pymupdf.Rect, b: pymupdf.Rect) -> float:
    inter = a & b
    if inter.is_empty:
        return 0.0
    ia = inter.width * inter.height
    return ia / (a.width * a.height + b.width * b.height - ia)


def _selector(pages: set[int], count: int, source: str) -> str | list[int]:
    if source == "address" and pages == {0}:
        return "first"
    if len(pages) == count or count == 1:
        return "all"
    if pages == {0}:
        return "first"
    if pages == {count - 1}:
        return "last"
    if pages == set(range(1, count)):
        return "rest"
    return sorted(p + 1 for p in pages)


def learn(
    existing: Supplier | None,
    name: str,
    analysis: Analysis,
    candidates: list[Candidate],
    manual: list[ManualBox],
    profile: Profile,
) -> Supplier:
    count = len(analysis.page_sizes)
    if existing:
        s = copy.deepcopy(existing)
        s.name = name or existing.name
    else:
        s = Supplier(name=name or analysis.supplier_guess or "Supplier", slug=slugify(name or analysis.supplier_guess))

    # recognise the supplier by what this document showed
    ids = analysis.identifiers
    s.match.vat_ids |= ids.vat_ids
    s.match.ibans |= ids.ibans
    s.match.emails |= ids.emails
    s.match.domains |= ids.domains

    # zones: remembered ones you kept, plus new layout areas you kept
    zones: list[Zone] = []
    if existing:
        used = {c.zone for c in candidates if c.source == "template-zone" and c.zone is not None}
        kept = {c.zone for c in candidates if c.source == "template-zone" and c.enabled and c.zone is not None}
        for zi, z in enumerate(existing.zones):
            if zi in kept or zi not in used:  # zones that did not apply to this document stay
                zones.append(z)

    groups: list[tuple[pymupdf.Rect, set[int], str, str]] = []
    for c in candidates:
        if not c.enabled or c.source not in LAYOUT_SOURCES:
            continue
        r = pymupdf.Rect(c.rects[0])
        for i, (gr, pages, src, label) in enumerate(groups):
            if src == c.source and _iou(gr, r) >= 0.7:
                groups[i] = (gr | r, pages | {c.page}, src, label)
                break
        else:
            groups.append((r, {c.page}, c.source, c.label))
    for r, pages, src, label in groups:
        padded = r + (-3, -3, 3, 3)
        zones.append(Zone(label, _selector(pages, count, src), [padded.x0, padded.y0, padded.x1, padded.y1]))

    always = {_key(t): t for t in s.always}
    keep = {_key(t): t for t in s.keep}
    for c in candidates:
        if c.source not in TEXT_SOURCES or c.category not in ("supplier", "person") or not c.text:
            continue
        if profile.contains(c.text):
            continue  # never copy your own details into a supplier file
        k = _key(c.text)
        if not k:
            continue
        if c.enabled:
            always.setdefault(k, c.text)
            keep.pop(k, None)
        else:
            keep.setdefault(k, c.text)
            always.pop(k, None)

    for m in manual:
        if m.all_pages:
            zones.append(Zone("Your area", "all", list(m.rect)))
            continue
        lines = [" ".join(line.split()) for line in m.text.splitlines() if line.strip()]
        useful = [line for line in lines if len(_key(line)) >= 3 and not profile.contains(line)]
        if useful:
            for line in useful:
                always.setdefault(_key(line), line)
                keep.pop(_key(line), None)
        elif not lines:
            sel: str | list[int] = "first" if m.page == 0 else ("last" if m.page == count - 1 else [m.page + 1])
            zones.append(Zone("Your area", sel, list(m.rect)))

    s.zones = zones
    s.always = sorted(always.values(), key=_key)
    s.keep = sorted(keep.values(), key=_key)
    return s
