from pathlib import Path
import tempfile
import unittest

import yaml

from shared.scripts.validate_operative_provision_references import validate


class OperativeProvisionReferenceTests(unittest.TestCase):
    def write_yaml(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(value, sort_keys=False), encoding="utf-8")

    def fixture(self, citation_id="source-one", source_path="catalogs/source-documents/source-one.yml"):
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        provisions = root / "catalogs/operative-provisions"
        sources = root / "catalogs/source-documents"
        self.write_yaml(sources / "source-one.yml", {
            "id": "source-one", "record_type": "source_document",
        })
        self.write_yaml(provisions / "provision.yml", {
            "id": "provision", "record_type": "operative_provision",
            "sources": [{"path": source_path}],
            "extraction": {"source_paths": [source_path]},
            "facts": {"authority": {"citations": [{"source_document_id": citation_id}]}},
        })
        return temporary, root, provisions, sources

    def test_repository_references_resolve(self):
        self.assertEqual(validate(), [])

    def test_unknown_citation_is_reported(self):
        temporary, root, provisions, sources = self.fixture(citation_id="missing")
        with temporary:
            errors = validate(provisions, sources, root)
        self.assertTrue(any("does not resolve" in error for error in errors))

    def test_missing_catalog_path_is_reported(self):
        temporary, root, provisions, sources = self.fixture(
            source_path="catalogs/source-documents/missing.yml"
        )
        with temporary:
            errors = validate(provisions, sources, root)
        self.assertTrue(any("source path does not exist" in error for error in errors))

    def test_citation_must_be_declared_as_a_source(self):
        temporary, root, provisions, sources = self.fixture()
        with temporary:
            self.write_yaml(sources / "source-two.yml", {
                "id": "source-two", "record_type": "source_document",
            })
            provision = yaml.safe_load((provisions / "provision.yml").read_text())
            provision["facts"]["authority"]["citations"][0]["source_document_id"] = "source-two"
            self.write_yaml(provisions / "provision.yml", provision)
            errors = validate(provisions, sources, root)
        self.assertTrue(any("absent from sources" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
