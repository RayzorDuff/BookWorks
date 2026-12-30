"""Synthetic offline regression tests for restricted staged provider reconstruction pilot (#2)."""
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
from unittest.mock import patch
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
    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    raw_scanline = b"\x00" + bytes(rgb)
    idat = zlib.compress(raw_scanline)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


class SyntheticMultiOutputProvider(AcquisitionProvider):
    name = "synthetic-bundle"
    version = "1"
    supported_operations = ("query_point",)

    def __init__(self, files: dict[str, bytes], *, fail_schema: bool = False, version: str = "1") -> None:
        self.files = files
        self.fail_schema = fail_schema
        self.version = version
        self.calls: list[AcquisitionRequest] = []

    def query_point(self, request: AcquisitionRequest) -> AcquisitionResult:
        self.calls.append(request)
        if self.fail_schema:
            # Write partial junk into archive_root before failing to verify temp cleanup!
            (request.archive_root / "leftover-large.bin").write_bytes(b"X" * 4096)
            raise ProviderSchemaError("upstream response missing required fields")
        produced: list[Path] = []
        for name, data in self.files.items():
            out = request.archive_root / name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            produced.append(out)
        return AcquisitionResult(status="completed", message="ok", artifacts=produced)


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

    def test_non_replayable_rules_cannot_be_overridden_by_explicit_class_or_unsafe_params(self) -> None:
        providers = {"synthetic-bundle": SyntheticMultiOutputProvider({})}

        # Explicit reproducibility_class='provider_reproducible' CANNOT override gmail/manual/original evidence.
        cls_gmail, _ = rpd.classify_source_record(
            {
                "id": "j-gmail",
                "record_type": "acquisition_job",
                "reproducibility_class": "provider_reproducible",
                "provider": "gmail",
                "operation": "acquire_messages",
                "parameters": {},
            },
            registered_providers=providers,
        )
        self.assertEqual(cls_gmail, "original")

        cls_deed, _ = rpd.classify_source_record(
            {
                "id": "doc-deed",
                "record_type": "source_document",
                "reproducibility_class": "provider_reproducible",
                "facts": {"document_type": "deed"},
                "provenance": {"acquisition": {"provider": "synthetic-bundle", "operation": "query_point", "parameters": {}}},
            },
            registered_providers=providers,
        )
        self.assertEqual(cls_deed, "original")

        # Restricted privacy sensitivity cannot be replayed.
        cls_priv, _ = rpd.classify_source_record(
            {
                "id": "j-priv",
                "record_type": "acquisition_job",
                "reproducibility_class": "provider_reproducible",
                "provider": "synthetic-bundle",
                "operation": "query_point",
                "privacy": {"sensitivity": "restricted"},
                "parameters": {},
            },
            registered_providers=providers,
        )
        self.assertEqual(cls_priv, "unresolved")

        # Credential/secret parameters or traversal paths are rejected.
        cls_secret, notes_secret = rpd.classify_source_record(
            {
                "id": "j-secret",
                "record_type": "acquisition_job",
                "provider": "synthetic-bundle",
                "operation": "query_point",
                "parameters": {"api_key": "synthetic-key", "path": "../../etc/passwd"},
            },
            registered_providers=providers,
        )
        self.assertEqual(cls_secret, "unresolved")
        self.assertTrue(any("Invalid replay parameters" in n for n in notes_secret))

    def test_live_upstream_execution_is_explicitly_rejected_in_restricted_pilot(self) -> None:
        with self.assertRaisesRegex(rpd.ReconstructionError, "restricted pilot"):
            rpd.reconstruct_stage(
                [],
                staging_root=self.staging,
                protected_roots=[self.protected],
                execute=True,
                synthetic_mode=False,
            )

        # CLI --execute also rejects live execution cleanly.
        jobs_dir = ROOT / "examples" / "property-atlas" / "research" / "acquisition-queue" / "jobs"
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "reconstruct_provider_data.py"),
                "--jobs-dir",
                str(jobs_dir),
                "--staging-root",
                str(self.staging),
                "--execute",
            ],
            cwd=ROOT / "examples" / "property-atlas",
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("restricted pilot", proc.stderr)

    def test_synthetic_execution_refuses_missing_or_production_registry_and_succeeds_with_injected_fixture(self) -> None:
        from providers.usgs_3dep import USGS3DEPProvider

        real_target = rpd.ReconstructionTarget(
            record_id="usgs-point",
            classification="provider_reproducible",
            provider="usgs-3dep",
            operation="query_point",
            parameters={"point": [-105.0, 40.0]},
        )

        # 1. providers=None MUST fail closed before calling provider_registry() or touching staging.
        with patch.object(rpd, "provider_registry", side_effect=AssertionError("production registry must not be called")):
            with self.assertRaisesRegex(rpd.ReconstructionError, "explicitly injected non-empty offline fixture registry"):
                rpd.reconstruct_stage(
                    [real_target],
                    staging_root=self.staging,
                    protected_roots=[self.protected],
                    execute=True,
                    synthetic_mode=True,
                    providers=None,
                )
            self.assertFalse(self.staging.exists())

            # 2. Empty providers={} MUST also fail closed before staging mutation.
            with self.assertRaisesRegex(rpd.ReconstructionError, "explicitly injected non-empty offline fixture registry"):
                rpd.reconstruct_stage(
                    [real_target],
                    staging_root=self.staging,
                    protected_roots=[self.protected],
                    execute=True,
                    synthetic_mode=True,
                    providers={},
                )
            self.assertFalse(self.staging.exists())

            # 3. Passing a real production provider instance in synthetic_mode MUST fail closed.
            with self.assertRaisesRegex(rpd.ReconstructionError, "Refusing to execute production provider"):
                rpd.reconstruct_stage(
                    [real_target],
                    staging_root=self.staging,
                    protected_roots=[self.protected],
                    execute=True,
                    synthetic_mode=True,
                    providers={"usgs-3dep": USGS3DEPProvider()},
                )
            self.assertFalse(self.staging.exists())

            # 4. Explicitly injected offline synthetic fixture succeeds without ever touching provider_registry().
            payload = b'{"elevation_m": 1609.3}\n'
            sha = hashlib.sha256(payload).hexdigest()
            fixture = SyntheticMultiOutputProvider({"elev.json": payload})
            syn_target = rpd.ReconstructionTarget(
                record_id="injected-ok",
                classification="provider_reproducible",
                provider="synthetic-bundle",
                operation="query_point",
                parameters={"point": [-105.0, 40.0]},
                expected_outputs={"elev.json": {"sha256": sha, "size_bytes": len(payload)}},
            )
            report = rpd.reconstruct_stage(
                [syn_target],
                staging_root=self.staging,
                protected_roots=[self.protected],
                execute=True,
                synthetic_mode=True,
                providers={"synthetic-bundle": fixture},
            )
            self.assertEqual(report["counts_by_status"]["verified_exact"], 1)
            self.assertEqual(len(fixture.calls), 1)
            self.assertTrue((self.staging / "work" / "injected-ok" / "elev.json").is_file())

    def test_protects_configured_workspaces_symlinks_inputs_and_existing_reports(self) -> None:
        collection = self.base / "col"
        (collection / "research" / "acquisition-queue" / "jobs").mkdir(parents=True)
        (collection / "bookworks.yml").write_text("id: synthetic-col\n", encoding="utf-8")
        ext_asset = self.base / "ext-sources"
        ext_artifact = self.base / "ext-artifacts"
        ext_fallback = self.base / "ext-fallback"
        for d in (ext_asset, ext_artifact, ext_fallback):
            d.mkdir()
        local_cfg = collection / ".bookworks.local.yml"
        local_cfg.write_text(
            yaml.safe_dump(
                {
                    "asset_roots": {"docs": str(ext_asset)},
                    "artifact_roots": {"synthetic-col": str(ext_artifact)},
                    "artifact_fallback_roots": [str(ext_fallback)],
                }
            ),
            encoding="utf-8",
        )
        jobs_dir = collection / "research" / "acquisition-queue" / "jobs"
        protected = rpd.discover_protected_roots(collection, config_path=local_cfg, input_paths=[jobs_dir])

        # Staging inside any configured external workspace or jobs_dir fails closed.
        for bad_stage in (ext_asset / "stage", ext_artifact / "stage", ext_fallback / "stage", jobs_dir / "stage"):
            with self.subTest(bad_stage=bad_stage), self.assertRaisesRegex(rpd.ReconstructionError, "overlaps protected"):
                rpd.ensure_safe_staging_root(bad_stage, protected_roots=protected)

        # Symlinked staging path pointing into external asset workspace fails closed.
        stage_link = self.base / "stage-link"
        stage_link.symlink_to(ext_asset, target_is_directory=True)
        with self.assertRaisesRegex(rpd.ReconstructionError, "overlaps protected"):
            rpd.ensure_safe_staging_root(stage_link / "sub", protected_roots=protected)

        # Pre-existing report file MUST NOT be overwritten even in dry-run!
        existing_report = self.base / "precious.json"
        existing_report.write_text('{"preserve": true}\n', encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "reconstruct_provider_data.py"),
                "--jobs-dir",
                str(jobs_dir),
                "--config",
                str(local_cfg),
                "--staging-root",
                str(self.staging),
                "--report",
                str(existing_report),
            ],
            cwd=collection,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Refusing to overwrite", proc.stderr)
        self.assertEqual(existing_report.read_text(encoding="utf-8"), '{"preserve": true}\n')

        # Report inside protected external workspace (direct or via symlink) rejected before execution.
        with self.assertRaisesRegex(rpd.ReconstructionError, "overlaps protected"):
            rpd.validate_report_path(ext_asset / "new-report.json", protected_roots=protected)
        with self.assertRaisesRegex(rpd.ReconstructionError, "overlaps protected"):
            rpd.validate_report_path(stage_link / "new-report.json", protected_roots=protected)

    def test_per_output_baselines_distinguish_exact_changed_unverified_partial_and_strict_idempotency(self) -> None:
        json_a = b'{"elevation_m": 1520.5}\n'
        json_b = b'{"slope_deg": 4.2}\n'
        sha_a = hashlib.sha256(json_a).hexdigest()
        sha_b = hashlib.sha256(json_b).hexdigest()

        png_v1 = _tiny_png((10, 20, 30))
        png_v2 = _tiny_png((40, 50, 60))
        sha_png_v1 = hashlib.sha256(png_v1).hexdigest()

        multi = SyntheticMultiOutputProvider({"a.json": json_a, "b.json": json_b})
        partial_prov = SyntheticMultiOutputProvider({"a.json": json_a})
        imagery = SyntheticImageryProvider(png_v2)
        providers = {
            "synthetic-bundle": multi,
            "synthetic-partial": partial_prov,
            "synthetic-imagery": imagery,
        }
        partial_prov.name = "synthetic-partial"

        targets = [
            # 1. Exact multi-output match (each output checked against its own SHA & size).
            rpd.ReconstructionTarget(
                record_id="multi-exact",
                classification="provider_reproducible",
                provider="synthetic-bundle",
                operation="query_point",
                parameters={"point": [-105.0, 40.0]},
                expected_outputs={
                    "a.json": {"sha256": sha_a, "size_bytes": len(json_a)},
                    "b.json": {"sha256": sha_b, "size_bytes": len(json_b)},
                },
            ),
            # 2. Missing baseline -> MUST be unverified_staged (NEVER verified_exact).
            rpd.ReconstructionTarget(
                record_id="no-baseline",
                classification="provider_reproducible",
                provider="synthetic-bundle",
                operation="query_point",
                parameters={"point": [-105.1, 40.1]},
                expected_outputs={},
            ),
            # 3. Changed readable imagery -> content_changed / changed_requires_review (requires human review).
            rpd.ReconstructionTarget(
                record_id="img-changed",
                classification="provider_reproducible",
                provider="synthetic-imagery",
                operation="query_bbox",
                parameters={"bbox": [-105.1, 40.0, -105.0, 40.1]},
                expected_outputs={"tile.png": {"sha256": sha_png_v1, "size_bytes": len(png_v1)}},
            ),
            # 4. Missing expected second artifact -> partial.
            rpd.ReconstructionTarget(
                record_id="missing-second",
                classification="provider_reproducible",
                provider="synthetic-partial",
                operation="query_point",
                parameters={"point": [-105.2, 40.2]},
                expected_outputs={
                    "a.json": {"sha256": sha_a, "size_bytes": len(json_a)},
                    "b.json": {"sha256": sha_b, "size_bytes": len(json_b)},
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
            bounds=rpd.ExecutionBounds(max_items=10, max_bytes=1024 * 1024, max_seconds=30.0, min_interval_seconds=0.0),
            now_factory=lambda: datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc),
        )
        by_id = {r["record_id"]: r for r in report["receipts"]}
        self.assertEqual(by_id["multi-exact"]["reproducibility_status"], "verified_exact")
        self.assertEqual(by_id["no-baseline"]["reproducibility_status"], "unverified_staged")
        self.assertEqual(by_id["img-changed"]["reproducibility_status"], "changed_requires_review")
        self.assertEqual(by_id["img-changed"]["outputs"][0]["comparison_status"], "content_changed")
        self.assertEqual(by_id["missing-second"]["reproducibility_status"], "partial")
        for r in report["receipts"]:
            self._assert_valid_receipt(r)

        # Idempotent re-run reuses multi-exact, no-baseline, img-changed; refuses invalid/partial without overwrite.
        multi.calls.clear()
        imagery.calls.clear()
        second = rpd.reconstruct_stage(
            targets[:3],
            staging_root=self.staging,
            protected_roots=[self.protected],
            execute=True,
            providers=providers,
            synthetic_mode=True,
        )
        self.assertEqual(multi.calls, [])
        self.assertEqual(imagery.calls, [])
        self.assertEqual(second["usage"]["idempotent_reused"], 3)

        # Changing provider_version or corrupting a receipt MUST fail closed without overwriting existing files!
        multi_v2 = SyntheticMultiOutputProvider({"a.json": b'{"new": true}\n', "b.json": json_b}, version="2")
        mismatch_report = rpd.reconstruct_stage(
            [targets[0]],
            staging_root=self.staging,
            protected_roots=[self.protected],
            execute=True,
            providers={"synthetic-bundle": multi_v2},
            synthetic_mode=True,
        )
        self.assertEqual(mismatch_report["receipts"][0]["reproducibility_status"], "failed")
        self.assertIn("refusing to overwrite", mismatch_report["receipts"][0]["error"])
        # Original staged file preserved intact.
        self.assertEqual((self.staging / "work" / "multi-exact" / "a.json").read_bytes(), json_a)

        # Corrupt existing receipt file -> fails closed and does NOT overwrite staging files.
        receipt_file = self.staging / "receipts" / "no-baseline.yml"
        receipt_file.write_text("not: [valid: receipt\n", encoding="utf-8")
        corrupt_report = rpd.reconstruct_stage(
            [targets[1]],
            staging_root=self.staging,
            protected_roots=[self.protected],
            execute=True,
            providers=providers,
            synthetic_mode=True,
        )
        self.assertEqual(corrupt_report["receipts"][0]["reproducibility_status"], "failed")
        self.assertIn("refusing to overwrite", corrupt_report["receipts"][0]["error"])
        self.assertEqual((self.staging / "work" / "no-baseline" / "a.json").read_bytes(), json_a)

    def test_failed_calls_clean_temp_staging_enforce_spacing_and_time_and_byte_bounds(self) -> None:
        broken = SyntheticMultiOutputProvider({}, fail_schema=True)
        oversized = SyntheticImageryProvider(_tiny_png((1, 2, 3)) + b"\x00" * 512)
        outside = self.base / "outside.json"
        outside.write_text('{"x": 1}\n', encoding="utf-8")
        escaping = EscapingProvider(outside)
        providers = {
            "synthetic-bundle": broken,
            "synthetic-imagery": oversized,
            "escaping-provider": escaping,
        }
        sleeps: list[float] = []
        targets = [
            rpd.ReconstructionTarget(
                record_id="fail-schema-first",
                classification="provider_reproducible",
                provider="synthetic-bundle",
                operation="query_point",
            ),
            rpd.ReconstructionTarget(
                record_id="fail-bytes-second",
                classification="provider_reproducible",
                provider="synthetic-imagery",
                operation="query_bbox",
            ),
            rpd.ReconstructionTarget(
                record_id="fail-escape-third",
                classification="provider_reproducible",
                provider="escaping-provider",
                operation="query_point",
            ),
        ]
        report = rpd.reconstruct_stage(
            targets,
            staging_root=self.staging,
            protected_roots=[self.protected],
            execute=True,
            providers=providers,
            synthetic_mode=True,
            bounds=rpd.ExecutionBounds(max_items=5, max_bytes=128, max_seconds=30.0, min_interval_seconds=0.25),
            sleep_fn=sleeps.append,
        )
        self.assertEqual(report["counts_by_status"]["failed"], 3)
        # Spacing MUST be applied even after failed provider calls (2 intervals for 3 calls).
        self.assertEqual(sleeps, [0.25, 0.25])
        # Temporary staging directory and leftover large files MUST be cleaned up!
        self.assertFalse((self.staging / ".tmp").exists())
        self.assertFalse((self.staging / "work").exists())

        # Post-execution time budget check cleans up and fails closed.
        ticks = iter([0.0, 0.0, 0.0, 50.0, 50.0])
        ok_prov = SyntheticMultiOutputProvider({"a.json": b'{"ok": 1}\n'})
        time_report = rpd.reconstruct_stage(
            [
                rpd.ReconstructionTarget(
                    record_id="slow-call",
                    classification="provider_reproducible",
                    provider="synthetic-bundle",
                    operation="query_point",
                )
            ],
            staging_root=self.base / "staging-time",
            protected_roots=[self.protected],
            execute=True,
            providers={"synthetic-bundle": ok_prov},
            synthetic_mode=True,
            bounds=rpd.ExecutionBounds(max_items=5, max_bytes=1024, max_seconds=5.0, min_interval_seconds=0.0),
            monotonic_fn=lambda: next(ticks, 50.0),
        )
        self.assertEqual(time_report["receipts"][0]["reproducibility_status"], "failed")
        self.assertIn("time budget exceeded", time_report["receipts"][0]["error"])
        self.assertFalse((self.base / "staging-time" / "work").exists())

    def test_cli_dry_run_writes_exclusive_report_on_synthetic_example_jobs(self) -> None:
        jobs_dir = ROOT / "examples" / "property-atlas" / "research" / "acquisition-queue" / "jobs"
        report_file = self.base / "fresh-dry-run-report.json"
        proc = subprocess.run(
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
        self.assertEqual(proc.returncode, 0, proc.stderr)
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["mode"], "dry_run")
        self.assertEqual(parsed["pilot_scope"], "restricted_offline_and_dry_run_only")
        self.assertGreater(parsed["counts_by_classification"]["provider_reproducible"], 0)
        self.assertGreater(parsed["counts_by_classification"]["original"], 0)
        self.assertEqual(parsed["counts_by_status"].get("failed", 0), 0)
        self.assertTrue(report_file.is_file())
        self.assertFalse(self.staging.exists())


if __name__ == "__main__":
    unittest.main()
