"""Synthetic quotes for the tests. Real documents stay out of the repository."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

PROFILE = """\
names = ["Erika Musterfrau"]
addresses = ["Musterweg 5", "12345 Musterstadt"]
phones = ["0171 2345678"]
emails = ["erika@example.org"]
ibans = []
other = []
keep = []
"""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    (h / "profile.toml").write_text(PROFILE, encoding="utf-8")
    monkeypatch.setenv("PDFODACTYL_HOME", str(h))
    return h


def _text(page: pymupdf.Page, x: float, y: float, text: str, size: float = 9, **kw) -> None:
    page.insert_text((x, y), text, fontsize=size, fontname="helv", **kw)


def make_quote(path: Path, item: str = "Fenster 980 x 1285 mm", customer_line: str = "Musterweg 5") -> Path:
    doc = pymupdf.open()
    for pno in range(2):
        page = doc.new_page(width=595, height=842)
        # letterhead: a logo made of vector shapes, top right
        page.draw_rect(pymupdf.Rect(400, 25, 580, 80), color=(0, 0.3, 0.6), fill=(0, 0.3, 0.6))
        _text(page, 60, 140, "BEISPIEL BAU GMBH | Hauptstr. 1 | 99999 Beispielstadt", 6)
        # recipient address window
        _text(page, 60, 165, "Frau")
        _text(page, 60, 177, "Erika Musterfrau")
        _text(page, 60, 189, customer_line)
        _text(page, 60, 201, "12345 Musterstadt")
        _text(page, 60, 215, "Handy: +49 171 2345678", 7)
        # contact block, top right
        _text(page, 320, 220, "Verkäufer: Hans Beispiel")
        _text(page, 320, 234, "Telefon: 09999/123-45")
        _text(page, 320, 248, "Telefax: 09999/123-46")
        _text(page, 320, 262, "E-Mail: hans.beispiel@beispiel-bau.de")
        # body
        _text(page, 60, 300, "Bauvorhaben: Am Bauplatz 7, Neustadt")
        _text(page, 60, 340, f"Pos {pno + 1}  {item}   688,00")
        _text(page, 60, 354, "Glas 3-fach Wärmeschutzglas UG 0,5 mit warmer Kante")
        _text(page, 60, 368, "Hersteller: Türenwerk GmbH & Co. KG")
        if pno == 1:
            _text(page, 60, 700, "Mit freundlichen Grüßen")
            _text(page, 60, 716, "i. A. Hans Beispiel")
            # text nobody can see, but that copy & paste would reveal
            _text(page, 300, 500, "Erika Musterfrau", render_mode=3)
        # footer
        _text(page, 40, 790, "Beispiel Bau GmbH · Hauptstr. 1 · 99999 Beispielstadt · Tel. 09999/123-0", 7)
        _text(page, 40, 800, "IBAN DE89 3704 0044 0532 0130 00 · BIC COBADEFFXXX", 7)
        _text(page, 40, 810, "USt-IdNr. DE 123 456 789 · HRB 1234 · www.beispiel-bau.de", 7)
    first = doc[0]
    first.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(320, 254, 480, 265), "uri": "mailto:hans.beispiel@beispiel-bau.de"})
    first.add_text_annot((500, 500), "Rückruf Erika Musterfrau")
    doc.set_metadata({"author": "hbeispiel", "title": "Beispiel Bau – Hauptstr. 1 – 99999 Beispielstadt"})
    doc.save(path)
    doc.close()
    return path


@pytest.fixture
def quote(tmp_path: Path) -> Path:
    return make_quote(tmp_path / "Angebot 1.pdf")
