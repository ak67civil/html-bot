"""Stamps the bot's brand onto an existing PDF: a faint diagonal watermark plus a footer line
on every page, in the same style as the PDFs this bot already builds (see pdfbuilder.py)."""
from __future__ import annotations

import io
from typing import Dict, Tuple

from pypdf import PdfReader, PdfWriter
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas

from pdfbuilder import PRIMARY, draw_brand, register_fonts

MAX_PAGES = 400


class PdfStampError(Exception):
    """A problem the user can understand (the message is shown to them as it is)."""


def _overlay_bytes(width: float, height: float, brand: str) -> bytes:
    """One page-sized PDF holding just the watermark and footer, to be merged onto a real page."""
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(width, height))

    c.saveState()
    c.translate(width / 2, height / 2)
    c.rotate(35)
    cols = int(width / 110) + 6
    rows = int(height / 90) + 6
    for row in range(-rows, rows):
        for col in range(-cols, cols):
            offset = (row % 2) * 120
            draw_brand(c, col * 240 + offset, row * 90, brand, 17, anchor="center", alpha=0.08)
    c.restoreState()

    margin = 14 * mm
    if width > 2 * margin and height > 2 * margin:
        c.saveState()
        c.setStrokeColor(PRIMARY, alpha=0.35)
        c.setLineWidth(0.5)
        c.line(margin, margin, width - margin, margin)
        draw_brand(c, width / 2, margin - 9, brand, 9, anchor="center")
        c.restoreState()

    c.save()
    buf.seek(0)
    return buf.getvalue()


def stamp_pdf(input_path: str, output_path: str, brand: str) -> int:
    """Stamp every page of input_path with `brand` and write the result to output_path.

    Returns the number of pages stamped. Raises PdfStampError for anything the user needs to fix
    (not a real PDF, password-protected, no pages, too many pages).
    """
    register_fonts()
    try:
        reader = PdfReader(input_path)
    except Exception as exc:
        raise PdfStampError("That file is not a valid PDF, or it is damaged.") from exc

    if reader.is_encrypted:
        try:
            opened = reader.decrypt("") != 0
        except Exception:
            opened = False
        if not opened:
            raise PdfStampError("This PDF is password protected. Remove the password and send it again.")

    page_count = len(reader.pages)
    if page_count == 0:
        raise PdfStampError("This PDF has no pages.")
    if page_count > MAX_PAGES:
        raise PdfStampError(f"This PDF has {page_count} pages. The limit is {MAX_PAGES} pages at a time.")

    writer = PdfWriter()
    overlay_cache: Dict[Tuple[float, float], PdfReader] = {}
    for page in reader.pages:
        box = page.mediabox
        width, height = float(box.width), float(box.height)
        key = (round(width, 1), round(height, 1))
        overlay_reader = overlay_cache.get(key)
        if overlay_reader is None:
            overlay_reader = PdfReader(io.BytesIO(_overlay_bytes(width, height, brand)))
            overlay_cache[key] = overlay_reader
        page.merge_page(overlay_reader.pages[0])
        writer.add_page(page)

    with open(output_path, "wb") as fh:
        writer.write(fh)
    return page_count
