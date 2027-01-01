"""One containment policy for every local file a publication build can read.

Chapters, generated includes and adapters are merged into a single manuscript
before any renderer runs, so checking that manuscript covers HTML, DOCX and both
PDF routes alike. Pandoc's own parse supplies the references; a renderer never
opens a file this module has not resolved.

A referenced figure may resolve inside the collection or inside a source
workspace the operator configured in `asset_roots`. Files declared in book.yml
(cover, logo, bibliography, registries) must resolve inside the collection;
external ones use their `bwasset://` or `bookworks-source:` URIs.
"""
from __future__ import annotations

import gzip
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Iterable, Iterator
from urllib.parse import unquote
import xml.etree.ElementTree as ET

from asset_workspaces import WorkspaceConfigError, load_asset_roots
try:
    from engine_context import CollectionError, ENGINE_ROOT, local_config_path
except ModuleNotFoundError:
    from shared.scripts.engine_context import CollectionError, ENGINE_ROOT, local_config_path

# The second entry of resource-path in shared/pandoc/defaults.yml.
ENGINE_RESOURCES = ENGINE_ROOT / "shared"
SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*):", re.I)
# Not files. Whether a build may use the network is outside this policy.
NOT_FILES = {"http", "https", "data"}
SVG_LIMIT = 64 * 1024 * 1024
CSS_URL = re.compile(r"url\(\s*(?:\"([^\"]*)\"|'([^']*)'|([^)\"'\s]+))\s*\)|@import\s+(?:\"([^\"]*)\"|'([^']*)')", re.I)
TEX_FILE = re.compile(
    r"\\(?:includegraphics|input|include|includepdf|includesvg|lstinputlisting|verbatiminput|VerbatimInput|"
    r"bibliography|addbibresource)\*?\s*(?:\[[^\]]*\]\s*)*\{([^}]*)\}")
TEX_BARE_INPUT = re.compile(r"\\input\s+([^\s{}\\]+)")
# Metadata that Pandoc or its templates read as a file name.
FILE_METADATA = {"css", "bibliography", "csl", "citation-abbreviations", "cover-image", "epub-cover-image",
                 "logo", "titlegraphic", "background-image", "reference-doc"}
FILE_ATTRIBUTES = {"src", "data-src", "poster", "background", "data-background-image", "data-background-video"}
# An href elsewhere is a hyperlink the reader follows, not a file the build reads.
HREF_TAGS = {"link", "image", "use", "feimage", "script", "pattern", "lineargradient", "radialgradient", "textpath"}
MARKDOWN_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*(?:<([^>\n]+)>|([^)\s]+))|<img\b[^>]*?\ssrc\s*=\s*(?:\"([^\"]+)\"|'([^']+)'|([^\s>\"']+))",
                            re.I)
MARKDOWN_CODE = re.compile(r"^(`{3,}|~{3,}).*?^\1[`~]*\s*$|(`+)(?!`).+?(?<!`)\2(?!`)", re.M | re.S)


class RenderPathError(CollectionError):
    """A build input resolves, or is spelled to resolve, outside its allowed roots."""


def _within(path: Path, roots: Iterable[Path]) -> bool:
    return any(path.is_relative_to(root) for root in roots)


def _resolve(path: Path, value: str, source: str) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise RenderPathError(f"{source}: cannot resolve {value!r}: {exc}") from exc


def _refuse(source: str, value: str, why: str, *, declared: bool) -> RenderPathError:
    remedy = ("copy it into the collection, or use the field's bwasset:// or bookworks-source: form where supported"
              if declared else
              "copy it into the collection, or declare it in external-assets.yml so it is verified and materialized")
    return RenderPathError(f"{source}: {value!r} {why}; {remedy}")


def _spellings(value: str) -> list[str]:
    """Every way a renderer may turn this reference into a file name."""
    found = []
    for text in (value, unquote(value)):
        for name in (text, re.split(r"[?#]", text, maxsplit=1)[0]):
            for spelling in (name, name.replace("\\", "/")):
                if spelling and spelling not in found:
                    found.append(spelling)
    return found


def _locate(value: str, source: str, bases: dict[Path, tuple[Path, ...]], roots: tuple[Path, ...],
            *, declared: bool, suffixes: tuple[str, ...] = ("",)) -> Path | None:
    """First existing file for a reference, or None when it is merely absent.

    Every spelling is tried against every base. One that exists outside the
    allowed roots is refused even if another is fine, because the renderer may
    pick either.
    """
    located = None
    plausible = False
    for spelling in _spellings(value):
        if "\0" in spelling:
            raise _refuse(source, value, "contains a null byte", declared=declared)
        if Path(spelling).is_absolute() or spelling.startswith("~"):
            resolved = _resolve(Path(spelling).expanduser(), value, source)
            if not _within(resolved, roots):
                raise _refuse(source, value, "is an absolute path outside the allowed roots", declared=declared)
            plausible = True
            located = located or (resolved if resolved.is_file() else None)
            continue
        for base, allowed in bases.items():
            for suffix in suffixes:
                candidate = base / (spelling + suffix)
                if os.path.lexists(candidate):
                    resolved = _resolve(candidate, value, source)
                    if not _within(resolved, allowed):
                        raise _refuse(source, value, f"leaves the collection (resolves to {resolved})",
                                      declared=declared)
                    plausible = True
                    located = located or (resolved if resolved.is_file() else None)
                elif _within(Path(os.path.normpath(candidate)), allowed):
                    plausible = True
    if not plausible:
        raise _refuse(source, value, "leaves the collection by traversal", declared=declared)
    return located


def declared_file(collection: Path, book: Path, field: str, value: Any) -> Path | None:
    """Resolve a file named in book.yml, relative to the publication or the collection."""
    root = collection.resolve()
    source = f"{book / 'book.yml'}: {field}"
    text = str(value)
    if SCHEME.match(text):
        raise _refuse(source, text, "is not a file path", declared=True)
    return _locate(text, source, {(root / book).resolve(): (root,), root: (root,)}, (root,), declared=True)


def markdown_references(text: str) -> list[str]:
    """Images named in Markdown source, outside code. A quick check; builds use Pandoc's parse."""
    prose = MARKDOWN_CODE.sub("", re.sub(r"<!--.*?-->", "", text, flags=re.S))
    return [next(part for part in match if part) for match in MARKDOWN_IMAGE.findall(prose)]


def _css_references(text: str) -> list[str]:
    return [next(part for part in match if part) for match in CSS_URL.findall(text) if any(match)]


class _Html(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []
        self.style = False

    def handle_starttag(self, tag, attrs):
        self.style = tag == "style"
        self.found += _attribute_references(tag, [(name, value or "") for name, value in attrs])

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.style = False

    def handle_endtag(self, tag):
        self.style = False

    def handle_data(self, data):
        if self.style:
            self.found += _css_references(data)


def _attribute_references(tag: str, attributes: Iterable[tuple[str, str]]) -> list[str]:
    found = []
    for name, value in attributes:
        name = name.lower()
        if name in FILE_ATTRIBUTES or (name == "data" and tag == "object") or (
                name in ("href", "xlink:href") and tag in HREF_TAGS):
            found.append(value)
        elif name == "srcset" and not value.strip().lower().startswith("data:"):
            found += [part.split()[0] for part in value.split(",") if part.split()]
        elif "url(" in value.lower():
            found += _css_references(value)
    return found


def _plain(node: Any) -> Iterator[str]:
    """Each string or flattened inline text in a metadata value."""
    if isinstance(node, dict) and node.get("t") in ("MetaList",):
        for item in node["c"]:
            yield from _plain(item)
    elif isinstance(node, dict) and node.get("t") == "MetaString":
        yield node["c"]
    elif isinstance(node, dict) and node.get("t") in ("MetaInlines", "MetaBlocks"):
        words: list[str] = []

        def gather(part: Any) -> None:
            if isinstance(part, list):
                for item in part:
                    gather(item)
            elif isinstance(part, dict):
                if part.get("t") == "Str":
                    words.append(part["c"])
                elif part.get("t") in ("Space", "SoftBreak"):
                    words.append(" ")
                elif part.get("t") in ("Code", "RawInline"):
                    words.append(part["c"][1])
                else:
                    gather(part.get("c"))
        gather(node["c"])
        yield "".join(words)


def document_references(document: dict[str, Any]) -> list[tuple[str, str]]:
    """(kind, reference) for each file a renderer would open for a Pandoc JSON document."""
    found: list[tuple[str, str]] = []
    for key, value in (document.get("meta") or {}).items():
        if key in FILE_METADATA:
            found += [(f"metadata {key}", text) for text in _plain(value)]

    def walk(node: Any) -> None:
        if isinstance(node, list):
            if (len(node) == 3 and isinstance(node[0], str) and isinstance(node[1], list) and isinstance(node[2], list)
                    and all(isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, str) for v in pair)
                            for pair in node[2])):
                found.extend(("attribute", value) for value in _attribute_references("", node[2]))
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            kind, content = node.get("t"), node.get("c")
            if kind == "Image":
                found.append(("figure", content[2][0]))
            elif kind in ("RawInline", "RawBlock"):
                name, text = content
                if name.lower().startswith("html"):
                    parser = _Html()
                    parser.feed(text)
                    parser.close()
                    found.extend(("raw HTML", value) for value in parser.found)
                elif name.lower() in ("tex", "latex"):
                    found.extend(("raw LaTeX", part.strip())
                                 for match in [*TEX_FILE.findall(text), *TEX_BARE_INPUT.findall(text)]
                                 for part in match.split(","))
                return
            for value in node.values():
                walk(value)

    walk(document.get("meta"))
    walk(document.get("blocks"))
    return found


class RenderInputs:
    """Checks references for one publication against its collection and source workspaces."""

    def __init__(self, collection: Path, book: Path, documents: Iterable[Path] = ()) -> None:
        self.collection = collection.resolve()
        try:
            workspaces = list(load_asset_roots(local_config_path(self.collection)).values())
        except WorkspaceConfigError:
            workspaces = []  # An unreadable configuration authorizes nothing.
        override = os.environ.get("BOOKWORKS_SOURCE_ROOT")
        if override:
            workspaces.append(Path(override).expanduser().resolve())
        self.roots = (self.collection, *workspaces)
        folder = (self.collection / book).resolve()
        self.bases: dict[Path, tuple[Path, ...]] = {self.collection: self.roots}
        for base in (folder, *((self.collection / document).resolve().parent for document in documents)):
            self.bases.setdefault(base, self.roots)
        self.bases.setdefault(ENGINE_RESOURCES, (ENGINE_RESOURCES,))
        self._checked: set[Path] = set()

    def check(self, value: str, source: str, *, near: Path | None = None,
              suffixes: tuple[str, ...] = ("",)) -> Path | None:
        """Return the contained file, None for a remote or absent one, or raise RenderPathError."""
        value = value.strip()
        if not value or value.startswith("#"):
            return None
        scheme = SCHEME.match(value)
        if scheme:
            if scheme.group(1).lower() in NOT_FILES:
                return None
            raise _refuse(source, value, f"uses the unsupported {scheme.group(1)}: form", declared=False)
        bases = self.bases
        if near is not None:
            own = (ENGINE_RESOURCES,) if near.is_relative_to(ENGINE_RESOURCES) else self.roots
            bases = {near: own, **{base: allowed for base, allowed in self.bases.items() if base != near}}
        path = _locate(value, source, bases, self.roots, declared=False, suffixes=suffixes)
        if path is not None:
            self.check_contents(path, source)
        return path

    def check_contents(self, path: Path, source: str) -> None:
        """Follow the files an SVG or stylesheet names in turn."""
        kind = path.suffix.lower()
        if kind not in (".svg", ".svgz", ".css") or path in self._checked:
            return
        self._checked.add(path)
        nested = f"{source} -> {path.name}"
        references = (_css_references(path.read_text(encoding="utf-8", errors="replace")) if kind == ".css"
                      else _svg_references(path, nested))
        for value in references:
            self.check(value, nested, near=path.parent)

    def check_image(self, path: Path, source: str) -> Path:
        """An image the build places itself, such as chapter artwork."""
        resolved = _resolve(path, str(path), source)
        if not _within(resolved, self.roots):
            raise _refuse(source, str(path), f"leaves the collection (resolves to {resolved})", declared=False)
        self.check_contents(resolved, source)
        return path

    def check_manuscript(self, manuscript: Path, pandoc: str) -> int:
        """Check every file reference Pandoc finds in the merged manuscript."""
        document = json.loads(subprocess.check_output([pandoc, str(manuscript), "--to=json"]))
        references = document_references(document)
        problems = []
        for kind, value in references:
            suffixes = ("", ".tex", ".bib", ".pdf", ".png", ".jpg", ".jpeg", ".eps") if kind == "raw LaTeX" else ("",)
            try:
                self.check(value, f"{manuscript}: {kind}", suffixes=suffixes)
            except RenderPathError as error:
                problems.append(str(error))
        if problems:
            raise RenderPathError("\n".join(dict.fromkeys(problems)))
        return len(references)


def _svg_references(path: Path, source: str) -> list[str]:
    opener = gzip.open if path.suffix.lower() == ".svgz" else open
    try:
        with opener(path, "rb") as handle:
            data = handle.read(SVG_LIMIT + 1)
        if len(data) > SVG_LIMIT:
            raise RenderPathError(f"{source}: SVG is larger than {SVG_LIMIT} bytes")
        if b"<!ENTITY" in data or "<!ENTITY".encode("utf-16-le") in data or "<!ENTITY".encode("utf-16-be") in data:
            raise RenderPathError(f"{source}: SVG entity declarations are not accepted")
        root = ET.fromstring(data)
    except (OSError, EOFError, ET.ParseError, ValueError) as exc:
        if isinstance(exc, RenderPathError):
            raise
        raise RenderPathError(f"{source}: cannot inspect SVG: {exc}") from exc
    found = re.findall(r"<\?xml-stylesheet[^>]*?href\s*=\s*[\"']([^\"']+)", data.decode("utf-8", "replace"))
    for element in root.iter():
        if not isinstance(element.tag, str):
            continue
        tag = element.tag.rsplit("}", 1)[-1].lower()
        for name, value in element.attrib.items():
            if name.rsplit("}", 1)[-1] in ("href", "src") and tag != "a":
                found.append(value)
            elif "url(" in value.lower():
                found += _css_references(value)
        if tag == "style":
            found += _css_references("".join(element.itertext()))
    return found
