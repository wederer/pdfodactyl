# pdfodactyl

Black out personal and supplier details in PDF quotes and invoices before you
share them, so that only the items and prices remain.

- **Really removes** what is under each box (text, image pixels and drawings),
  instead of drawing a black rectangle on top.
- **Cleans the file**: document properties, XMP metadata (also when attached to
  single pages or images), program data, photo metadata in images (EXIF, IPTC),
  comments, links, attachments, form data and invisible text are removed too.
- **Cleans the file name**: names, addresses and phone numbers in the original's
  file name are left out of the copy's name (`Angebot_Mustermann.pdf` becomes
  `Angebot_geschwärzt.pdf`).
- **Checks the result**: after saving, it reads the new file again and confirms
  that nothing under the boxes, none of your details, no metadata and nothing
  in the file name gives anyone away.
- **Learns each supplier**: the first document from a supplier is reviewed in
  your browser; the next one opens with the same areas already marked.
- Runs only on your computer. The review page is served on `127.0.0.1`.

## Install

Needs Python 3.11 or newer. [tesseract](https://github.com/tesseract-ocr/tesseract)
is optional but recommended (`brew install tesseract tesseract-lang`): it reads
scanned pages and text printed in fonts that can't be searched.

```bash
cd ~/projects/pdfodactyl
python3 -m venv .venv
.venv/bin/pip install -e .
ln -s "$PWD/.venv/bin/pdfodactyl" /opt/homebrew/bin/pdfodactyl   # optional: use it from anywhere
```

## Set up once

```bash
pdfodactyl init
```

This creates `~/.config/pdfodactyl/profile.toml`. Fill in your names, addresses
(one entry per printed line, plus the building site), phone numbers, e-mail and
IBAN. Everything listed there is blacked out wherever it appears, in any
spelling: `Muehlweg` finds `Mühlweg`, `0171 2345678` finds
`+49 (0)171-234 56 78`.

## Use

```bash
pdfodactyl Angebot.pdf                  # review one or more files in the browser
pdfodactyl batch ~/Downloads/Angebote   # known suppliers automatically, the rest in the browser
pdfodactyl check Angebot_geschwärzt.pdf # list anything that could still identify someone
pdfodactyl suppliers                    # show the suppliers remembered so far
```

On the review page:

1. Every proposed area is outlined in a colour that says why it was found:
   your details, people, supplier name, contact and bank data, or layout areas
   (letterhead, address block, contact block, footer).
2. Click a box to switch it off or on. Drag on a page to add your own box. A box
   you add can be repeated on every page.
3. **Show result** previews the pages as they will look.
4. **Schwärzen** writes `<name>_geschwärzt.pdf` next to the original (the
   original is never changed), then shows the checks. The name above the button
   can be changed; it says which names or addresses were left out of it. With "Remember this
   supplier" ticked, your choices are saved for the next document.

## Right-click in Finder (macOS)

Three Quick Actions put pdfodactyl in Finder's right-click menu under
**Quick Actions** (Schnellaktionen), for PDFs and folders:

| Action | Does |
| --- | --- |
| **Schwärzen** | opens the review page for the selected PDFs |
| **Schwärzen (bekannte Lieferanten)** | blacks out documents from known suppliers right away, opens the rest on the review page, then shows a summary |
| **Auf persönliche Daten prüfen** | runs `pdfodactyl check` and shows the result (long reports open in TextEdit) |

```bash
python3 macos/make_quick_actions.py --install
```

This builds them in `macos/Schnellaktionen/` with the full path to this
checkout's `.venv/bin/pdfodactyl` and copies them to `~/Library/Services/`.
Run it again after moving the project folder. If the actions don't appear,
check System Settings > General > Login Items & Extensions > Finder, or log out
and back in. The first time, macOS may ask whether the action may access files
in Downloads or Google Drive. Output is logged to `~/Library/Logs/pdfodactyl.log`.

The review page ends its command when you click **Finish** or close the tab.

## How it decides what to black out

| Source | Examples |
| --- | --- |
| Your profile | your names, addresses, phone numbers, IBAN |
| Patterns | e-mail, website, phone and fax, IBAN (checksum verified), BIC, VAT ID, tax number, company register |
| Labels | the value after `Verkäufer:`, `Ansprechpartner:`, `i. A.`, `BV:`, `Bauvorhaben:`, `Lieferadresse:` |
| Supplier name | names with a legal form (GmbH, KG, …) in the letterhead or footer, website names, and names hidden in the file properties, searched in the whole document |
| Layout (new suppliers) | letterhead and logo, the DIN 5008 address window, a stack of contact lines, the footer |
| Supplier file (known suppliers) | the areas and texts you chose last time |

Company names in item descriptions (such as a door manufacturer) are left alone.
Document numbers, dates and customer numbers are kept; to black out your
customer number, add it to `other` in your profile.

## Where your settings live

```
~/.config/pdfodactyl/
  profile.toml          your own details
  suppliers/*.toml      one file per supplier: how it is recognised (VAT ID,
                        IBAN, e-mail domain), its areas, texts to always
                        black out and texts to keep
```

Both are plain text and can be edited by hand. Set `PDFODACTYL_HOME` to use
another folder. Supplier files never contain your own details.

## Good to know

- Some programs print text in fonts without a text mapping: it looks normal but
  can't be searched, so a name printed that way slips past text search. These
  areas are read with OCR. If something has to be blacked out there, that page
  is turned into an image first (its text is no longer selectable), because
  such fonts can't be cut word by word.
- Scanned pages are read with OCR too. Without tesseract they are flagged, and
  you mark the areas by hand.
- Password-protected PDFs have to be saved without the password first.

## Development

```bash
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
```

The tests build their own made-up documents; real documents never go into the
repository (`samples/` and `*.pdf` are ignored).

## License

[GNU Affero General Public License v3.0 or later](LICENSE). pdfodactyl uses
[PyMuPDF](https://pymupdf.readthedocs.io), which is licensed under the AGPL as
well.
