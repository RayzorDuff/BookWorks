"""Build and verify a named set of private editions declared by the collection."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import subprocess

import yaml
from pypdf import PdfReader

from engine_context import enter_collection

CONFIGS = "print/editions-*.yml"


def editions(name):
    """Editions of one release set, gathered from every catalog in this collection."""
    found = []
    for path in sorted(Path().glob(CONFIGS)):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if data["set"] == name:
            found += data["editions"]
    return found


def paths(edition):
    slug, profile = edition["slug"], edition.get("profile", "")
    folder = Path("publications") / slug / "output"
    suffix = "-" + profile if profile else ""
    return (folder / (edition.get("basename", slug) + ".pdf"),
            folder / (slug + suffix + "-build-receipt.yml"))


def verify(edition):
    slug, profile, version = edition["slug"], edition.get("profile", ""), edition["version"]
    pdf, receipt = paths(edition)
    info = yaml.safe_load(receipt.read_text())
    artifact, = [a for a in info["artifacts"] if a["format"] == "pdf"]
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    size = pdf.stat().st_size
    expected = (pdf.name, profile or "default", version, size, digest, info["build_date"])
    actual = tuple(artifact[k] for k in ("filename", "profile", "publication_version",
                                        "size_bytes", "sha256", "build_date"))
    if (actual != expected or info["publication_id"] != slug
            or info["publication_version"] != version or not size):
        raise ValueError(f"Receipt mismatch for {pdf}")
    reader = PdfReader(pdf)
    if not reader.pages or any(abs(float(p.mediabox.width) - 612) > 1 or
                               abs(float(p.mediabox.height) - 792) > 1 for p in reader.pages):
        raise ValueError(f"Expected nonempty US Letter PDF: {pdf}")
    return dict(filename=pdf.name, version=version, pages=len(reader.pages), bytes=size,
                sha256=digest, audience=edition["audience"], color=edition.get("color", "color"),
                backend=info.get("pdf_backend", "unspecified"), review=edition["review"])


def main():
    enter_collection()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", required=True, help="release set name")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--make", default="make")
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    selected = editions(args.set)
    if not selected:
        raise SystemExit(f"This collection declares no editions in set {args.set}")
    if args.build:
        # Profiles of one book share materialized assets. Serialize those builds.
        def build_book(slug):
            for edition in selected:
                if edition["slug"] == slug:
                    subprocess.run([args.make, "build-book", "BOOK=publications/" + slug,
                                    "BUILD_PROFILE=" + edition.get("profile", ""), "STYLE_OVERRIDE="], check=True)

        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            list(pool.map(build_book, dict.fromkeys(e["slug"] for e in selected)))
    rows = [verify(edition) for edition in selected]
    if len({row["filename"] for row in rows}) != len(selected):
        raise ValueError("Expected a distinct PDF for every edition")
    for row in rows:
        print(f"{row['filename']} v{row['version']} {row['pages']} pages")


if __name__ == "__main__":
    main()
