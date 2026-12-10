"""Keep names and addresses out of the file name of the blacked-out copy.

A copy called "Angebot_Mustermann_Musterweg.pdf" would give away what the
redaction hides, so the same details are looked for in the file name: your
profile, and the names, addresses and numbers found in the document.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from .config import Profile
from .detect import DOC_WORDS, STOP_TOKENS, Candidate
from .textindex import fold, tokens

SUBSTRING_MIN = 5  # shorter terms must match a whole word ("Max" is not cut out of "Maximal")
STREET_WORDS = {"strasse", "str", "weg", "platz", "gasse", "allee", "ring", "neue", "alte", "am", "an", "der", "die"}
_SEP = r"[\s_\-.,;+]"


def terms(profile: Profile, candidates: Iterable[Candidate] = (), extra: Iterable[str] = ()) -> list[str]:
    """What must not appear in a file name."""
    out: list[str] = []
    keep = {" ".join(tokens(k)) for k in profile.keep}
    out += profile.names + profile.addresses + profile.emails + profile.phones + profile.ibans + profile.other
    for name in profile.names:
        out += name.split()
    for addr in profile.addresses:  # the street or town alone is telling too
        out += [t for t in re.split(r"[\s,]+", addr) if len(fold(t)) >= 5 and fold(t) not in STREET_WORDS]
    for c in candidates:
        if not c.enabled or c.category == "layout" or " ".join(tokens(c.text)) in keep:
            continue
        out.append(c.text)
        if c.category in ("person", "supplier"):  # names: each word on its own
            out += [t for t in re.split(r"[\s,]+", c.text) if len(t) >= 3]
    out += list(extra)
    return [t for t in out if " ".join(tokens(t)) not in keep]


def _keys(term: str) -> list[str]:
    toks = tokens(term)
    if not toks or all(t in DOC_WORDS or t in STOP_TOKENS or t in STREET_WORDS for t in toks):
        return []
    key = "".join(toks)
    if key.isdigit():
        if len(key) < 6:
            return []  # house numbers, quantities
        # a phone number also in its international forms: 171..., 49171...
        return [key, key[1:], "49" + key[1:]] if key.startswith("0") else [key]
    return [key] if len(key) >= 3 else []


def _folded_with_index(text: str) -> tuple[str, list[int]]:
    """Letters and digits of text, folded, with the index of each in the original."""
    chars, index = [], []
    for i, ch in enumerate(text):
        for c in fold(ch):
            if c.isalnum():
                chars.append(c)
                index.append(i)
    return "".join(chars), index


def find(stem: str, term_list: Iterable[str]) -> list[tuple[int, int]]:
    """Spans of the (NFC) stem that contain any term, merged."""
    stem = unicodedata.normalize("NFC", stem)
    folded, index = _folded_with_index(stem)
    words = [(m.start(), m.end(), "".join(tokens(m.group()))) for m in re.finditer(r"[^\W_]+", stem)]
    spans = []
    for key in {k for t in term_list for k in _keys(t)}:
        if len(key) >= SUBSTRING_MIN:
            pos = folded.find(key)
            while pos >= 0:
                spans.append((index[pos], index[pos + len(key) - 1] + 1))
                pos = folded.find(key, pos + 1)
        else:
            spans += [(a, b) for a, b, w in words if w == key]
    spans.sort()
    merged: list[tuple[int, int]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged


def found_in(stem: str, term_list: Iterable[str]) -> list[str]:
    stem = unicodedata.normalize("NFC", stem)
    return [stem[a:b] for a, b in find(stem, term_list)]


def _tidy_separators(match: re.Match[str]) -> str:
    run = match.group(0)
    if "-" in run and " " in run:
        return " - "
    if " " in run:
        return " "
    return run[0]


def clean(stem: str, term_list: Iterable[str]) -> tuple[str, list[str]]:
    """The stem without any term, and the pieces that were taken out."""
    stem = unicodedata.normalize("NFC", stem)
    spans = find(stem, term_list)
    if not spans:
        return stem, []
    removed = [stem[a:b] for a, b in spans]
    out, pos = [], 0
    for a, b in spans:
        out.append(stem[pos:a])
        pos = b
    out.append(stem[pos:])
    result = "".join(out)
    result = re.sub(r"\(\s*\)|\[\s*\]", "", result)
    result = re.sub(f"{_SEP}{{2,}}", _tidy_separators, result)
    result = re.sub(f"^{_SEP}+|{_SEP}+$", "", result)
    return result or "Dokument", removed


def sanitise(name: str) -> str:
    """A file name typed on the review page: no folders, ends in .pdf."""
    name = unicodedata.normalize("NFC", name).replace("/", "-").replace("\\", "-").replace(":", "-").strip()
    name = name.lstrip(".") or "Dokument"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name
