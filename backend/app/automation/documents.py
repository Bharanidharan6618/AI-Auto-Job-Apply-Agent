"""Turns approved document text into a PDF that can be attached to a form."""
import textwrap

import pymupdf

PAGE_WIDTH, PAGE_HEIGHT, MARGIN, LINE = 595, 842, 54, 14


def text_to_pdf(text: str) -> bytes:
    """Plain, readable PDF. Built-in fonts only cover Latin-1 characters; others become '?'."""
    safe = text.encode("latin-1", "replace").decode("latin-1")
    lines: list[str] = []
    for raw in safe.splitlines() or [""]:
        lines += textwrap.wrap(raw, width=95) or [""]
    doc = pymupdf.open()
    page, y = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT), MARGIN
    for line in lines:
        if y > PAGE_HEIGHT - MARGIN:
            page, y = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT), MARGIN
        page.insert_text((MARGIN, y), line, fontsize=10.5, fontname="helv")
        y += LINE
    data = doc.tobytes()
    doc.close()
    return data