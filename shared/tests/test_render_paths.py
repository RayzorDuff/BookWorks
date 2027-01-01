"""Renderer inputs stay inside the collection or a configured workspace (#8).

Invented collections and files only. Each class of asset is tried by traversal,
by absolute path, by symlink and by nested symlink, next to a valid in-root file.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "shared" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from engine_context import CollectionError  # noqa: E402
import build_composite  # noqa: E402
import publication_assets  # noqa: E402
import render_paths  # noqa: E402
from render_paths import RenderInputs, RenderPathError, declared_file, markdown_references  # noqa: E402

PANDOC = shutil.which("pandoc")
BOOK = Path("publications/field-notes")
SECRET = "SYNTHETIC-OUTSIDE-CONTENT"


class RenderPathCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        self.root = self.tmp / "collection"
        shutil.copytree(ROOT / "examples/minimal-collection", self.root,
                        ignore=shutil.ignore_patterns("build", "output", ".bookworks.local.yml"))
        self.book = self.root / BOOK
        self.images = self.book / "assets/images"
        self.images.mkdir(parents=True)
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        for folder in (self.images, self.outside):
            Image.new("RGB", (8, 8), (10, 120, 60)).save(folder / "map.png")
        (self.outside / "secret.svg").write_text(f'<svg xmlns="http://www.w3.org/2000/svg"><text>{SECRET}</text></svg>')
        (self.images / "link.png").symlink_to(self.outside / "map.png")
        (self.images / "folder").symlink_to(self.outside)
        (self.images / "hop.png").symlink_to(self.images / "link.png")
        (self.images / "dangling.png").symlink_to(self.outside / "absent.png")
        (self.images / "loop.png").symlink_to(self.images / "loop.png")
        (self.images / "alias.png").symlink_to("map.png")
        environment = {key: value for key, value in os.environ.items() if not key.startswith("BOOKWORKS_")}
        patch = mock.patch.dict(os.environ, environment, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    @property
    def escapes(self):
        here = (BOOK / "assets/images").as_posix()
        return {
            "traversal": "../outside/map.png",
            "traversal to an absent file": "../../../../../../outside/absent.png",
            "encoded traversal": "%2e%2e/outside/map.png",
            "backslash traversal": "..\\outside\\map.png",
            "absolute": str(self.outside / "map.png"),
            "double-slash absolute": "/" + str(self.outside / "map.png"),
            "file URL": f"file://{self.outside}/map.png",
            "symlink": f"{here}/link.png",
            "symlinked folder": f"{here}/folder/map.png",
            "nested symlink": f"{here}/hop.png",
            "dangling symlink": f"{here}/dangling.png",
            "symlink loop": f"{here}/loop.png",
            "publication-relative symlink": "assets/images/link.png",
            "query string": f"{here}/link.png?size=1",
        }

    def inputs(self):
        return RenderInputs(self.root, BOOK, [BOOK / "chapters/01-observations.md"])

    def configure(self, text):
        (self.root / ".bookworks.local.yml").write_text(text)

    def edit(self, **changes):
        path = self.book / "book.yml"
        data = {**yaml.safe_load(path.read_text()), **changes}
        path.write_text(yaml.safe_dump(data))

    def chapter(self, text):
        (self.book / "chapters/01-observations.md").write_text("# Notes\n\n" + text + "\n")

    def run_script(self, name, *args, env=None):
        return subprocess.run([sys.executable, str(SCRIPTS / name), *args], cwd=self.root, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **(env or {})})


class ReferencePolicyTests(RenderPathCase):
    def test_every_escape_is_refused_with_the_reference_and_a_remedy(self):
        for name, value in self.escapes.items():
            with self.subTest(name), self.assertRaises(RenderPathError) as caught:
                self.inputs().check(value, "chapter: figure")
            self.assertIn("chapter: figure", str(caught.exception))

    def test_valid_files_resolve(self):
        here = (BOOK / "assets/images").as_posix()
        expected = (self.images / "map.png").resolve()
        for value in (f"{here}/map.png", "assets/images/map.png", "../assets/images/map.png",
                      f"{here}/alias.png", f"{here}/../images/map.png", str(self.images / "map.png")):
            with self.subTest(value):
                self.assertEqual(self.inputs().check(value, "figure"), expected)

    def test_remote_inline_and_absent_references_are_not_files(self):
        for value in ("https://example.org/a.png", "data:image/png;base64,AA==", "#note", "", "assets/images/none.png"):
            with self.subTest(value):
                self.assertIsNone(self.inputs().check(value, "figure"))

    def test_configured_workspace_is_allowed_and_others_are_not(self):
        workspace = self.tmp / "workspace"
        workspace.mkdir()
        shutil.copy(self.images / "map.png", workspace / "plat.png")
        (self.images / "plat.png").symlink_to(workspace / "plat.png")
        value = (BOOK / "assets/images/plat.png").as_posix()
        for reference in (value, str(workspace / "plat.png")):
            with self.subTest(reference), self.assertRaises(RenderPathError):
                self.inputs().check(reference, "figure")
        self.configure(f'asset_roots:\n  example-sources: "{workspace}"\n')
        for reference in (value, str(workspace / "plat.png")):
            self.assertEqual(self.inputs().check(reference, "figure"), workspace / "plat.png")
        (workspace / "out.png").symlink_to(self.outside / "map.png")
        for reference in (str(workspace / "out.png"), str(self.outside / "map.png"), f"{workspace}/../outside/map.png"):
            with self.subTest(reference), self.assertRaises(RenderPathError):
                self.inputs().check(reference, "figure")

    def test_invalid_local_configuration_authorizes_nothing(self):
        self.configure("asset_roots:\n  example-sources: relative/path\n")
        self.assertEqual(self.inputs().roots, (self.root,))

    def test_svg_and_css_are_followed(self):
        svg = '<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/1999/xlink">{}</svg>'
        link = "link.png"
        for name, body in {
            "href": svg.format(f'<image href="{link}"/>'),
            "xlink": svg.format(f'<image x:href="{self.outside}/map.png"/>'),
            "use": svg.format(f'<use href="{self.outside}/secret.svg#a"/>'),
            "paint": svg.format(f'<rect fill="url({self.outside}/secret.svg#a)"/>'),
            "style": svg.format(f'<style>@import "{self.outside}/x.css";</style>'),
            "stylesheet": f'<?xml-stylesheet href="{self.outside}/x.css"?>' + svg.format(""),
            "entity": f'<!DOCTYPE svg [<!ENTITY e SYSTEM "file://{self.outside}/secret.svg">]>' + svg.format("&e;"),
            "malformed": "<svg",
        }.items():
            (self.images / "drawing.svg").write_text(body)
            with self.subTest(name), self.assertRaises(RenderPathError):
                self.inputs().check("assets/images/drawing.svg", "figure")
        (self.images / "drawing.svg").write_text(svg.format(
            '<image href="map.png"/><a href="../../anywhere.html"><rect fill="url(#g)"/></a>'))
        self.assertIsNotNone(self.inputs().check("assets/images/drawing.svg", "figure"))
        (self.book / "page.css").write_text(f"body {{ background: url('{self.outside}/map.png') }}")
        with self.assertRaises(RenderPathError):
            self.inputs().check("page.css", "stylesheet")

    def test_markdown_scan_ignores_code_and_comments(self):
        text = "![a](one.png)\n\n`![b](../x.png)`\n\n```\n![c](/y.png)\n```\n\n<!-- ![d](/z.png) -->\n<img src='two.png'>\n![e](<three four.png>)"
        self.assertEqual(markdown_references(text), ["one.png", "two.png", "three four.png"])


class DeclaredFileTests(RenderPathCase):
    """Cover, logo, bibliography and both registries share one rule."""

    FIELDS = ("cover_image", "presentation.cover_logo", "bibliography", "figure_registry", "table_registry")

    def test_escapes_are_refused_for_every_field(self):
        for field in self.FIELDS:
            for name, value in {**self.escapes, "traversal": "../../../outside/map.png"}.items():
                if name == "symlink loop":
                    value = "assets/images/loop.png"
                with self.subTest(field=field, name=name), self.assertRaises(RenderPathError):
                    declared_file(self.root, BOOK, field, value)

    def test_valid_publication_and_collection_paths(self):
        (self.root / "references").mkdir()
        (self.root / "references/sources.md").write_text("# Sources\n")
        for value in ("assets/images/map.png", "references/sources.md", "../../references/sources.md",
                      str(self.images / "map.png")):
            self.assertTrue(declared_file(self.root, BOOK, "bibliography", value).is_file(), value)
        self.assertIsNone(declared_file(self.root, BOOK, "bibliography", "references/absent.md"))

    def test_a_workspace_link_is_not_enough_for_a_declared_file(self):
        self.configure(f'asset_roots:\n  example-sources: "{self.outside}"\n')
        with self.assertRaises(RenderPathError):
            declared_file(self.root, BOOK, "cover_image", "assets/images/link.png")

    def test_validation_reports_each_field_and_figure(self):
        bad = "assets/images/link.png"
        self.edit(cover_image=bad, presentation={"cover_logo": bad}, bibliography=[bad],
                  figure_registry=bad, table_registry=bad)
        self.chapter(f"![Map]({bad})")
        result = self.run_script("validate_books.py")
        self.assertNotEqual(result.returncode, 0)
        for field in (*self.FIELDS, "figure:"):
            self.assertRegex(result.stdout, f"{field}.*leaves the collection" if field != "figure:" else
                             "figure: 'assets/images/link.png' leaves the collection")
        good = "assets/images/map.png"
        self.edit(cover_image=good, presentation={"cover_logo": good}, bibliography=[good],
                  figure_registry=good, table_registry=good)
        self.chapter(f"![Map]({good})")
        result = self.run_script("validate_books.py")
        self.assertEqual(result.returncode, 0, result.stdout)


class DiscoveryTests(RenderPathCase):
    def test_asset_verification_reports_an_escaping_image(self):
        self.chapter("![Map](assets/images/link.png)\n\n![Map](assets/images/map.png)")
        archive = publication_assets.Archive(self.root)
        status = {Path(row["path"]).name: row["status"]
                  for row in publication_assets.survey(self.root, archive, BOOK.as_posix())}
        self.assertEqual((status["link.png"], status["map.png"]), ("unsafe", "present"))
        result = self.run_script("publication_assets.py", "verify", "--book", BOOK.as_posix())
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("UNSAFE: publications/field-notes/assets/images/link.png", result.stdout)

    def test_composites_cannot_name_a_publication_elsewhere(self):
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.root)
        with self.assertRaises(CollectionError):
            build_composite.component({"slug": "../../outside"}, "default")
        with self.assertRaises(CollectionError):
            build_composite.destination({"slug": "../../../outside"}, "default")


@unittest.skipUnless(PANDOC, "pandoc is required")
class ManuscriptTests(RenderPathCase):
    """Pandoc's own parse finds references that a pattern over Markdown would miss."""

    def check(self, text):
        manuscript = self.root / "build/book.md"
        manuscript.parent.mkdir(exist_ok=True)
        manuscript.write_text(text + "\n")
        return self.inputs().check_manuscript(manuscript, PANDOC)

    def spellings(self, value):
        return {
            "inline": f"![x](<{value}>)",
            "titled": f'![x](<{value}> "Title")',
            "reference": f"![x][r]\n\n[r]: <{value}>",
            "raw img": f'<img alt="x" src="{value}">',
            "unquoted img": f"text <img src={value}> text",
            "srcset": f'<img srcset="{value} 2x">',
            "object": f'<object data="{value}"></object>',
            "link": f'<link rel="stylesheet" href="{value}">',
            "inline svg": f'<svg><image href="{value}"/></svg>',
            "style block": f"<style>\np {{ background: url({value}) }}\n</style>",
            "style attribute": f"::: {{style=\"background:url('{value}')\"}}\nx\n:::",
            "slide attribute": f'::: {{data-background-image="{value}"}}\nx\n:::',
            "table cell": f"| a |\n|---|\n| ![x](<{value}>) |",
            "css metadata": f"---\ncss: '{value}'\n---\n\ntext",
            "late metadata": f"text\n\n---\nbibliography: ['{value}']\n---\n\ntext",
            "raw header": f"---\nheader-includes: |\n  <script src=\"{value}\"></script>\n---\n\ntext",
            "includegraphics": f"\\includegraphics[width=1in]{{{value}}}",
            "raw latex block": f"```{{=latex}}\n\\input{{{value}}}\n```",
        }

    def test_all_constructs_refuse_an_escape_and_accept_a_contained_file(self):
        bad, good = ((BOOK / "assets/images" / name).as_posix() for name in ("link.png", "map.png"))
        for (name, escaping), contained in zip(self.spellings(bad).items(), self.spellings(good).values()):
            with self.subTest(name):
                with self.assertRaisesRegex(RenderPathError, "leaves the collection"):
                    self.check(escaping)
                self.assertGreaterEqual(self.check(contained), 1)

    def test_links_and_code_are_not_inputs(self):
        self.assertEqual(self.check("[x](../../outside/map.png)\n\n`![x](/etc/none.png)`\n\n"
                                    '<a href="../../outside/map.png">x</a>'), 0)

    def test_every_problem_is_listed(self):
        with self.assertRaises(RenderPathError) as caught:
            self.check("![a](../outside/map.png)\n\n![b](publications/field-notes/assets/images/link.png)")
        self.assertEqual(len(str(caught.exception).splitlines()), 2)


@unittest.skipUnless(PANDOC, "pandoc is required")
class BuildTests(RenderPathCase):
    """No output is written, whichever renderer was requested."""

    def build(self, **env):
        return self.run_script("build_book.py", BOOK.as_posix(), env=env)

    def assertRefused(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("Unsafe render input", result.stdout)
        self.assertNotIn("Traceback", result.stdout)
        self.assertEqual([p.name for p in (self.book / "output").glob("field-notes.*")], [])

    def test_all_renderers_refuse_the_same_figure(self):
        link = (BOOK / "assets/images/link.png").as_posix()
        self.chapter(f"![Map]({link})")
        for kind, env in (("html", {}), ("docx", {}), ("pdf", {}), ("pdf", {"BOOKWORKS_PDF_BACKEND": "latex"})):
            with self.subTest(kind=kind, **env):
                self.edit(outputs={kind: True})
                self.assertRefused(self.build(**env))
        # A draft may lack assets. That never admits an unsafe one.
        self.assertRefused(self.build(BOOKWORKS_ALLOW_MISSING_ASSETS="1"))

    def test_adapter_output_is_checked(self):
        (self.book / "adapter.py").write_text(
            f"def transform_chapter(text, data):\n    return text + '\\n\\n<img src={self.outside}/map.png>\\n'\n")
        self.edit(build_options={"manifest_adapter": "adapter.py"})
        self.assertRefused(self.build())

    def test_declared_files_chapter_art_and_archived_cover_are_checked(self):
        link = "assets/images/link.png"
        for name, change in {"cover": {"cover_image": link}, "logo": {"presentation": {"cover_logo": link}},
                             "bibliography": {"bibliography": [link]}, "tables": {"table_registry": link}}.items():
            original = (self.book / "book.yml").read_text()
            with self.subTest(name):
                self.edit(**change)
                self.assertRefused(self.build())
            (self.book / "book.yml").write_text(original)
        art = self.images / "chapter-art"
        art.mkdir()
        (art / "notes.png").symlink_to(self.outside / "map.png")
        self.assertRefused(self.build())
        shutil.rmtree(art)
        workspace = self.tmp / "art"
        (workspace / "canva/chapter-art/field-notes").mkdir(parents=True)
        (workspace / "canva/chapter-art/field-notes/cover.png").symlink_to(self.outside / "map.png")
        self.configure(f'asset_roots:\n  canva: "{workspace}"\n')
        self.assertRefused(self.build())

    def test_contained_and_workspace_figures_build(self):
        workspace = self.tmp / "workspace"
        workspace.mkdir()
        Image.new("RGB", (9, 9), (200, 30, 30)).save(workspace / "plat.png")
        (self.images / "plat.png").symlink_to(workspace / "plat.png")
        self.configure(f'asset_roots:\n  example-sources: "{workspace}"\n')
        here = (BOOK / "assets/images").as_posix()
        self.chapter(f"![Map]({here}/map.png)\n\n![Plat]({here}/plat.png)")
        self.edit(cover_image="assets/images/map.png", outputs={"html": True, "docx": True})
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stdout)
        html = (self.book / "output/field-notes.html").read_text()
        self.assertEqual(html.count('src="data:image/'), 3)
        self.assertTrue((self.book / "output/field-notes.docx").is_file())


if __name__ == "__main__":
    unittest.main()
