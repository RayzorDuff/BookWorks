"""Offline regression checks for BookWorks human-readable documentation (#4)."""
from __future__ import annotations

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
DOCS_DIR = ROOT / "docs"

DOC_FILES = [
    ROOT / "README.md",
    ROOT / "CONTRIBUTING.md",
    ROOT / "SECURITY.md",
    ROOT / "AGENTS.md",
    ROOT / "CHANGELOG.md",
    ROOT / "THIRD_PARTY_NOTICES.md",
    ROOT / "examples" / "README.md",
    ROOT / "examples" / "minimal-collection" / "README.md",
    ROOT / "shared" / "styles" / "README.md",
    ROOT / "integrations" / "canva-app" / "README.md",
]

LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
MAKE_TARGET_RE = re.compile(r"^([A-Za-z0-9_.-]+(?:\s+[A-Za-z0-9_.-]+)*):", re.MULTILINE)
DOC_MAKE_CMD_RE = re.compile(r"^\s*make\s+([a-z][a-z0-9-]+)\b", re.MULTILINE)
PLACEHOLDER_RE = re.compile(r"(?:\bTODO\b|\bTBD\b|\bFIXME\b)", re.IGNORECASE)


def _declared_targets(makefile: Path) -> set[str]:
    targets: set[str] = set()
    for line in makefile.read_text(encoding="utf-8").splitlines():
        if line.startswith(("\t", "#", ".", " ")):
            continue
        if ":" in line and not line.split(":", 1)[0].strip().startswith(("if", "else", "endif")):
            lhs = line.split(":", 1)[0]
            if "=" in lhs:
                continue
            for token in lhs.split():
                if re.fullmatch(r"[A-Za-z0-9_.-]+", token):
                    targets.add(token)
    return targets


class DocumentationIntegrityTests(unittest.TestCase):
    def test_all_docs_guides_are_indexed_in_docs_readme(self) -> None:
        index = (DOCS_DIR / "README.md").read_text(encoding="utf-8")
        guides = sorted(p.name for p in DOCS_DIR.glob("*.md") if p.name != "README.md")
        self.assertGreaterEqual(len(guides), 10)
        for guide in guides:
            with self.subTest(guide=guide):
                self.assertIn(f"({guide})", index, f"docs/{guide} is not linked from docs/README.md")

    def test_all_local_markdown_links_resolve_to_existing_files(self) -> None:
        files = [*DOC_FILES, *sorted(DOCS_DIR.glob("*.md"))]
        for doc in files:
            text = doc.read_text(encoding="utf-8")
            for raw_target in LINK_RE.findall(text):
                target = raw_target.strip()
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                target_path = target.split("#", 1)[0]
                if not target_path:
                    continue
                resolved = (doc.parent / target_path).resolve()
                with self.subTest(doc=doc.relative_to(ROOT).as_posix(), link=target):
                    self.assertTrue(
                        resolved.exists(),
                        f"Broken relative link {target!r} in {doc.relative_to(ROOT)}",
                    )

    def test_documented_make_targets_exist_in_root_or_collection_makefile(self) -> None:
        known_targets = _declared_targets(ROOT / "Makefile") | _declared_targets(ROOT / "collection.mk")
        files = [*DOC_FILES, *sorted(DOCS_DIR.glob("*.md"))]
        for doc in files:
            text = doc.read_text(encoding="utf-8")
            for match in DOC_MAKE_CMD_RE.finditer(text):
                target = match.group(1)
                if target in {"-C"}:
                    continue
                with self.subTest(doc=doc.relative_to(ROOT).as_posix(), target=target):
                    self.assertIn(
                        target,
                        known_targets,
                        f"Documented 'make {target}' in {doc.relative_to(ROOT)} not found in Makefile or collection.mk",
                    )

    def test_public_docs_contain_no_placeholder_markers(self) -> None:
        files = [f for f in [*DOC_FILES, *sorted(DOCS_DIR.glob("*.md"))] if f.name != "RELEASING.md"]
        for doc in files:
            text = doc.read_text(encoding="utf-8")
            with self.subTest(doc=doc.relative_to(ROOT).as_posix()):
                self.assertIsNone(PLACEHOLDER_RE.search(text))


if __name__ == "__main__":
    unittest.main()
