"""Single-page vector paperback wraps. Dimensions are calculated after preflight."""
import math
import random

from pypdf import PdfReader, PdfWriter

from book_print import PAPER, INK, contours, para, text
from pdf_backend import Drawing, save, set_box


def geometry(pages, spec):
    lo, hi = spec["page_limits"]
    if not lo <= pages <= hi:
        raise ValueError(f"Page count {pages} outside {lo}–{hi}")
    w, h = spec["trim_in"]
    bleed = spec["cover_bleed_in"]
    spine = pages/spec["spine_caliper"] + spec["spine_allowance_in"]
    return dict(spine_in=spine, spread_in=[2*w+spine+2*bleed, h+2*bleed])


def rgb(value):
    return tuple(b/255 for b in bytes.fromhex(value))


def mix(a, b, fraction):
    return tuple(x*(1-fraction)+y*fraction for x, y in zip(a, b))


def landscape(p, x, right, theme, bg, accent):
    """Abstract field lines, mountain ridges or a moonlit horizon."""
    if theme == "night":
        rng = random.Random(19)
        for _ in range(87):
            p.circle((rng.uniform(x+22, right-20), rng.uniform(365, 565)),
                          rng.uniform(.45, 1.4), color=None, fill=PAPER)
        p.circle((x+409, 432), 53, color=None, fill=accent)
        p.circle((x+387, 412), 52, color=None, fill=bg)
    else:
        p.circle((x+426, 433), 68, color=None, fill=accent)
    for band in range(4):
        points = []
        for i in range(181):
            u = i/180
            y = 477+47*band+32*math.sin(5*u+band*1.5)
            if theme == "ridge":
                y -= 71*(1-abs(2*((u*2.4+band*.3) % 1)-1))+5*math.sin(u*80)
            elif theme == "night":
                y += 31+17*math.sin(12*u+band)
            points.append((x+(right-x)*u, y))
        shade = mix(bg, accent, (.62, .41, .24, .11)[band])
        p.polyline(points+[(right, 810), (x, 810)], close=True, color=None, fill=shade)
        if theme == "fields":
            for k in range(1, 10):
                p.polyline([(xx, yy+k*6) for xx, yy in points], color=bg, width=.6)
    if theme == "fields":
        for i in range(-13, 18):
            p.line((x+303+4*i, 664), (x+303+17*i, 810), color=mix(bg, accent, .32), width=.7)


def render(path, item, version, author, pages, spec, template=None):
    dimensions = geometry(pages, spec)
    width, height = (v*72 for v in dimensions["spread_in"])
    dimensions["basis"] = "Lulu Book Creation Guide paperback formula, page 13"
    dimensions["project_template_checked"] = False
    if template:
        box = PdfReader(template).pages[0].cropbox
        if abs(float(box.width)-width) > .5 or abs(float(box.height)-height) > .5:
            raise ValueError("Project template differs from calculated wrap")
        dimensions["project_template_checked"] = True
    bleed = 72*spec["cover_bleed_in"]
    spine = dimensions["spine_in"]*72
    back = bleed+spec["trim_in"][0]*72
    front = back+spine
    doc = Drawing()
    p = doc.new_page(width=width, height=height)
    bg, accent = rgb(item["background"]), rgb(item["accent"])
    p.rect((0, 0, width, height), fill=bg, color=None)
    landscape(p, front, width, item["theme"], bg, accent)
    # A narrow stripe tolerates trimming drift and avoids tiny spine lettering.
    p.rect((back, 0, front, height), color=None, fill=bg)
    p.line((back+spine/2, 0), (back+spine/2, height), width=1.5, color=accent)
    x = front + 58
    text(p, x, 87, item["label"].upper(), 12, "hebo", accent, width=488)
    p.line((x, 110), (x+491, 110), color=accent, width=.8)
    for i, line in enumerate(item["lines"]):
        text(p, x, 193+i*67, line, 66, "tiro", PAPER, width=500)
    text(p, x, 735, author, 25, "tiro", PAPER)
    text(p, 69, 102, item["heading"], 34, "tiro", PAPER, width=465)
    y = para(p, 69, 169, item["description"], 438, 18, "tiro", PAPER)
    para(p, 69, y+24, item["detail"], 438, 17, "tiro", PAPER)
    contours(p, 69, 417, 466, 156, mix(bg, accent, .77), 1.8)
    text(p, 69, 686, item["label"], 13, "hebo", accent)
    text(p, 69, 713, item["edition"]+"     /     Version "+version, 12, "helv", PAPER)
    writer = PdfWriter(clone_from=doc.reader())
    page = writer.pages[0]
    set_box(page, "/TrimBox", (bleed, bleed, width-bleed, height-bleed))
    set_box(page, "/BleedBox", page.mediabox)
    save(writer, path)
    return dimensions
