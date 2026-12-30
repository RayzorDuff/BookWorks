"""Synthetic offline regression tests for staged provider reconstruction (#2)."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

from jsonschema import Draft202012Validator
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "shared" / "scripts"
SCHEMA_PATH = ROOT / "shared" / "schemas" / "reproducibility-receipt.schema.json"
for candidate in (SCRIPTS, ROOT / "shared", ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

import reconstruct_provider_data as rpd  # noqa: E402
from providers.base import (  # noqa: E402
    AcquisitionProvider,
    AcquisitionRequest,
    AcquisitionResult,
    ProviderSchemaError,
)


def _tiny_png(rgb: tuple[int, int, int]) -> bytes:
    """Create a minimal valid 1x1 RGB PNG byte sequence without external dependencies."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    raw_scanline = b"\x00" + bytes(rgb)
    idat = zlib.compress(raw_scanline)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


class SyntheticDataProvider(AcquisitionProvider):
    name = "synthetic-elevation"
    version = "1"
    supported_operations = ("query_point",)

    def __init__(self, payload: dict, *, fail_schema: bool = False) -> None:
        self.payload = payload
        self.fail_schema = fail_schema
        self.calls: list[AcquisitionRequest] = []

    def query_point(self, request: AcquisitionRequest) -> AcquisitionResult:
        self.calls.append(request)
        if self.fail_schema:
            raise ProviderSchemaError("upstream response missing elevation key")
        out = request.archive_root / "elevation.json"
        out.write_text(json.dumps(self.payload, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        return AcquisitionResult(status="completed", message="ok", artifacts=[out])


class SyntheticImageryProvider(AcquisitionProvider):
    name = "synthetic-imagery"
    version = "2"
    supported_operations = ("query_bbox",)

    def __init__(self, png_bytes: bytes) -> None:
        self.png_bytes = png_bytes
        self.calls: list[AcquisitionRequest] = []

    def query_bbox(self, request: AcquisitionRequest) -> AcquisitionResult:
        self.calls.append(request)
        out = request.archive_root / "tile.png"
        out.write_bytes(self.png_bytes)
        return AcquisitionResult(status="completed", message="ok", artifacts=[out])


class EscapingProvider(AcquisitionProvider):
    name = "escaping-provider"
    version = "1"
    supported_operations = ("query_point",)

    def __init__(self, outside_file: Path) -> None:
        self.outside_file = outside_file

    def query_point(self, request: AcquisitionRequest) -> AcquisitionResult:
        return AcquisitionResult(status="completed", message="escaped", artifacts=[self.outside_file])


class ProviderReconstructionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.staging = self.base / "staging"
        self.protected = self.base / "existing-archive"
        self.protected.mkdir()
        self.schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.validator = Draft202012Validator(self.schema)

    def _assert_valid_receipt(self, receipt: dict) -> None:
        errors = list(self.validator.iter_errors(receipt))
        self.assertEqual(errors, [], [e.message for e in errors])

    def test_classification_distinguishes_all_four_record_types(self) -> None:
        data_provider = SyntheticDataProvider({"elevation_m": 1520.5})
        providers = {"synthetic-elevation": data_provider}

        cls_orig, _ = rpd.classify_source_record(
            {"id": "j1", "record_type": "acquisition_job", "provider": "gmail", "operation": "acquire_messages", "parameters": {}},
            registered_providers=providers,
        )
        self.assertEqual(cls_orig, "original")

        cls_repro, _ = rpd.classify_source_record(
            {
                "id": "j2",
                "record_type": "acquisition_job",
                "provider": "synthetic-elevation",
                "operation": "query_point",
                "parameters": {"point": [-105.0, 40.0]},
            },
            registered_providers=providers,
        )
        self.assertEqual(cls_repro, "provider_reproducible")

        cls_gen, _ = rpd.classify_source_record(
            {
                "id": "doc-map",
                "record_type": "source_document",
                "provenance": {"intake_method": "generate_property_parcel_context_maps.py"},
                "facts": {"document_type": "generated_map"},
            },
            registered_providers=providers,
        )
        self.assertEqual(cls_gen, "generated")

        cls_unres, _ = rpd.classify_source_record(
            {"id": "j3", "record_type": "acquisition_job", "provider": "retired-portal", "operation": "download_map", "parameters": {}},
            registered_providers=providers,
        )
        self.assertEqual(cls_unres, "unresolved")

    def test_dry_run_and_live_approval_gate(self) -> None:
        data_provider = SyntheticDataProvider({"elevation_m": 1520.5})
        providers = {"synthetic-elevation": data_provider}
        targets = [
            rpd.ReconstructionTarget(
                record_id="elev-1",
                classification="provider_reproducible",
                provider="synthetic-elevation",
                operation="query_point",
                parameters={"point": [-105.0, 40.0]},
            ),
            rpd.ReconstructionTarget(
                record_id="orig-1",
                classification="original",
                provider="gmail",
                operation="acquire_messages",
            ),
        ]

        # Dry-run makes zero provider calls and writes nothing to staging.
        dry = rpd.reconstruct_stage(
            targets,
            staging_root=self.staging,
            protected_roots=[self.protected],
            execute=False,
            providers=providers,
            synthetic_mode=True,
        )
        self.assertEqual(dry["mode"], "dry_run")
        self.assertEqual(data_provider.calls, [])
        self.assertEqual(dry["counts_by_status"]["dry_run_planned"], 1)
        self.assertEqual(dry["counts_by_status"]["skipped_non_reproducible"], 1)
        self.assertFalse(self.staging.exists())
        for receipt in dry["receipts"]:
            self._assert_valid_receipt(receipt)

        # Live execution without explicit approve_live fails closed.
        with self.assertRaisesRegex(rpd.ReconstructionError, "explicit operator approval"):
            rpd.reconstruct_stage(
                targets,
                staging_root=self.staging,
                protected_roots=[self.protected],
                execute=True,
                approve_live=False,
                synthetic_mode=False,
                providers=providers,
            )

    def test_reconstructs_data_and_imagery_distinguishes_exact_vs_upstream_changed_and_is_idempotent(self) -> None:
        baseline_json = {"elevation_m": 1520.5, "datum": "NAVD88"}
        baseline_json_bytes = (json.dumps(baseline_json, sort_keys=True, indent=2) + "\n").encode("utf-8")
        baseline_json_sha = hashlib.sha256(baseline_json_bytes).hexdigest()

        baseline_png = _tiny_png((20, 120, 40))
        baseline_png_sha = hashlib.sha256(baseline_png).hexdigest()
        updated_png = _tiny_png((30, 130, 50))

        data_provider = SyntheticDataProvider(baseline_json)
        img_provider = SyntheticImageryProvider(updated_png)
        providers = {
            "synthetic-elevation": data_provider,
            "synthetic-imagery": img_provider,
        }
        sleeps: list[float] = []
        targets = [
            rpd.ReconstructionTarget(
                record_id="orig-correspondence",
                classification="original",
                notes=("Retained unchanged.",),
            ),
            rpd.ReconstructionTarget(
                record_id="data-exact",
                classification="provider_reproducible",
                provider="synthetic-elevation",
                operation="query_point",
                parameters={"point": [-105.0, 40.0]},
                expected_sha256=baseline_json_sha,
                expected_snapshot=baseline_json,
                rights_and_attribution={
                    "license": "CC0-1.0",
                    "attribution": "Synthetic Elevation Fixture",
                    "redistribution_allowed": True,
                },
            ),
            rpd.ReconstructionTarget(
                record_id="imagery-revised",
                classification="provider_reproducible",
                provider="synthetic-imagery",
                operation="query_bbox",
                parameters={"bbox": [-105.1, 40.0, -105.0, 40.1]},
                expected_sha256=baseline_png_sha,
                rights_and_attribution={
                    "license": "Public domain (synthetic fixture)",
                    "attribution": "Synthetic Imagery Fixture",
                    "redistribution_allowed": True,
                },
            ),
        ]

        report = rpd.reconstruct_stage(
            targets,
            staging_root=self.staging,
            protected_roots=[self.protected],
            execute=True,
            providers=providers,
            synthetic_mode=True,
            bounds=rpd.ExecutionBounds(max_items=5, max_bytes=1024 * 1024, max_seconds=30.0, min_interval_seconds=0.25),
            now_factory=lambda: datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc),
            sleep_fn=sleeps.append,
        )
        self.assertEqual(report["counts_by_status"]["skipped_non_reproducible"], 1)
        self.assertEqual(report["counts_by_status"]["verified_exact"], 1)
        self.assertEqual(report["counts_by_status"]["upstream_changed"], 1)
        self.assertEqual(sleeps, [0.25])  # rate limiting applied between provider calls
        for receipt in report["receipts"]:
            self._assert_valid_receipt(receipt)

        # Idempotent re-run must reuse verified outputs with ZERO new provider calls!
        data_provider.calls.clear()
        img_provider.calls.clear()
        second = rpd.reconstruct_stage(
            targets,
            staging_root=self.staging,
            protected_roots=[self.protected],
            execute=True,
            providers=providers,
            synthetic_mode=True,
            sleep_fn=sleeps.append,
        )
        self.assertEqual(data_provider.calls, [])
        self.assertEqual(img_provider.calls, [])
        self.assertEqual(second["usage"]["idempotent_reused"], 2)
        self.assertEqual(second["counts_by_status"]["verified_exact"], 1)
        self.assertEqual(second["counts_by_status"]["upstream_changed"], 1)

    def test_enforces_containment_non_overwrite_bounds_and_schema_failures(self) -> None:
        # 1. Refuses staging overlapping protected archive root.
        with self.assertRaisesRegex(rpd.ReconstructionError, "overlaps protected source archive"):
            rpd.reconstruct_stage(
                [],
                staging_root=self.protected / "sub",
                protected_roots=[self.protected],
                execute=False,
                synthetic_mode=True,
            )

        # 2. Escaping provider artifact fails closed without escaping staging.
        outside = self.base / "outside.json"
        outside.write_text('{"secret": true}\n', encoding="utf-8")
        escaping = EscapingProvider(outside)
        broken = SyntheticDataProvider({}, fail_schema=True)
        oversized = SyntheticImageryProvider(_tiny_png((1, 2, 3)) + b"\x00" * 512)
        providers = {
            "escaping-provider": escaping,
            "synthetic-elevation": broken,
            "synthetic-imagery": oversized,
        }
        targets = [
            rpd.ReconstructionTarget(
                record_id="escape-case",
                classification="provider_reproducible",
                provider="escaping-provider",
                operation="query_point",
            ),
            rpd.ReconstructionTarget(
                record_id="schema-fail",
                classification="provider_reproducible",
                provider="synthetic-elevation",
                operation="query_point",
            ),
            rpd.ReconstructionTarget(
                record_id="byte-limit-fail",
                classification="provider_reproducible",
                provider="synthetic-imagery",
                operation="query_bbox",
            ),
        ]
        report = rpd.reconstruct_stage(
            targets,
            staging_root=self.staging,
            protected_roots=[self.protected],
            execute=True,
            providers=providers,
            synthetic_mode=True,
            bounds=rpd.ExecutionBounds(max_items=5, max_bytes=128, max_seconds=30.0, min_interval_seconds=0.0),
        )
        self.assertEqual(report["counts_by_status"]["failed"], 3)
        by_id = {r["record_id"]: r for r in report["receipts"]}
        self.assertIn("escapes staging boundary", by_id["escape-case"]["error"])
        self.assertIn("layout/schema changed", by_id["schema-fail"]["error"])
        self.assertIn("byte limit exceeded", by_id["byte-limit-fail"]["error"])
        for receipt in report["receipts"]:
            self._assert_valid_receipt(receipt)

    def test_cli_dry_run_on_synthetic_example_jobs(self) -> None:
        jobs_dir = ROOT / "examples" / "property-atlas" / "research" / "acquisition-queue" / "jobs"
        report_file = self.base / "cli-report.json"
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "reconstruct_provider_data.py"),
                "--jobs-dir",
                str(jobs_dir),
                "--staging-root",
                str(self.staging),
                "--max-items",
                "5",
                "--report",
                str(report_file),
                "--json",
            ],
            cwd=ROOT / "examples" / "property-atlas",
            capture_output=True,
            text=True,
        )
        # Note: max_items=5 intentionally leaves remaining jobs marked failed/item-limit or planned;
        # use max-items 200 to confirm a clean full dry run over all synthetic example jobs.
        proc_all = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "reconstruct_provider_data.py"),
                "--jobs-dir",
                str(jobs_dir),
                "--staging-root",
                str(self.staging),
                "--max-items",
                "200",
                "--report",
                str(report_file),
                "--json",
            ],
            cwd=ROOT / "examples" / "property-atlas",
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_all.returncode, 0, proc_all.stderr)
        parsed = json.loads(proc_all.stdout)
        self.assertEqual(parsed["mode"], "dry_run")
        self.assertGreater(parsed["counts_by_classification"]["provider_reproducible"], 0)
        self.assertGreater(parsed["counts_by_classification"]["original"], 0)
        self.assertEqual(parsed["counts_by_status"].get("failed", 0), 0)
        self.assertTrue(report_file.is_file())
        self.assertFalse(self.staging.exists())


if __name__ == "__main__":
    unittest.main()
