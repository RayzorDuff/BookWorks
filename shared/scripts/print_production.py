"""Private Lulu paperback production from verified BookWorks releases."""
import argparse
from datetime import date
from pathlib import Path
import shutil
import subprocess
import tempfile

from PIL import Image, ImageChops
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject
import pypdfium2 as pdfium

from book_print import artifact, digest, identity, load, para, sheet, text, write_record
from pdf_backend import (Drawing, as_bytes, composite_on_white, decode_image,
                         fonts as page_fonts, highlights,
                         image_form, images_of, link_targets, masked_draws,
                         outline as read_outline, placements, render as render_page,
                         replace_image, save, set_box, text_in, words)
from build_composite import catalogs, component, destination, plan
from engine_context import engine_path, enter_collection, require_within
from paperback_cover import geometry, render
from print_images import raster
from publication_profiles import resolve_profile

SPEC = engine_path("shared/print/lulu-letter.yml")
CATALOGS = "print/catalog-*.yml"


def print_catalog():
    """Merge this collection's print catalogs into editions and manuscript checks."""
    editions, manuscripts = {}, []
    for path in sorted(Path().glob(CATALOGS)):
        data = load(path)
        for key, item in (data.get("editions") or {}).items():
            if key in editions:
                raise ValueError(f"Duplicate print edition {key} in {path}")
            editions[key] = dict(item, edition=data["edition"], footer=data["footer"])
        manuscripts += data.get("manuscripts") or []
    return editions, manuscripts


def inputs(item):
    slug, profile = item["slug"], item["profile"]
    if slug in catalogs():
        book = load(catalogs()[slug])
        path = destination(book, profile)
        receipt = path.with_name(path.stem+"-build-receipt.yml")
        version = book["profiles"][profile]["version"]
        actual = load(receipt)["components"]
        expected = plan(book, profile)
        if len(actual) != len(expected):
            raise ValueError("Incomplete composite")
        for row, (part, name) in zip(actual, expected):
            check = component(part, name, checks=book, cfg=book["profiles"][profile])
            for key in ("slug", "profile", "sha256", "version", "receipt_sha256"):
                if row[key] != check[key]:
                    raise ValueError("Composite stale or wrong audience")
    else:
        folder = Path("publications") / slug
        require_within(folder, Path("publications"))
        book = resolve_profile(load(folder/"book.yml"), None if profile == "default" else profile)
        if item.get("clean") and book.get("highlight_policy", "none") != "none":
            raise ValueError("Only a clean manuscript is eligible")
        version = book["version"]
        path = folder/"output"/(book["output_basename"]+".pdf")
        require_within(path, folder)
        suffix = "" if profile == "default" else "-"+profile
        receipt = path.with_name(slug+suffix+"-build-receipt.yml")
    if book["title"] != item["title"] or " ".join(item["lines"]) != item["title"]:
        raise ValueError("Title mismatch")
    artifact(slug, profile, path, receipt, version)
    return path, receipt, version, book["author"]


def flatten_transparency(writer, index, snapshot):
    """Flatten only the soft-masked illustrations on one page; keep all other text live.

    A masked image keeps its own pixel grid, composited on white paper. A form
    that draws one (the planning map) is rasterised at 450 ppi of its placed
    size. Either change must leave the page looking as it did, so transparency
    over anything but white stops the run.
    """
    page = writer.pages[index]
    found = masked_draws(page)
    if not found:
        return
    before = render_page(snapshot, index)
    for target, matrix, box in found:
        if not any("/SMask" in image for image in images_of(target)):
            continue  # the same object, already flattened
        if target["/Subtype"] == "/Image":
            replace_image(target, composite_on_white(target))
            continue
        a, b, c, d = matrix[:4]
        if abs(b) > 1e-6 or abs(c) > 1e-6 or a <= 0 or d <= 0:
            raise ValueError(f"Rotated or mirrored transparency on page {index+1}")
        pixels = render_page(snapshot, index, 450/72, box)
        resources, content = image_form(writer, raster(pixels), [float(v) for v in target["/BBox"]])
        target.set_data(content)
        target.pop("/Group", None)
        target[NameObject("/Resources")] = resources
    proof = PdfWriter()
    proof.add_page(page)
    after = render_page(as_bytes(proof))
    for _, _, box in found:
        area = tuple(round(v) for v in box)
        change = ImageChops.difference(before.crop(area), after.crop(area)).convert("L")
        moved = sum(change.histogram()[65:])
        if moved > .02 * change.width * change.height:
            raise ValueError(f"Flattening would change page {index+1}; "
                             "its transparency is not over plain paper")


def interior_geometry(spec):
    """Lulu requires bleed allowance even for white-margin interiors."""
    width, height = (v*72 for v in spec["trim_in"])
    bleed = spec["interior_bleed_in"]*72
    return (0.0, 0.0, width, height), bleed


def same_box(box, expected):
    return all(abs(float(a)-b) < .01 for a, b in zip(box, expected))


def add_interior_bleed(page, spec):
    trim, bleed = interior_geometry(spec)
    if page.rotation or not (same_box(page.mediabox, trim) and same_box(page.cropbox, trim)):
        raise ValueError(f"Page must be unrotated and at trim size, not {list(page.mediabox)}")
    # Expand the PDF coordinate space, not the content. The negative lower-left
    # origin is valid PDF geometry and keeps all streams, annotation rectangles
    # and explicit/named destinations in their original coordinate system.
    outer = (-bleed, -bleed, trim[2]+bleed, trim[3]+bleed)
    for key in ("/MediaBox", "/CropBox", "/BleedBox"):
        set_box(page, key, outer)
    set_box(page, "/TrimBox", trim)
    page.pop("/ArtBox", None)


def interior(source, path, item, version, author, spec):
    if item.get("clean") and highlights(source):
        raise ValueError("Highlighted draft")
    writer = PdfWriter(clone_from=source)
    if item["slug"] not in catalogs():
        # Title recto, edition note verso, then the original numbered page 1.
        # Edit in place so outline and named destinations follow the pages.
        drawn = Drawing()
        note = sheet(drawn)
        text(note, 72, 496, "About this edition", 22, "tiro")
        para(note, 72, 543, item["note"], size=13)
        text(note, 72, 672, item["footer"]+"     /     "+item["edition"]+"     /     v"+version, 10)
        if item["theme"] == "ridge":
            identity(sheet(drawn), item["title"], author, item["label"], item["edition"],
                     version, date.today().isoformat())
        front = drawn.reader().pages
        if item["theme"] == "ridge":
            cover = writer.pages[0]
            cover.pop("/Contents", None)
            cover.pop("/Annots", None)
            cover[NameObject("/Resources")] = DictionaryObject()
            cover.merge_page(front[1])
        writer.insert_page(front[0], 1)
    snapshot = as_bytes(writer)
    resized = set()
    for i, page in enumerate(writer.pages):
        flatten_transparency(writer, i, snapshot)
        for image, _, width in placements(page):
            key = image.indirect_reference.idnum
            if key in resized or image["/Width"]*72/width <= 600:
                continue
            resized.add(key)
            pixels = decode_image(image).convert("RGB")
            pixels.thumbnail((round(width*8), pixels.height), Image.Resampling.LANCZOS)
            replace_image(image, pixels)
        add_interior_bleed(page, spec)
    save(writer, path)


def inspect(path, *, spread=None, spec=None):
    failures, resolutions, fonts = [], [], set()
    if not spread:
        trim, bleed = interior_geometry(spec if spec is not None else load(SPEC))
        outer = (-bleed, -bleed, trim[2]+bleed, trim[3]+bleed)
        trim_local = (bleed, bleed, trim[2]+bleed, trim[3]+bleed)
    reader = PdfReader(path)
    if reader.is_encrypted:
        raise ValueError("Encrypted file")
    bookmarks = read_outline(reader)
    if spread:
        if len(reader.pages) != 1:
            failures.append("Cover is not one page")
    elif not bookmarks or any(not 1 <= t[2] <= len(reader.pages) for t in bookmarks):
        failures.append("Missing or invalid bookmarks")
    with pdfium.PdfDocument(str(path)) as document:
        for i, (page, view) in enumerate(zip(reader.pages, document), 1):
            size = view.get_size()
            dims = [v*72 for v in spread] if spread else [outer[2]-outer[0], outer[3]-outer[1]]
            if any(abs(a-b) > .05 for a, b in zip(size, dims)):
                failures.append(f"Page {i} size")
            if not spread and (page.rotation or not (same_box(page.mediabox, outer) and
                    same_box(page.cropbox, outer) and same_box(page.bleedbox, outer) and
                    same_box(page.trimbox, trim))):
                failures.append(f"Page {i} boxes")
            if not view.get_textpage().get_text_range().strip():
                failures.append(f"Page {i} blank")
            for x, y, r, b in words(view):
                safe = (0, 0, *size) if spread else trim_local
                if min(x-safe[0], y-safe[1], safe[2]-r, safe[3]-b) < (44.9 if spread else 35.9):
                    failures.append(f"Page {i} text safety")
                if not spread and (x-safe[0] if i % 2 else safe[2]-r) < 45:
                    failures.append(f"Page {i} gutter")
            drawn = placements(page)
            if any("/SMask" in image for image, _, _ in drawn):
                failures.append(f"Page {i} transparency")
            for image, box, _ in drawn:
                dpi = min(image["/Width"]*72/(box[2]-box[0]), image["/Height"]*72/(box[3]-box[1]))
                resolutions.append((i, round(dpi)))
            for key, name, embedded in page_fonts(page):
                fonts.add(key)
                if not embedded:
                    failures.append(f"Unembedded font {name.lstrip('/')}")
    if failures:
        raise ValueError(f"{path}: {sorted(set(failures))[:12]}")
    return dict(pages=len(reader.pages), bytes=path.stat().st_size, sha256=digest(path),
                embedded_fonts=len(fonts), bookmarks=len(bookmarks),
                image_ppi_by_page=resolutions, below_300_ppi=[p for p, n in resolutions if n < 300],
                checks="geometry, text safety, gutter, font embedding, nonempty pages, image masks",
                **({} if spread else dict(trim_in=[trim[2]/72, trim[3]/72], bleed_in=bleed/72,
                    pdf_size_in=[(outer[2]-outer[0])/72, (outer[3]-outer[1])/72])))


def package(key, item, root, spec, templates=None):
    source, receipt, version, author = inputs(item)
    dest = root/key
    dest.mkdir()
    prefix = source.stem+"-v"+version
    inside = dest/(prefix+"-interior.pdf")
    interior(source, inside, item, version, author, spec)
    info = inspect(inside, spec=spec)
    wrap = dest/(prefix+"-cover.pdf")
    dims = render(wrap, item, version, author, info["pages"], spec,
                  templates/(key+".pdf") if templates else None)
    cover = inspect(wrap, spread=dims["spread_in"])
    write_record(dest/"preflight.yml", dict(interior=info, cover=cover,
                 review="Check physical color, small type and source-limited images before printing."))
    write_record(dest/"print-spec.yml", dict(spec, **dims, pages=info["pages"],
                 status="Private proof. Operator and printer confirmation pending."))
    shutil.copyfile(receipt, dest/receipt.name)
    row = dict(publication_id=item["slug"], profile=item["profile"], version=version,
               source_sha256=digest(source), receipt_sha256=digest(receipt),
               interior=inside.name, cover=wrap.name, pages=info["pages"],
               interior_bytes=info["bytes"], cover_bytes=cover["bytes"],
               interior_sha256=info["sha256"], cover_sha256=cover["sha256"])
    write_record(dest/"production-receipt.yml", row)
    print(key, info["pages"], info["bytes"], dims["spread_in"], flush=True)
    return row


def produce(root, key=None, templates=None):
    catalog, spec = print_catalog()[0], load(SPEC)
    if not catalog:
        raise SystemExit("This collection declares no print editions.")
    if key and key not in catalog:
        raise SystemExit(f"Unknown print edition {key}; choose from {sorted(catalog)}")
    if root.exists():
        raise FileExistsError(f"Choose a new private directory: {root}")
    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        folder = Path(tmp)/"proofs"
        folder.mkdir(mode=0o700)
        rows = {}
        for name in ([key] if key else catalog):
            rows[name] = package(name, catalog[name], folder, spec, templates)
            rows[name]["planned_copies"] = catalog[name]["quantity"]
        write_record(folder/"release.yml", dict(status="planned, pending approval", books=rows,
                     copies=sum(r["planned_copies"] for r in rows.values()),
                     printed_sides=sum(r["planned_copies"]*r["pages"] for r in rows.values())))
        files = sorted(p for p in folder.rglob("*") if p.is_file())
        (folder/"SHA256SUMS").write_text("".join(f"{digest(p)}  {p.relative_to(folder)}\n" for p in files))
        folder.rename(root)


def manuscripts(build=False):
    """Each clean draft and its marked working file must remain independent."""
    declared = print_catalog()[1]
    if not declared:
        print("This collection declares no manuscripts.")
    for entry in declared:
        folder = Path("publications") / entry["publication"]
        for profile, expect_marks in ((entry["clean_profile"], False), (entry["marked_profile"], True)):
            if build and expect_marks:
                subprocess.run(["make", "build-book", f"BOOK={folder}", "BUILD_PROFILE="+profile], check=True)
            book = resolve_profile(load(folder/"book.yml"), profile)
            source = folder/"output"/(book["output_basename"]+".pdf")
            receipt = source.with_name(folder.name+"-"+profile+"-build-receipt.yml")
            artifact(folder.name, profile, source, receipt, book["version"])
            marked = highlights(source)
            if bool(marked) != expect_marks:
                raise ValueError(f"Unexpected highlight policy for {profile}")
            print(profile, len(PdfReader(source).pages), "pages,", len(marked), "highlighted pages")


def verify_package(folder):
    listed = {}
    for line in (folder/"SHA256SUMS").read_text().splitlines():
        checksum, filename = line.split("  ", 1)
        listed[filename] = checksum
    actual = {p.relative_to(folder).as_posix(): digest(p) for p in folder.rglob("*")
              if p.is_file() and p != folder/"SHA256SUMS"}
    if actual != listed:
        raise ValueError("Proof package contents differ from checksums")
    manifest = load(folder/"release.yml")
    catalog = print_catalog()[0]
    for name, row in manifest["books"].items():
        base = folder/name
        spec = load(base/"print-spec.yml")
        if row["profile"] != catalog[name]["profile"] or row["planned_copies"] != catalog[name]["quantity"]:
            raise ValueError("Edition or quantity mismatch")
        inside = base/row["interior"]
        if spec["interior_bleed_in"] != load(SPEC)["interior_bleed_in"]:
            raise ValueError("Obsolete interior bleed specification; regenerate the package")
        result = inspect(inside, spec=spec)
        dims = geometry(result["pages"], spec)
        if result["pages"] != row["pages"] or result["sha256"] != row["interior_sha256"]:
            raise ValueError("Print interior mismatch")
        cover = inspect(base/row["cover"], spread=dims["spread_in"])
        if cover["sha256"] != row["cover_sha256"] or spec["spine_in"] != dims["spine_in"]:
            raise ValueError("Cover mismatch")
        reader = PdfReader(inside)
        composite = row["publication_id"] in catalogs()
        bookmarks = read_outline(reader)
        start = 2
        end = (bookmarks[2] if composite else bookmarks[0])[2] - 1
        targets = [t+1 for i in range(start, end) for t in link_targets(reader, i)]
        expected = [entry[2] for entry in bookmarks[2:] if entry[0] <= 3] if composite else [
            entry[2] for entry in bookmarks if entry[0] <= 3]
        if targets != expected:
            raise ValueError(f"Contents links disagree with outline in {name}")
        trim, bleed = interior_geometry(spec)
        with pdfium.PdfDocument(str(inside)) as document:
            for i in range(1 if composite else 2, len(reader.pages)):
                number = i+1 if composite else i-1
                footer = text_in(document[i], (bleed, 730+bleed, trim[2]+bleed, trim[3]+bleed))
                if str(number) not in footer.split():
                    raise ValueError(f"Missing page number in {name}, page {i+1}")
        if catalog[name].get("clean") and highlights(inside):
            raise ValueError("Draft includes editorial color")
        if composite:
            book = load(catalogs()[row["publication_id"]])
            parts = load(next(base.glob("*-build-receipt.yml")))["components"]
            wanted = [(p["slug"], profile) for p, profile in plan(book, row["profile"])]
            if [(r["slug"], r["profile"]) for r in parts] != wanted:
                raise ValueError("Wrong audience in composite volume")
        print(name, "verified", len(targets), "contents links;", result["pages"], "pages")


if __name__ == "__main__":
    enter_collection()
    parser = argparse.ArgumentParser()
    command = parser.add_mutually_exclusive_group(required=True)
    command.add_argument("--output", type=Path)
    command.add_argument("--check", type=Path)
    command.add_argument("--check-manuscripts", action="store_true")
    parser.add_argument("--build", action="store_true", help="rebuild marked manuscripts before checking")
    parser.add_argument("--book", help="one print edition key")
    parser.add_argument("--templates", type=Path)
    args = parser.parse_args()
    if args.check:
        verify_package(args.check)
    elif args.check_manuscripts:
        manuscripts(args.build)
    else:
        produce(args.output, args.book, args.templates)
