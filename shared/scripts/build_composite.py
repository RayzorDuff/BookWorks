"""Build an audience-specific atlas from receipt-checked canonical PDF bodies."""
import argparse
from datetime import date
from pathlib import Path
import subprocess

from pypdf import PdfReader, PdfWriter

from book_print import (INK, GOLD, artifact, contours, digest, identity, load,
                        para, sheet, text, write_record)
from pdf_backend import (Drawing, add_link, as_bytes, images, outline as read_outline, page_texts,
                         remove_footer_text, save, set_outline, text_in)
import pypdfium2 as pdfium
from publication_profiles import resolve_profile
from engine_context import enter_collection, require_within

ROMAN = ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X")


def catalogs():
    """Composite manifests declared by this collection, keyed by slug."""
    return {path.parent.name: path for path in sorted(Path("composites").glob("*/book.yml"))}


def plan(book, profile):
    config = book["profiles"][profile]
    required = config["component_profiles"]
    if len(required) != len(book["parts"]) or not 0 < len(required) <= len(ROMAN):
        raise ValueError("Unexpected component selection")
    # A restricted edition may only be assembled from the same restricted profile.
    if config.get("privacy") == "restricted" and (
            not config.get("human_review_required") or any(name != profile for name in required)):
        raise ValueError("Missing audience review boundary")
    return list(zip(book["parts"], required))


def component(part, profile, rebuild=False, checks=None, cfg=None):
    slug = part["slug"]
    folder = Path("publications") / slug
    require_within(folder, Path("publications"))
    name = None if profile == "default" else profile
    effective = resolve_profile(load(folder/"book.yml"), name)
    checks, cfg = checks or {}, cfg or {}
    if cfg.get("privacy") == "restricted":
        review = effective["audience_review"]
        if (effective["privacy"] != "restricted" or effective["audience"] != cfg["audience"]
                or not review["human_review_required"] or not (folder/review["review_file"]).is_file()
                or review["reviewed_chapters"] != effective["chapters"]
                or set(review["allowed_generated_content"]) != set(effective["generated_content"])
                or effective["output_basename"] != slug + "-" + profile):
            raise ValueError("Component failed its audience checks")
    if rebuild:
        subprocess.run(["make", "build-book", f"BOOK={folder}", "BUILD_PROFILE="+(name or ""),
                        "STYLE_OVERRIDE="], check=True)
    path = folder / "output" / (effective["output_basename"]+".pdf")
    require_within(path, folder)
    receipt = path.with_name(slug+("-"+name if name else "")+"-build-receipt.yml")
    entry = artifact(slug, profile, path, receipt, effective["version"])
    reader = PdfReader(path)
    outline = read_outline(reader)
    if not outline or outline[0][2] < 2:
        raise ValueError(f"Missing section outline: {path}")
    first = outline[0][2]
    body = "\n".join(page_texts(path)[first-1:])
    required = checks.get("required_text", []) + [effective["version"]]
    forbidden = cfg.get("forbidden_text", []) + ["Generated content unavailable"]
    if (any(value not in body for value in required) or
            any(value.lower() in body.lower() for value in forbidden)):
        raise ValueError(f"Component history or audience check failed: {path}")
    if sum(any(True for _ in images(page)) for page in reader.pages) < part.get("min_image_pages", 0):
        raise ValueError(f"Missing mapped pages: {path}")
    return dict(slug=slug, profile=profile, version=effective["version"], title=effective["title"],
                filename=path.name, sha256=entry["sha256"], receipt_sha256=digest(receipt),
                first_page=first, outline=outline, summary=part["summary"])


def destination(book, profile):
    path = Path("build") / "composites" / book["slug"] / (book["slug"]+"-"+profile+".pdf")
    require_within(path, Path("build") / "composites")
    return path


def build(book, profile, rebuild=False):
    cfg = book["profiles"][profile]
    parts = [component(p, name, rebuild, book, cfg) for p, name in plan(book, profile)]
    path = destination(book, profile)
    drawn = Drawing()
    day = date.today().isoformat()
    identity(sheet(drawn), book["title"], book["author"], cfg["label"], book["edition"], cfg["version"], day)
    page = sheet(drawn)
    text(page, 72, 114, "Edition history", 30, "tiro")
    text(page, 72, 165, book["edition"]+"    /    Version "+cfg["version"], 14, "hebo")
    para(page, 72, 199, book["history"])
    for i, part in enumerate(parts):
        y = 338+i*86
        text(page, 72, y, "PART "+ROMAN[i], 10, "hebo", GOLD)
        text(page, 72, y+24, part["title"], 14, "tiro", width=390)
        text(page, 540, y+24, "v"+part["version"], right=True)
    para(page, 72, 624, cfg["preface"])
    # Allocate the contents before the bodies. Every row links to a physical page.
    rows = []
    for i, part in enumerate(parts):
        rows.append((i, 0, part["title"], None))
        rows.extend((i, level, title, start) for level, title, start in part["outline"] if level <= 2)
    per_page = cfg.get("contents_per_page", 27)
    contents = [sheet(drawn) for _ in rows[::per_page]]
    bodies, total = [], 2+len(contents)
    outlined = [[1, "Edition history", 2], [1, "Contents", 3]]
    for i, part in enumerate(parts):
        source = Path("publications") / part["slug"] / "output" / part["filename"]
        if digest(source) != part["sha256"]:
            raise ValueError("Component changed during assembly")
        body = PdfReader(source)
        bodies.append(body)
        page = sheet(drawn)
        total += 1
        part["start"] = total
        total += len(body.pages)-part["first_page"]+1
        outlined.append([1, "Part "+ROMAN[i]+" — "+part["title"], part["start"]])
        text(page, 72, 135, "PART "+ROMAN[i], 14, "hebo", GOLD)
        para(page, 72, 211, part["title"], 463, 34)
        contours(page, 72, 354, 468, 128, INK, i)
        text(page, 72, 542, cfg["label"]+"    /    v"+part["version"], 12, "hebo")
        para(page, 72, 588, part["summary"])
        for level, title, start in part.pop("outline"):
            outlined.append([level+1, title, part["start"]+1+start-part["first_page"]])
    links = []
    for n, (i, level, title, start) in enumerate(rows):
        index, slot = divmod(n, per_page)
        page = contents[index]
        if slot == 0:
            text(page, 72, 102, "Contents" if index == 0 else "Contents continued", 25, "tiro")
            text(page, 540, 102, "PART "+ROMAN[i], 10, "hebo", right=True)
        y = 142+slot*(570/(per_page-1))
        target = parts[i]["start"]
        if start is None:
            title = ROMAN[i]+"    "+title
        else:
            target += 1+start-parts[i]["first_page"]
        x = 72+level*12
        text(page, x, y, title, 10.5 if level else 11, "hebo" if level < 2 else "helv", width=506-x)
        text(page, 540, y, str(target), 10, right=True)
        links.append((2+index, (72, y-12, 540, y+3), target-1))

    front = drawn.reader().pages
    writer = PdfWriter()
    for i in range(2+len(contents)):
        writer.add_page(front[i])
    body_pages = []
    for i, part in enumerate(parts):
        writer.add_page(front[2+len(contents)+i])
        first = len(writer.pages)
        writer.append(bodies[i], pages=(part["first_page"]-1, len(bodies[i].pages)), import_outline=False)
        body_pages += range(first, len(writer.pages))
    with pdfium.PdfDocument(as_bytes(writer)) as assembled:
        for index in body_pages:
            if "Built" not in text_in(assembled[index], (0, 732, 612, 792)):
                raise ValueError("Expected the BookWorks print footer")
    for index in body_pages:
        remove_footer_text(writer.pages[index], 733)
    with pdfium.PdfDocument(as_bytes(writer)) as stripped:
        for index in body_pages:
            if text_in(stripped[index], (0, 733, 612, 792)).strip():
                raise ValueError(f"Could not remove the component footer on page {index+1}")
    footers = Drawing()
    for number in range(1, len(writer.pages)):
        page = sheet(footers)
        text(page, 72, 742, book["title"]+"    /    "+cfg["label"], 8)
        text(page, 540, 742, str(number+1), 9, "hebo", right=True)
    for page, footer in zip(list(writer.pages)[1:], footers.reader().pages):
        page.merge_page(footer)
    for index, box, target in links:
        add_link(writer, index, box, target)
    set_outline(writer, outlined)
    writer.add_metadata({"/Title": book["title"]+" — "+cfg["label"], "/Author": book["author"]})
    pages = len(writer.pages)
    save(writer, path)
    entry = dict(profile=profile, format="pdf", filename=path.name, publication_version=cfg["version"],
                 size_bytes=path.stat().st_size, sha256=digest(path), pages=pages)
    write_record(path.with_name(path.stem+"-build-receipt.yml"),
                 dict(publication_id=book["slug"], publication_version=cfg["version"], build_date=day,
                      components=parts, artifacts=[entry], audience=cfg["audience"]))
    print(path, pages, "pages")


if __name__ == "__main__":
    enter_collection()
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True, help="composite profile name, or both for all")
    parser.add_argument("--reuse-verified", action="store_true")
    args = parser.parse_args()
    found = catalogs()
    if not found:
        print("No composite publications in this collection.")
    for path in found.values():
        book = load(path)
        for name in (list(book["profiles"]) if args.profile == "both" else [args.profile]):
            build(book, name, not args.reuse_verified)
