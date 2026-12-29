#!/usr/bin/env python3
"""Composite, paperback cover and print packaging on invented component books.

Components are drawn here, so the example needs no document renderer:
    python examples/print-collection/run.py [output-directory]
"""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import yaml
from pypdf import PdfWriter

ENGINE = Path(__file__).resolve().parents[2]
SCRIPTS = ENGINE / "shared" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from book_print import digest, sheet, text, write_record  # noqa: E402
from pdf_backend import Drawing, add_link, save, set_outline  # noqa: E402

PAGES, SECTIONS = 34, (("Observations", 3), ("Records", 11))


def component(folder):
    """A canonical PDF with contents links and numbered footers, plus its receipt."""
    book = yaml.safe_load((folder / "book.yml").read_text())
    drawing = Drawing()
    for number in range(PAGES):
        page = sheet(drawing)
        text(page, 72, 100, book["title"] + ", Example season, version " + book["version"])
        if number == 1:
            for row, (title, _) in enumerate(SECTIONS):
                text(page, 72, 160 + row * 24, title)
        text(page, 72, 742, "Built synthetic", 8)
        if number:
            text(page, 540, 742, str(number), 9, right=True)
    writer = PdfWriter(clone_from=drawing.reader())
    for row, (_, target) in enumerate(SECTIONS):
        add_link(writer, 1, (72, 148 + row * 24, 300, 164 + row * 24), target - 1)
    set_outline(writer, [[1, title, target] for title, target in SECTIONS])
    path = folder / "output" / (folder.name + ".pdf")
    save(writer, path)
    entry = dict(format="pdf", profile="default", publication_version=book["version"],
                 filename=path.name, sha256=digest(path), size_bytes=path.stat().st_size)
    write_record(folder / "output" / (folder.name + "-build-receipt.yml"),
                 dict(publication_id=folder.name, publication_version=book["version"], artifacts=[entry]))


def main(out):
    collection = out / "collection"
    shutil.copytree(Path(__file__).resolve().parent, collection,
                    ignore=shutil.ignore_patterns("output", "build", "__pycache__"))
    for folder in sorted((collection / "publications").iterdir()):
        component(folder)

    def run(script, *args):
        subprocess.run([sys.executable, str(SCRIPTS / script), *args], cwd=collection, check=True)

    run("build_composite.py", "--profile", "both", "--reuse-verified")
    run("print_production.py", "--output", "build/print")
    run("print_production.py", "--check", "build/print")
    return collection


if __name__ == "__main__":
    if len(sys.argv) > 1:
        main(Path(sys.argv[1]).resolve())
    else:
        with tempfile.TemporaryDirectory() as temporary:
            main(Path(temporary))
