"""Metadata hidden inside a PDF, beyond the document properties.

Besides the document properties (author, title) and the document's XMP
packet, a PDF can carry:
  - XMP metadata attached to single pages or images (/Metadata)
  - private data of the program that made it (/PieceInfo), e.g. Illustrator
  - photo metadata inside embedded JPEG images: EXIF (camera, GPS position,
    owner name), XMP, IPTC (Photoshop) and comments
"""

from __future__ import annotations

import pymupdf

OBJECT_KEYS = ("Metadata", "PieceInfo")

# JPEG segments that carry metadata. Kept: APP0 (JFIF), APP2 (colour profile),
# APP14 (Adobe colour transform, needed to decode the picture correctly).
_JPEG_DROP = {0xE1, 0xED, 0xEF, 0xFE} | set(range(0xE3, 0xED))


def _jpeg_segments(data: bytes):
    """(marker, start, end) of each header segment before the image data, or None if not a JPEG."""
    if not data.startswith(b"\xff\xd8"):
        return None
    out, i, n = [], 2, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker in (0xDA, 0xD9):  # start of scan / end of image: header is over
            return out
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            i += 2
            continue
        end = i + 2 + int.from_bytes(data[i + 2 : i + 4], "big")
        out.append((marker, i, end))
        i = end
    return out


def jpeg_metadata(data: bytes) -> list[str]:
    names = {0xE1: "EXIF/XMP", 0xED: "IPTC", 0xFE: "comment"}
    segs = _jpeg_segments(data) or []
    return sorted({names.get(m, f"APP{m - 0xE0}") for m, _, _ in segs if m in _JPEG_DROP})


def strip_jpeg(data: bytes) -> bytes:
    segs = _jpeg_segments(data)
    if not segs or not any(m in _JPEG_DROP for m, _, _ in segs):
        return data
    out = bytearray(b"\xff\xd8")
    pos = 2
    for marker, start, end in segs:
        out += data[pos:start]  # fill bytes between segments, if any
        if marker not in _JPEG_DROP:
            out += data[start:end]
        pos = end
    out += data[pos:]
    return bytes(out)


def _is_jpeg(doc: pymupdf.Document, xref: int) -> bool:
    kind, value = doc.xref_get_key(xref, "Filter")
    return kind == "name" and value == "/DCTDecode"


def strip(doc: pymupdf.Document) -> None:
    """Remove page/image XMP, program data and photo metadata from every object."""
    for xref in range(1, doc.xref_length()):
        try:
            keys = doc.xref_get_keys(xref)
        except Exception:
            continue
        for key in OBJECT_KEYS:
            if key in keys:
                doc.xref_set_key(xref, key, "null")
        if doc.xref_is_stream(xref) and _is_jpeg(doc, xref):
            raw = doc.xref_stream_raw(xref)
            cleaned = strip_jpeg(raw)
            if cleaned != raw:
                parms = doc.xref_get_key(xref, "DecodeParms")
                doc.update_stream(xref, cleaned, compress=False)  # this drops /Filter ...
                doc.xref_set_key(xref, "Filter", "/DCTDecode")  # ... so put it back
                if parms[0] != "null":
                    doc.xref_set_key(xref, "DecodeParms", parms[1])


def find(doc: pymupdf.Document) -> list[str]:
    """Describe the hidden metadata still present. Empty when the file is clean."""
    found = []
    page_of = {page.xref: page.number + 1 for page in doc}
    image_page: dict[int, int] = {}
    for page in doc:
        for img in page.get_images(full=True):
            image_page.setdefault(img[0], page.number + 1)
    for xref in range(1, doc.xref_length()):
        try:
            keys = doc.xref_get_keys(xref)
        except Exception:
            continue
        where = (
            f"page {page_of[xref]}"
            if xref in page_of
            else f"an image on page {image_page[xref]}"
            if xref in image_page
            else f"object {xref}"
        )
        if "Metadata" in keys and doc.xref_get_key(xref, "Metadata")[0] != "null" and xref != doc.pdf_catalog():
            found.append(f"XMP metadata attached to {where}")
        if "PieceInfo" in keys and doc.xref_get_key(xref, "PieceInfo")[0] != "null":
            found.append(f"program data (PieceInfo) in {where}")
        if doc.xref_is_stream(xref) and _is_jpeg(doc, xref):
            kinds = jpeg_metadata(doc.xref_stream_raw(xref) or b"")
            if kinds:
                found.append(f"photo metadata ({', '.join(kinds)}) in {where}")
    return found
