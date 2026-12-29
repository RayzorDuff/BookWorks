"""The synthetic examples are executable acceptance contracts (offline)."""
from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import yaml
from jsonschema import Draft202012Validator

ROOT = pathlib.Path(__file__).resolve().parents[2]
ATLAS = ROOT / "examples" / "property-atlas"
for entry in (ROOT, ROOT / "shared"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from providers import AcquisitionRequest, ProviderError, provider_registry  # noqa: E402


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


class CoverageTests(unittest.TestCase):
    def test_every_registered_operation_is_covered(self):
        rows = load(ROOT / "examples/coverage.yml")["providers"]
        registry = provider_registry()
        self.assertEqual(set(rows), set(registry))
        for name, provider in registry.items():
            self.assertEqual(set(rows[name]["operations"]), set(provider.supported_operations), name)
            for path in rows[name]["tests"]:
                self.assertTrue((ROOT / path).is_file(), path)
            for job in rows[name]["example_jobs"]:
                self.assertTrue((ROOT / job).is_file(), job)

    def test_every_engine_feature_row_points_at_real_files(self):
        for feature, row in load(ROOT / "examples/coverage.yml")["features"].items():
            for path in [row["example"], *row["tests"]]:
                self.assertTrue((ROOT / path).exists(), f"{feature}: {path}")


class ExampleJobTests(unittest.TestCase):
    def jobs(self):
        return [load(p) for p in sorted((ATLAS / "research/acquisition-queue/jobs").glob("*.yml"))]

    def test_jobs_match_the_schema(self):
        schema = load(ROOT / "shared/schemas/acquisition-job.schema.json")
        for job in self.jobs():
            Draft202012Validator(schema).validate(job)

    def test_dry_run_never_touches_the_network(self):
        def refuse(*args, **kwargs):
            raise AssertionError("dry run attempted network access")

        registry = provider_registry()
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch("urllib.request.urlopen", refuse), \
                mock.patch("socket.socket.connect", refuse):
            for job in self.jobs():
                request = AcquisitionRequest(job["id"], job["provider"], job["operation"],
                                             job["parameters"], pathlib.Path(directory), True)
                with self.subTest(job["id"]):
                    try:
                        registry[job["provider"]].execute(request)
                    except (ProviderError, ValueError):
                        pass  # A classified refusal of empty parameters is acceptable.


class EvidenceTests(unittest.TestCase):
    def test_source_assets_match_their_records(self):
        for collection in (ATLAS, ROOT / "examples/evidence"):
            for path in (collection / "catalogs/source-documents").glob("*.yml"):
                asset = load(path)["asset"]
                data = (collection / "sources" / asset["uri"].split("example-sources/")[1]).read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), asset["sha256"], path.name)
                self.assertEqual(len(data), asset["size_bytes"], path.name)


if __name__ == "__main__":
    unittest.main()
