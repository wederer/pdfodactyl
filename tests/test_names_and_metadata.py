import struct
from pathlib import Path

import pymupdf
import pytest

from pdfodactyl import config, filename, metadata, redact
from pdfodactyl.session import Session
from tests.conftest import make_quote

# -- file names -------------------------------------------------------------------


def test_file_name_loses_names_addresses_and_phones(home):
    terms = filename.terms(config.load_profile(), extra=["Beispiel Bau GmbH", "Beispiel", "Max"])
    assert filename.clean("Angebot_Musterfrau_Musterweg 5", terms) == ("Angebot", ["Musterfrau", "Musterweg 5"])
    assert filename.clean("AngebotMusterfrau (Fenster)", terms)[0] == "Angebot (Fenster)"
    assert filename.clean("Rechnung - Beispiel - 2026", terms)[0] == "Rechnung - 2026"
    assert filename.clean("Rückruf +49 171 2345678", terms)[0] == "Rückruf"
    assert filename.clean("Musterstadt", terms)[0] == "Dokument"


def test_file_name_keeps_what_identifies_no_one(home):
    terms = filename.terms(config.load_profile(), extra=["Max"])
    for stem in ["Angebot-10002345_update", "Fenster_Rechnung 12345", "Maximal-Angebot", "Rechnung 5"]:
        assert filename.clean(stem, terms) == (stem, [])


def test_umlauts_in_any_spelling_and_unicode_form():
    p = config.Profile(addresses=["Mühlweg 7"])
    terms = filename.terms(p)
    decomposed = "Angebot Mühlweg"  # how macOS may store "Mühlweg" in file names
    assert filename.clean(decomposed, terms)[0] == "Angebot"
    assert filename.clean("Angebot Muehlweg", terms)[0] == "Angebot"


def test_review_names_the_copy_without_details(home, tmp_path):
    src = make_quote(tmp_path / "Angebot Musterfrau Beispiel.pdf")
    s = Session([src])
    d = s.docs[0]
    assert d.out.name == "Angebot_geschwärzt.pdf"
    assert d.name_removed

    result = s.apply(0, {}, [], None)
    checks = {c["name"]: c["ok"] for c in result["report"]["checks"]}
    assert checks["The file name gives nothing away"]

    result = s.apply(0, {}, [], None, out_name="Angebot Musterfrau")
    assert result["outName"] == "Angebot Musterfrau.pdf"
    bad = [c for c in result["report"]["checks"] if c["name"] == "The file name gives nothing away"]
    assert bad and not bad[0]["ok"] and "Musterfrau" in bad[0]["detail"]

    with pytest.raises(ValueError):
        s.apply(0, {}, [], None, out_name=src.name)  # never overwrite the original


def test_check_reports_the_file_name(home, tmp_path):
    src = make_quote(tmp_path / "Angebot Musterfrau.pdf")
    findings = redact.audit(src, config.load_profile())
    assert findings[0] == "File name contains 'Musterfrau'"


# -- hidden metadata ----------------------------------------------------------------


def _pdf_with_hidden_metadata(path: Path) -> Path:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), False)
    pix.clear_with(200)
    jpg = pix.tobytes("jpg")
    payload = b"Exif\x00\x00Artist=Erika Musterfrau"
    jpg = jpg[:2] + b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload + jpg[2:]
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Rechnung", fontsize=12)
    page.insert_image(pymupdf.Rect(72, 100, 200, 228), stream=jpg)
    img = page.get_images()[0][0]
    for owner in (img, page.xref):
        mx = doc.get_new_xref()
        doc.update_object(mx, "<< /Type /Metadata /Subtype /XML >>")
        doc.update_stream(mx, b"<x:xmpmeta>Erika Musterfrau</x:xmpmeta>", compress=False)
        doc.xref_set_key(owner, "Metadata", f"{mx} 0 R")
    doc.xref_set_key(page.xref, "PieceInfo", "<< /App << /Private (Erika Musterfrau) >> >>")
    doc.save(path)
    return path


def test_photo_and_object_metadata_are_removed(home, tmp_path):
    src = _pdf_with_hidden_metadata(tmp_path / "scan.pdf")
    with pymupdf.open(src) as doc:
        found = metadata.find(doc)
    assert any("photo metadata" in f for f in found)
    assert any("XMP metadata attached to page 1" == f for f in found)
    assert any("PieceInfo" in f for f in found)

    out = tmp_path / "out.pdf"
    report = redact.redact(src, [], out, config.load_profile())
    assert report.ok, report.to_json()
    assert b"Musterfrau" not in out.read_bytes()
    with pymupdf.open(out) as doc:
        assert metadata.find(doc) == []
        xref = doc[0].get_images()[0][0]
        assert doc.extract_image(xref)["ext"] == "jpeg"  # the picture itself is untouched
    assert metadata.strip_jpeg(b"not a jpeg") == b"not a jpeg"
