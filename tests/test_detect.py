from pathlib import Path

import pymupdf

from pdfodactyl import config, detect
from pdfodactyl.detect import iban_valid
from pdfodactyl.textindex import fold, phone_digits, tokens


def texts(analysis, category=None, page=None):
    return [
        c.text
        for c in analysis.candidates
        if (category is None or c.category == category) and (page is None or c.page == page)
    ]


def test_folding_and_phone_normalisation():
    assert fold("Mühlweg STRASSE") == fold("Muehlweg straße")
    assert tokens("D-12345 Neumünster") == ["d", "12345", "neumuenster"]
    assert phone_digits("+49 (0)171-234 56 78") == phone_digits("0171 2345678") == "01712345678"


def test_iban_checksum():
    assert iban_valid("DE89 3704 0044 0532 0130 00")
    assert not iban_valid("DE00 3704 0044 0532 0130 00")


def test_profile_is_found_in_any_spelling(home, quote):
    a = detect.analyse(quote, config.load_profile(), [])
    you = " | ".join(texts(a, "you", 0))
    assert "Erika Musterfrau" in you
    assert "Musterweg 5" in you
    assert "12345 Musterstadt" in you
    assert "+49 171 2345678" in you  # profile says "0171 2345678"


def test_contact_and_bank_data(home, quote):
    a = detect.analyse(quote, config.load_profile(), [])
    found = " | ".join(t for c in a.candidates for t in [c.label + ":" + c.text])
    assert "IBAN:DE89 3704 0044 0532 0130 00" in found
    assert "BIC:COBADEFFXXX" in found
    assert "VAT ID:DE 123 456 789" in found
    assert "09999/123-45" in found
    assert "Company register:HRB 1234" in found
    assert a.identifiers.vat_ids == {"DE123456789"}
    assert "beispiel-bau.de" in a.identifiers.domains


def test_people_after_labels(home, quote):
    a = detect.analyse(quote, config.load_profile(), [])
    people = texts(a, "person")
    assert "Hans Beispiel" in people
    assert any(c.page == 1 and c.text == "Hans Beispiel" and c.rects[0][1] > 690 for c in a.candidates)
    site = [c.text for c in a.candidates if c.label == "Building site"]
    assert site and "Am Bauplatz 7" in site[0]


def test_supplier_name_and_metadata(home, quote):
    a = detect.analyse(quote, config.load_profile(), [])
    assert a.supplier_guess == "Beispiel Bau GmbH"
    supplier = " | ".join(texts(a, "supplier"))
    assert "BEISPIEL BAU GMBH" in supplier


def test_manufacturers_and_u_values_are_not_suppliers(home, quote):
    a = detect.analyse(quote, config.load_profile(), [])
    flagged = " ".join(texts(a)).lower()
    assert "tuerenwerk" not in flagged
    assert "glas 3-fach" not in flagged


def test_layout_areas_for_a_new_supplier(home, quote):
    a = detect.analyse(quote, config.load_profile(), [])
    labels = {(c.page, c.label) for c in a.candidates if c.category == "layout"}
    assert (0, "Letterhead") in labels and (1, "Letterhead") in labels
    assert (0, "Footer") in labels and (1, "Footer") in labels
    assert (0, "Address block") in labels
    assert (0, "Contact block") in labels
    logo = pymupdf.Rect(400, 25, 580, 80)
    assert any(pymupdf.Rect(c.rects[0]).contains(logo) for c in a.candidates if c.label == "Letterhead" and c.page == 0)


def test_keep_list_switches_findings_off(home, quote):
    (home / "profile.toml").write_text(
        (home / "profile.toml").read_text().replace("keep = []", 'keep = ["Hans Beispiel"]'), encoding="utf-8"
    )
    a = detect.analyse(quote, config.load_profile(), [])
    hans = [c for c in a.candidates if c.text == "Hans Beispiel"]
    assert hans and not any(c.enabled for c in hans)


def test_without_profile_still_finds_patterns(tmp_path, monkeypatch, quote):
    monkeypatch.setenv("PDFODACTYL_HOME", str(tmp_path / "empty"))
    prof = config.load_profile()
    assert prof.empty
    a = detect.analyse(quote, prof, [])
    assert any(c.label == "IBAN" for c in a.candidates)
    assert any(c.label == "Address block" for c in a.candidates)
