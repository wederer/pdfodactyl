import shutil
import unicodedata
from pathlib import Path

import pymupdf
import pytest

from pdfodactyl import cli, config, detect, ocr, redact
from pdfodactyl.session import Session


def all_text(path: Path) -> str:
    with pymupdf.open(path) as doc:
        return "\n".join(p.get_text() for p in doc)


def boxes_for(analysis):
    return [redact.Box(c.page, r, c.text) for c in analysis.candidates if c.enabled for r in c.rects]


def test_redaction_removes_text_metadata_links_and_hidden_text(home, quote, tmp_path):
    prof = config.load_profile()
    a = detect.analyse(quote, prof, [])
    out = tmp_path / "out.pdf"
    report = redact.redact(quote, boxes_for(a), out, prof)
    assert report.ok, report.to_json()

    text = all_text(out)
    for secret in ["Musterfrau", "Musterweg", "2345678", "Beispiel", "DE89", "COBADEFF", "beispiel-bau"]:
        assert secret not in text
    assert "Fenster 980 x 1285 mm" in text  # the offer itself stays
    assert "Türenwerk" in text

    with pymupdf.open(out) as doc:
        assert not any(v for k, v in doc.metadata.items() if k not in ("format", "encryption"))
        assert not doc.xref_xml_metadata()
        for page in doc:
            assert not page.get_links()
            assert not list(page.annots())
    with pymupdf.open(quote) as doc:
        assert doc.metadata["author"] == "hbeispiel"  # the original is untouched


def test_check_fails_when_your_details_remain(home, quote, tmp_path):
    prof = config.load_profile()
    footer_only = [redact.Box(0, (30, 780, 570, 815))]
    report = redact.redact(quote, footer_only, tmp_path / "out.pdf", prof)
    failed = {c.name for c in report.checks if not c.ok}
    assert failed == {"Your details appear nowhere"}


def test_warns_when_blacked_out_text_is_still_readable_elsewhere(home, quote, tmp_path):
    prof = config.load_profile()
    box = redact.Box(0, (318, 212, 460, 224))  # "Verkäufer: Hans Beispiel" on page 1 only
    report = redact.redact(quote, [box], tmp_path / "out.pdf", prof)
    assert any("Hans Beispiel" in w and "page 2" in w for w in report.warnings)


def test_audit_lists_what_identifies_someone(home, quote):
    findings = "\n".join(redact.audit(quote, config.load_profile()))
    assert "author = 'hbeispiel'" in findings
    assert "mailto:hans.beispiel@beispiel-bau.de" in findings
    assert "invisible text" in findings
    assert "Erika Musterfrau" in findings


def test_output_names_and_skipping_outputs(tmp_path):
    src = tmp_path / "Rechnung 1.pdf"
    assert redact.output_path(src).name == "Rechnung 1_geschwärzt.pdf"
    shutil.copy(Path(__file__), src)
    nfd = unicodedata.normalize("NFD", "Rechnung 1_geschwärzt.pdf")
    shutil.copy(Path(__file__), tmp_path / nfd)
    assert [p.name for p in cli.collect([str(tmp_path)])] == ["Rechnung 1.pdf"]


def test_session_apply_learns_the_supplier(home, quote, tmp_path):
    from tests.conftest import make_quote

    s = Session([quote], tmp_path / "out")
    d = s.docs[0]
    assert d.analysis.supplier is None
    footer = next(c for c in d.analysis.candidates if c.label == "Footer" and c.page == 0)
    hans = [c for c in d.analysis.candidates if c.text == "Hans Beispiel"]
    enabled = {c.id: True for c in d.analysis.candidates}
    for c in hans:
        enabled[c.id] = False  # you decide to keep the salesperson's name
    result = s.apply(0, enabled, [{"page": 0, "rect": [60, 330, 300, 345], "allPages": False}], {"enabled": True, "name": "Beispiel Bau"})
    assert result["report"]["output"].endswith("Angebot 1_geschwärzt.pdf")
    saved = config.load_suppliers()
    assert [x.name for x in saved] == ["Beispiel Bau"]
    sup = saved[0]
    assert "DE123456789" in sup.match.vat_ids
    assert any(z.label == "Footer" and z.pages == "all" for z in sup.zones)
    assert any(z.label == "Address block" for z in sup.zones)
    assert "Hans Beispiel" in sup.keep
    assert not any("Musterfrau" in t or "Musterweg" in t for t in sup.always + sup.keep)  # your data never lands there
    assert footer.rects

    # the next document from this supplier is recognised and starts from the remembered choices
    assert any("Fenster 980 x 1285 mm" in t for t in sup.always)  # the text under your own box
    second = make_quote(tmp_path / "Angebot 2.pdf", customer_line="Musterweg 5a")
    a2 = detect.analyse(second, config.load_profile(), config.load_suppliers())
    assert a2.supplier is not None and a2.supplier.name == "Beispiel Bau"
    assert any(c.source == "template-zone" and c.label == "Footer" for c in a2.candidates)
    assert all(not c.enabled for c in a2.candidates if c.text == "Hans Beispiel")
    assert any(c.source == "template-text" and "Fenster 980" in c.text for c in a2.candidates)


def test_supplier_file_round_trip(home):
    sup = config.Supplier(
        name='Fenster "Müller"',
        slug="fenster-mueller",
        match=config.Identifiers(vat_ids={"DE123456789"}, domains={"mueller.de"}),
        zones=[config.Zone("Footer", "all", [1, 2, 3, 4]), config.Zone("Logo", [2, 3], [5, 6, 7, 8])],
        always=["Müller", "Hans Müller"],
        keep=["Kundennummer"],
    )
    path = config.save_supplier(sup)
    back = config.load_suppliers()[0]
    assert path.name == "fenster-mueller.toml"
    assert back.name == sup.name and back.match.vat_ids == {"DE123456789"}
    assert [(z.label, z.pages, z.rect) for z in back.zones] == [("Footer", "all", [1, 2, 3, 4]), ("Logo", [2, 3], [5, 6, 7, 8])]
    assert sorted(back.always) == ["Hans Müller", "Müller"]


@pytest.mark.skipif(ocr.tesseract() is None, reason="tesseract not installed")
def test_scanned_page_is_read_with_ocr_and_blanked(home, tmp_path):
    # a "scan": a page that is only a picture of text
    text_doc = pymupdf.open()
    page = text_doc.new_page(width=595, height=842)
    page.insert_text((80, 120), "Erika Musterfrau", fontsize=20, fontname="helv")
    page.insert_text((80, 160), "Fenster 980 x 1285 mm", fontsize=20, fontname="helv")
    pix = page.get_pixmap(dpi=200)
    scan = pymupdf.open()
    scan.new_page(width=595, height=842).insert_image(pymupdf.Rect(0, 0, 595, 842), pixmap=pix)
    src = tmp_path / "scan.pdf"
    scan.save(src)

    prof = config.load_profile()
    a = detect.analyse(src, prof, [])
    names = [c for c in a.candidates if c.category == "you"]
    assert names, "OCR should find the name on the scanned page"
    report = redact.redact(src, boxes_for(a), tmp_path / "out.pdf", prof)
    assert report.ok, report.to_json()
