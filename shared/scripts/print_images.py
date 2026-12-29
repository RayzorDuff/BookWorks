"""Prepare print derivatives without changing materialized imagery."""
import hashlib
from io import BytesIO
import math
from pathlib import Path
import re

from PIL import Image
import yaml

from pdf_backend import Drawing, text_length


def raster(image, *, photograph=False):
    """Preserve the pixel grid, flatten alpha, and use 4:4:4 JPEG for photographs."""
    data = BytesIO()
    if photograph:
        image.save(data, "JPEG", quality=93, subsampling=0, optimize=True)
    else:
        image.save(data, "PNG", optimize=True)
    return data.getvalue()


def overview(doc, source, image):
    """Redraw keys over the approved basemap using the generator's exact transform."""
    import generate_property_parcel_context_maps as maps
    config = yaml.safe_load((source.parents[3] / "parcel-maps.yml").read_text())
    spec = config["overview"]
    w, h = spec["width_px"], spec["map_height_px"]
    items = sorted(config["maps"], key=lambda item: item["map_number"])
    rows = math.ceil(len(items) / 2)
    if image.size != (w, 102 + h + rows * 34 + 88):
        raise ValueError(f"Overview layout changed, check map registration: {source}")
    rings, labels = [], []
    for item in items:
        aoi = maps.load_yaml(maps.ROOT / "catalogs/areas-of-interest" / (item["aoi_id"] + ".yml"))
        rings.append(maps.geometry_rings(aoi["geometry"]))
        record = maps.load_yaml(maps.ROOT / "catalogs/property-index" / (item["property_id"] + ".yml"))
        labels.append(maps.map_legend_label(item, record))
    extent = maps.overview_extent([r for group in rings for r in group], width_px=w,
                                  height_px=h, buffer_ratio=spec["context_buffer_ratio"],
                                  minimum_buffer_m=spec["minimum_context_m"])
    scale = 468 / w
    top = 36
    bottom = top + h * scale
    page = doc.new_page(width=468, height=bottom + rows * 14 + 42)
    ink, gold = (.035, .21, .26), (.93, .52, .08)

    def label(x, y, value, size, width, color=ink):
        size = min(size, width / text_length(value, 1, "hebo"))
        page.text(x, y, value, size, "hebo", color)

    label(0, 13, spec["title"], 13, 466)
    label(0, 27, spec["subtitle"], 8, 466)
    # Replace the raster key and heading only. Keep every geographic pixel.
    base = image.crop((0, 102, w, 102 + h))
    base = base.point(lambda x: 255 * (x / 255) ** 2.1)
    page.image((0, top, 468, bottom), raster(base))

    def project(point):
        x, y = maps.marker_xy(*point, extent, width_px=w, height_px=h, y_offset=0)
        return x * scale, top + y * scale

    anchors = [project(maps.parcel_reference_point(group)) for group in rings]
    centers = []
    for group, point in zip(rings, anchors):
        for ring in group:
            page.polyline([project(v) for v in ring], color=ink, width=1.8, close=True)
            page.polyline([project(v) for v in ring], color=gold, width=.85, close=True)
        # Keep clustered labels apart, leaving their leaders on the mapped geometry.
        for distance in range(14, 160, 5):
            options = [(point[0]+distance*math.cos(a*math.pi/12),
                        point[1]+distance*math.sin(a*math.pi/12)) for a in range(24)]
            valid = [p for p in options if 10 < p[0] < 458 and top+10 < p[1] < bottom-10
                     and all(math.dist(p, q) > 19 for q in centers)
                     and all(math.dist(p, q) > 13 for q in anchors)]
            if valid:
                centers.append(max(valid, key=lambda p: min(math.dist(p, q) for q in anchors)))
                break
        else:
            raise ValueError("Cannot place overview markers without overlap")
    for a, b in zip(anchors, centers):
        page.line(a, b, color=(1, 1, 1), width=2.5)
        page.line(a, b, color=ink, width=.85)
        page.circle(a, 5.7, fill=(1, 1, 1), color=ink, width=.55)
        page.circle(a, 2.3, fill=gold, color=ink, width=.55)
    for i, (x, y) in enumerate(centers):
        number = str(items[i]["map_number"])
        page.circle((x, y), 8.2, color=(1, 1, 1), fill=ink, width=1)
        label(x-text_length(number, 9, "hebo")/2, y+3, number, 9, 14, (1, 1, 1))
        label((i//rows)*234, bottom+15+(i%rows)*14, number+".  "+labels[i], 8, 229)
    for i, line in enumerate(spec["attribution"].split(". ", 1)):
        label(0, bottom+rows*14+16+i*10, line, 7, 466)


def latex_manifest(manifest: Path) -> Path:
    def embed(match):
        source = Path(match[2])
        if not source.is_file():
            raise FileNotFoundError(source)
        target = manifest.parent / (hashlib.sha256(source.read_bytes()).hexdigest() + ".pdf")
        with Image.open(source) as original:
            doc = Drawing()
            rgba = original.convert("RGBA")
            image = Image.new("RGB", original.size, "white")
            image.paste(rgba, mask=rgba.getchannel("A"))
            parcel = source.parent.name == "parcel-context"
            if parcel and source.name.endswith("-overview.png"):
                overview(doc, source, image)
            else:
                page = doc.new_page(width=image.width, height=image.height)
                photo = parcel or (image.width >= 1200 and "plat" not in source.name)
                page.image((0, 0, image.width, image.height), raster(image, photograph=photo))
            target.write_bytes(doc.to_bytes())
        return match[1] + target.as_posix() + ")"

    output = manifest.with_name("print.md")
    text = re.sub(r"(!\[[^\n]*?\]\()([^()\n]+\.png)\)", embed, manifest.read_text())
    output.write_text(text)
    return output
