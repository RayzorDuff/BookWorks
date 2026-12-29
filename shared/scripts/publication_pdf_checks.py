"""Reject visibly broken Word field references after PDF conversion."""
from __future__ import annotations
from pathlib import Path
from pypdf import PdfReader

BROKEN_FIELDS=("Error: Reference source not found", "Error! Reference source not found",
               "Error! Bookmark not defined")

def verify_pdf_fields(pdf:Path, *, first_pages:int=10)->None:
    reader=PdfReader(str(pdf))
    for index,page in enumerate(reader.pages[:first_pages],start=1):
        text=page.extract_text() or ""
        for phrase in BROKEN_FIELDS:
            if phrase.casefold() in text.casefold():
                raise ValueError(f"Unresolved Word field in {pdf.name} on page {index}: {phrase}")
