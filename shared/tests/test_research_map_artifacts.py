from pathlib import Path
import hashlib
import importlib.util
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "research_map_artifacts",
    ROOT / "shared/scripts/research_map_artifacts.py",
)
artifacts = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(artifacts)


class ResearchMapArtifactTests(unittest.TestCase):
    def test_archive_revises_current_map_and_preserves_prior_hash(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "BookWorks"
            source = work / "research/example/maps/map.svg"
            source.parent.mkdir(parents=True)
            source.write_text("new rendering", encoding="utf-8")
            archive_parent = Path(temporary) / "Artifacts"
            current = archive_parent / "research-maps/example/maps/map.svg"
            current.parent.mkdir(parents=True)
            current.write_text("old rendering", encoding="utf-8")
            old_digest = hashlib.sha256(b"old rendering").hexdigest()

            original_root = artifacts.ROOT
            artifacts.ROOT = work
            try:
                self.assertEqual(artifacts.archive(False, str(archive_parent)), 0)
            finally:
                artifacts.ROOT = original_root

            self.assertEqual(current.read_text(encoding="utf-8"), "new rendering")
            revision = (
                archive_parent / "research-maps/_versions/example/maps/map.svg" / f"{old_digest}.svg"
            )
            self.assertEqual(revision.read_text(encoding="utf-8"), "old rendering")

    def test_materialize_ignores_revision_store(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "BookWorks"
            archive_parent = Path(temporary) / "Artifacts"
            current = archive_parent / "research-maps/example/maps/map.svg"
            current.parent.mkdir(parents=True)
            current.write_text("current rendering", encoding="utf-8")
            revision = archive_parent / "research-maps/_versions/example/maps/map.svg/old.svg"
            revision.parent.mkdir(parents=True)
            revision.write_text("old rendering", encoding="utf-8")

            original_root = artifacts.ROOT
            artifacts.ROOT = work
            try:
                self.assertEqual(artifacts.materialize(str(archive_parent)), 0)
            finally:
                artifacts.ROOT = original_root

            restored = work / "research/example/maps/map.svg"
            self.assertEqual(restored.read_text(encoding="utf-8"), "current rendering")
            self.assertFalse((work / "research/_versions").exists())


if __name__ == "__main__":
    unittest.main()
