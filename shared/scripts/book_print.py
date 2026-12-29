"""PDF utilities for composed books and private print proofs. Coordinates in points."""
from datetime import date
from hashlib import sha256
from pathlib import Path
import math

import yaml

from pdf_backend import Drawing, text_length

INK = (.07, .18, .21)
GOLD = (.78, .47, .16)
PAPER = (.98, .965, .92)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def write_record(path, record):
    path.write_text(yaml.safe_dump(record, sort_keys=False, allow_unicode=True))


def load(path):
    return yaml.safe_load(Path(path).read_text())


def sheet(doc):
    return doc.new_page(width=612, height=792)


def text(page, x, y, value, size=11, font="helv", color=INK, width=None, right=False):
    if width:
        size = min(size, width / text_length(value, 1, font))
    if right:
        x -= text_length(value, size, font)
    page.text(x, y, value, size, font, color)


def para(page, x, y, value, width=440, size=14, font="tiro", color=INK):
    line = ""
    for word in value.split():
        candidate = (line+" "+word).strip()
        if line and text_length(candidate, size, font) > width:
            text(page, x, y, line, size, font, color)
            line = word
            y += size*1.36
        else:
            line = candidate
    text(page, x, y, line, size, font, color)
    return y + size*1.36


def contours(page, x, y, width, height, color, phase=0):
    """Decorative contour lines. No geographic data."""
    for i in range(26):
        line = []
        for j in range(161):
            u, v = j/160, i/25
            wave = .11*math.sin(7*u+v*2+phase) + .055*math.cos(14*u-4*v+phase)
            line.append((x+width*u, y+height*(.18+.64*v+wave)))
        page.polyline(line, color=color, width=1.35 if i % 5 == 0 else .48)


def identity(page, title, author, label, edition, version, built):
    text(page, 72, 110, edition.upper(), 11, "hebo")
    page.line((72, 129), (540, 129), color=GOLD, width=1.6)
    end = para(page, 72, 215, title, 452, 40, "tiro")
    text(page, 72, end+18, label, 17, "tiit")
    contours(page, 72, 375, 468, 160, INK)
    text(page, 72, 635, author, 20, "tiro")
    text(page, 72, 673, "Version "+version+"     /     "+built, 10)


def artifact(slug, profile, path, receipt, version):
    data = load(receipt)
    entry, = [e for e in data["artifacts"] if e["format"] == "pdf"]
    if (data["publication_id"] != slug or data["publication_version"] != version or
            entry["profile"] != profile or entry["publication_version"] != version or
            entry["filename"] != path.name or entry["sha256"] != digest(path) or
            entry["size_bytes"] != path.stat().st_size):
        raise ValueError(f"Wrong publication, profile or artifact in {receipt}")
    return entry
