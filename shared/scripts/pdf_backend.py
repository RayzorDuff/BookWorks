"""The engine's PDF layer: ReportLab draws, pypdf edits, pypdfium2 reads and renders.

Drawing coordinates are points from the top-left corner of the page. Box
arguments and results are (x0, y0, x1, y1) in the same system.
"""
from io import BytesIO
from pathlib import Path
import ctypes
import zlib

from PIL import Image
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from pypdf import PdfReader, PdfWriter, apply_configuration
from pypdf.annotations import Link
from pypdf.generic import (ArrayObject, ContentStream, DictionaryObject, Fit, FloatObject,
                           NameObject, NumberObject)
from reportlab import rl_config
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

FONT_DIR = Path(__file__).resolve().parents[1] / "fonts" / "liberation"
FONT_FILES = {"tiro": "LiberationSerif-Regular", "tibo": "LiberationSerif-Bold",
              "tiit": "LiberationSerif-Italic", "helv": "LiberationSans-Regular",
              "hebo": "LiberationSans-Bold"}
IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
# pypdf stops at 75 MB to guard against hostile files. Print production decodes
# only the artwork in our own builds, where a full-resolution plat is larger.
IMAGE_LIMIT = 400_000_000
rl_config.useA85 = 0


def font_name(key):
    """Register an embeddable face on first use and return its ReportLab name."""
    name = FONT_FILES[key]
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / (name + ".ttf"))))
    return name


def text_length(value, size, font):
    return pdfmetrics.stringWidth(value, font_name(font), size)


# ---------------------------------------------------------------- drawing

class Page:
    """Records drawing commands; pages may be filled in any order before rendering."""

    def __init__(self, width, height):
        self.width, self.height, self.commands = width, height, []

    def _paint(self, color, fill, width):
        def apply(c):
            if color is not None:
                c.setStrokeColorRGB(*color)
                c.setLineWidth(width)
            if fill is not None:
                c.setFillColorRGB(*fill)
            return int(color is not None), int(fill is not None)
        return apply

    def text(self, x, y, value, size=11, font="helv", color=(0, 0, 0)):
        face = font_name(font)

        def draw(c):
            c.setFont(face, size)
            c.setFillColorRGB(*color)
            c.drawString(x, self.height - y, value)
        self.commands.append(draw)

    def polyline(self, points, color=(0, 0, 0), width=1, fill=None, close=False):
        paint = self._paint(color, fill, width)

        def draw(c):
            stroke, filled = paint(c)
            path = c.beginPath()
            path.moveTo(points[0][0], self.height - points[0][1])
            for x, y in points[1:]:
                path.lineTo(x, self.height - y)
            if close:
                path.close()
            c.drawPath(path, stroke=stroke, fill=filled)
        self.commands.append(draw)

    def line(self, a, b, color=(0, 0, 0), width=1):
        self.polyline([a, b], color=color, width=width)

    def circle(self, center, radius, color=(0, 0, 0), fill=None, width=1):
        paint = self._paint(color, fill, width)

        def draw(c):
            stroke, filled = paint(c)
            c.circle(center[0], self.height - center[1], radius, stroke=stroke, fill=filled)
        self.commands.append(draw)

    def rect(self, box, color=(0, 0, 0), fill=None, width=1):
        paint = self._paint(color, fill, width)

        def draw(c):
            stroke, filled = paint(c)
            x0, y0, x1, y1 = box
            c.rect(x0, self.height - y1, x1 - x0, y1 - y0, stroke=stroke, fill=filled)
        self.commands.append(draw)

    def image(self, box, data):
        """Place PNG or JPEG bytes inside box, keeping their proportions."""
        def draw(c):
            x0, y0, x1, y1 = box
            c.drawImage(ImageReader(BytesIO(data)), x0, self.height - y1, x1 - x0, y1 - y0,
                        preserveAspectRatio=True, anchor="c", mask="auto")
        self.commands.append(draw)


class Drawing:
    def __init__(self):
        self.pages = []

    def new_page(self, width=612, height=792):
        self.pages.append(Page(width, height))
        return self.pages[-1]

    def to_bytes(self):
        out = BytesIO()
        # An embedded initial font keeps ReportLab from listing unembedded Helvetica.
        canvas = Canvas(out, pageCompression=1, invariant=1, initialFontName=font_name("helv"))
        for page in self.pages:
            canvas.setPageSize((page.width, page.height))
            for command in page.commands:
                canvas.saveState()
                command(canvas)
                canvas.restoreState()
            canvas.showPage()
        canvas.save()
        return out.getvalue()

    def reader(self):
        return PdfReader(BytesIO(self.to_bytes()))


def save(writer, path):
    """Deflate page content, drop unreferenced objects and write."""
    for page in writer.pages:
        page.compress_content_streams()
    writer.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        writer.write(handle)


def as_bytes(writer):
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


# ---------------------------------------------------------------- reading

def _open(source):
    return pdfium.PdfDocument(source if isinstance(source, bytes) else str(source))


def _clean(value):
    return value.replace("\r\n", "\n").replace("\x02", "").replace("\ufffe", "")


def page_texts(source):
    document = _open(source)
    try:
        return [_clean(page.get_textpage().get_text_range()) for page in document]
    finally:
        document.close()


def text_in(page, box):
    """Text of a pypdfium2 page inside a top-left box."""
    left, _, _, top = page.get_cropbox()
    x0, y0, x1, y1 = box
    return _clean(page.get_textpage().get_text_bounded(left + x0, top - y1, left + x1, top - y0))


def words(page):
    """Word boxes of a pypdfium2 page, using font-height glyph boxes."""
    left, _, _, top = page.get_cropbox()
    text = page.get_textpage()
    found, current = [], None
    for index in range(text.count_chars()):
        char = chr(pdfium_c.FPDFText_GetUnicode(text, index))
        if char.isspace() or char in "\x00\x02\ufffe":
            current = None
            continue
        x0, bottom, x1, upper = text.get_charbox(index, loose=True)
        box = [x0 - left, top - upper, x1 - left, top - bottom]
        if current is None:
            current = box
            found.append(current)
        else:
            current[:] = [min(current[0], box[0]), min(current[1], box[1]),
                          max(current[2], box[2]), max(current[3], box[3])]
    return found


def render(source, index=0, scale=1.0, clip=None):
    """Rasterise one page to an RGB image; clip is a top-left box in points."""
    document = _open(source)
    try:
        image = document[index].render(scale=scale, draw_annots=False).to_pil().convert("RGB")
    finally:
        document.close()
    return image.crop(tuple(round(v * scale) for v in clip)) if clip else image


def _paths(page):
    return page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_PATH], max_depth=15)


def has_vector_art(source, index=0):
    document = _open(source)
    try:
        return next(iter(_paths(document[index])), None) is not None
    finally:
        document.close()


def highlights(source):
    """1-based pages carrying a pale yellow editorial fill."""
    document, found = _open(source), []
    try:
        for number, page in enumerate(document, 1):
            for shape in _paths(page):
                mode, stroke = ctypes.c_int(), ctypes.c_int()
                if not pdfium_c.FPDFPath_GetDrawMode(shape, mode, stroke) or not mode.value:
                    continue
                r, g, b, a = (ctypes.c_uint() for _ in range(4))
                if (pdfium_c.FPDFPageObj_GetFillColor(shape, r, g, b, a)
                        and r.value > 244 and g.value > 232 and b.value < 235):
                    found.append(number)
                    break
    finally:
        document.close()
    return found


def outline(reader):
    """[level, title, 1-based page] rows; a destination that cannot resolve is page 0."""
    rows = []

    def walk(items, level):
        for item in items:
            if isinstance(item, list):
                walk(item, level + 1)
            else:
                number = reader.get_destination_page_number(item)
                rows.append([level, item.title, 0 if number is None else number + 1])

    walk(reader.outline, 1)
    return rows


def set_outline(writer, rows):
    parents = {}
    for level, title, page in rows:
        parents[level] = writer.add_outline_item(title=title, page_number=page - 1, parent=parents.get(level - 1))


def add_link(writer, index, box, target):
    """Clickable box on page index that opens the top of page target (both 0-based)."""
    height = float(writer.pages[index].mediabox.height)
    top = float(writer.pages[target].mediabox.top)
    x0, y0, x1, y1 = box
    writer.add_annotation(index, Link(rect=(x0, height - y1, x1, height - y0),
                                      target_page_index=target, fit=Fit.xyz(left=0, top=top)))


def link_targets(reader, index):
    """0-based target page of each internal link on a page, -1 when not a page."""
    numbers = {page.indirect_reference.idnum: i for i, page in enumerate(reader.pages)}
    found = []
    for ref in reader.pages[index].get("/Annots") or []:
        note = ref.get_object()
        if note.get("/Subtype") != "/Link":
            continue
        dest = note.get("/Dest")
        if dest is None:
            action = note.get("/A")
            action = action.get_object() if action is not None else {}
            if action.get("/S") != "/GoTo":
                continue
            dest = action.get("/D")
        dest = dest.get_object() if hasattr(dest, "get_object") else dest
        if isinstance(dest, (str, bytes)):
            named = reader.named_destinations.get(dest if isinstance(dest, str) else dest.decode())
            number = None if named is None else reader.get_destination_page_number(named)
            found.append(-1 if number is None else number)
            continue
        first = dest[0]
        found.append(first if isinstance(first, NumberObject)
                     else numbers.get(getattr(first, "idnum", None), -1))
    return found


# ---------------------------------------------------------------- resources

def _resource_dicts(holder, seen):
    """The resources of a page and of every form XObject it can reach."""
    resources = holder.get("/Resources")
    if resources is None:
        return
    resources = resources.get_object()
    yield resources
    for ref in (resources.get("/XObject") or {}).values():
        child = ref.get_object()
        key = getattr(ref, "idnum", id(child))
        if child.get("/Subtype") == "/Form" and key not in seen:
            seen.add(key)
            yield from _resource_dicts(child, seen)


def images_of(xobject):
    """The XObject itself if it is an image, else the images its resources reach."""
    if xobject.get("/Subtype") == "/Image":
        yield xobject
    else:
        yield from images(xobject)


def images(page):
    """Image XObjects available to a page or form."""
    for resources in _resource_dicts(page, set()):
        for ref in (resources.get("/XObject") or {}).values():
            if ref.get_object().get("/Subtype") == "/Image":
                yield ref.get_object()


def fonts(page):
    """(identity, base name, embedded) for every font a page's resources list."""
    for resources in _resource_dicts(page, set()):
        for ref in (resources.get("/Font") or {}).values():
            font = ref.get_object()
            subtype = font.get("/Subtype")
            described = font["/DescendantFonts"][0].get_object() if subtype == "/Type0" else font
            descriptor = described.get("/FontDescriptor")
            embedded = subtype == "/Type3" and bool(font.get("/CharProcs"))
            if descriptor is not None:
                embedded = embedded or any(k in descriptor.get_object()
                                           for k in ("/FontFile", "/FontFile2", "/FontFile3"))
            yield getattr(ref, "idnum", id(font)), str(font.get("/BaseFont", subtype)), embedded


def _multiply(a, b):
    return (a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3],
            a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5])


def _draws(stream, pdf, resources, matrix):
    """(XObject, matrix, resources) for every XObject a content stream draws."""
    if stream is None or resources is None:
        return
    stack = []
    xobjects = resources.get_object().get("/XObject") or {}
    for operands, operator in ContentStream(stream, pdf).operations:
        if operator == b"q":
            stack.append(matrix)
        elif operator == b"Q" and stack:
            matrix = stack.pop()
        elif operator == b"cm":
            matrix = _multiply(tuple(float(v) for v in operands), matrix)
        elif operator == b"Do" and operands[0] in xobjects:
            yield xobjects[operands[0]].get_object(), matrix, resources


def _images_drawn(target, matrix, resources, pdf, depth=0):
    """(image, matrix) for an XObject that is an image, or a form drawing images."""
    if target.get("/Subtype") == "/Image":
        yield target, matrix
    elif target.get("/Subtype") == "/Form" and depth < 12:
        inner = _multiply(tuple(float(v) for v in target.get("/Matrix", IDENTITY)), matrix)
        for child in _draws(target, pdf, target.get("/Resources", resources), inner):
            yield from _images_drawn(*child, pdf, depth + 1)


def _page_box(page, matrix, bbox):
    """Top-left page box covering bbox after matrix."""
    a, b, c, d, e, f = matrix
    x0, y0, x1, y1 = bbox
    points = [(a * x + c * y + e, b * x + d * y + f) for x in (x0, x1) for y in (y0, y1)]
    xs, ys = zip(*points)
    left, top = float(page.cropbox.left), float(page.cropbox.top)
    return (min(xs) - left, top - max(ys), max(xs) - left, top - min(ys))


def placements(page):
    """(image XObject, box, width in points) for every image the page draws."""
    found = []
    for drawn in _draws(page.get_contents(), page.pdf, page.get("/Resources"), IDENTITY):
        for image, matrix in _images_drawn(*drawn, page.pdf):
            box = _page_box(page, matrix, (0, 0, 1, 1))
            found.append((image, box, box[2] - box[0]))
    return found


def masked_draws(page):
    """(XObject, matrix, box) for each image or form the page draws with a soft mask.

    A form is reported whole, however deeply its masked image is nested, with
    the matrix that maps its own coordinates to the page. Resources that are
    listed but never drawn are ignored: some producers share one dictionary
    across every page.
    """
    found = []
    for target, matrix, resources in _draws(page.get_contents(), page.pdf, page.get("/Resources"), IDENTITY):
        if not any("/SMask" in image for image, _ in _images_drawn(target, matrix, resources, page.pdf)):
            continue
        if target.get("/Subtype") == "/Image":
            found.append((target, matrix, _page_box(page, matrix, (0, 0, 1, 1))))
        else:
            matrix = _multiply(tuple(float(v) for v in target.get("/Matrix", IDENTITY)), matrix)
            box = _page_box(page, matrix, tuple(float(v) for v in target["/BBox"]))
            found.append((target, matrix, box))
    return found


def decode_image(xobject):
    """Pixels of an image XObject from one of our own builds."""
    with apply_configuration(image_maximum_buffer_size=IMAGE_LIMIT,
                             zlib_maximum_output_length=IMAGE_LIMIT,
                             maximum_declared_stream_length=IMAGE_LIMIT):
        return xobject.decode_as_image()


def composite_on_white(image):
    """The pixels of a soft-masked image XObject as they appear on white paper."""
    pixels = decode_image(image).convert("RGB")
    mask = decode_image(image["/SMask"].get_object()).convert("L")
    if mask.size != pixels.size:
        mask = mask.resize(pixels.size)
    paper = Image.new("RGB", pixels.size, "white")
    paper.paste(pixels, mask=mask)
    return paper


def replace_image(xobject, image):
    """Swap an image XObject's pixels in place for an opaque RGB image."""
    for key in ("/SMask", "/Mask", "/Decode", "/DecodeParms"):
        xobject.pop(NameObject(key), None)
    xobject._data = zlib.compress(image.convert("RGB").tobytes(), 9)
    if hasattr(xobject, "decoded_self"):
        xobject.decoded_self = None
    xobject.update({NameObject("/Filter"): NameObject("/FlateDecode"),
                    NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
                    NameObject("/BitsPerComponent"): NumberObject(8),
                    NameObject("/Width"): NumberObject(image.width),
                    NameObject("/Height"): NumberObject(image.height)})


def image_form(writer, image_bytes, box):
    """(resources, content) for a form that paints one raster across box, in form coordinates."""
    with Image.open(BytesIO(image_bytes)) as source:
        width, height = source.size
    drawing = Drawing()
    drawing.new_page(width, height).image((0, 0, width, height), image_bytes)
    page = writer.add_page(drawing.reader().pages[0])
    ref = next(iter(page["/Resources"]["/XObject"].values()))
    del writer.pages[-1]
    resources = DictionaryObject({NameObject("/XObject"): DictionaryObject({NameObject("/Flat"): ref})})
    x0, y0, x1, y1 = box
    return resources, ("q %f 0 0 %f %f %f cm /Flat Do Q" % (x1 - x0, y1 - y0, x0, y0)).encode()


def set_box(page, name, values):
    page[NameObject(name)] = ArrayObject([FloatObject(v) for v in values])


# ---------------------------------------------------------------- text removal

def _strip(stream, pdf, matrix, below):
    """Drop text-showing operators; with `below`, only those reaching under that PDF y."""
    content = ContentStream(stream, pdf)
    kept, stack = [], []
    line = text = IDENTITY
    size, leading = 0.0, 0.0
    for operands, operator in content.operations:
        if operator == b"q":
            stack.append((matrix, size, leading))
        elif operator == b"Q" and stack:
            matrix, size, leading = stack.pop()
        elif operator == b"cm":
            matrix = _multiply(tuple(float(v) for v in operands), matrix)
        elif operator == b"BT":
            line = text = IDENTITY
        elif operator == b"Tf":
            size = float(operands[1])
        elif operator == b"TL":
            leading = float(operands[0])
        elif operator == b"Tm":
            line = text = tuple(float(v) for v in operands)
        elif operator in (b"Td", b"TD"):
            tx, ty = (float(v) for v in operands)
            if operator == b"TD":
                leading = -ty
            line = text = _multiply((1, 0, 0, 1, tx, ty), line)
        elif operator in (b"T*", b"'", b'"'):
            line = text = _multiply((1, 0, 0, 1, 0, -leading), line)
        if operator in (b"Tj", b"TJ", b"'", b'"'):
            position = _multiply(text, matrix)
            descent = 0.22 * size * abs(position[3])
            if below is None or position[5] - descent < below:
                if operator in (b"'", b'"'):
                    kept.append(([], b"T*"))
                continue
        kept.append((operands, operator))
    content.operations = kept
    return content


def remove_footer_text(page, height_from_top):
    """Remove text in the band under height_from_top, leaving everything else as written."""
    if page.get_contents() is None:
        return
    below = float(page.mediabox.top) - height_from_top
    page.replace_contents(_strip(page.get_contents(), page.pdf, IDENTITY, below))


def remove_all_text(writer, page):
    """Remove every text-showing operator from a page and the forms it uses."""
    if page.get_contents() is not None:
        page.replace_contents(_strip(page.get_contents(), writer, IDENTITY, None))
    for resources in _resource_dicts(page, set()):
        for ref in (resources.get("/XObject") or {}).values():
            form = ref.get_object()
            if form.get("/Subtype") == "/Form":
                stripped = _strip(form, writer, IDENTITY, None).get_data()
                form.set_data(stripped)
