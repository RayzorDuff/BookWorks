"""Approved, bounded reconstruction with the real adapters and an offline server (#7)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "shared", ROOT / "shared/scripts"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import reconstruct_provider_data as rpd  # noqa: E402
from providers import AcquisitionProvider, AcquisitionResult  # noqa: E402
from providers.bounded import BOUNDED_PROVIDERS  # noqa: E402
from providers.bounded_http import BoundedTransport  # noqa: E402
import reconstruction_approval as approvals  # noqa: E402
from shared.tests.offline_https import OfflineHTTPS  # noqa: E402

NOW = datetime(2026, 1, 2, tzinfo=timezone.utc)
FEMA, WETLANDS, NOAA = "hazards.fema.gov", "fwspublicservices.wim.usgs.gov", "www.ncei.noaa.gov"
CSV = b"ZTIME,COUNT\n2023-01-01,2\nsummary\n"


def target(name, provider="fema-nfhl", operation="describe_layer", **options):
    return rpd.ReconstructionTarget(name, "provider_reproducible", provider, operation, **options)


def area(name="invented-area", west=-100.01):
    return {"id": name, "record_type": "area_of_interest", "bounds": [west, 40.0, -100.0, 40.01]}


def hail(name, aoi=None):
    return target(name, "noaa-swdi", "download_dataset", aoi=aoi or area(), parameters={
        "dataset": "nx3hail", "start_date": "2023-01-01", "end_date": "2023-01-31"})


def approve(targets, bounds, **changes):
    record = rpd.reconstruction_request(targets, bounds)
    return {**record, "approved_by": "Example Reviewer", "approved_at": (NOW - timedelta(hours=1)).isoformat(),
            "expires_at": (NOW + timedelta(days=1)).isoformat(), **changes}


class Case(unittest.TestCase):
    bounds = rpd.ExecutionBounds(min_interval_seconds=0, max_seconds=20)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.staging = self.base / "staging"
        self.remote = OfflineHTTPS(self, set().union(*(hosts for hosts, _ in BOUNDED_PROVIDERS.values())))
        self.remote.answer(self.respond)
        self.layer = {"name": "Invented layer", "geometryType": "esriGeometryPolygon"}

    def respond(self, host, path, query):
        if host == NOAA:
            return 200, {"Content-Type": "text/csv"}, CSV
        return 200, {"Content-Type": "application/json"}, json.dumps(self.layer).encode()

    def run_stage(self, targets, *, bounds=None, approval=None, staging=None, **options):
        bounds = bounds or self.bounds
        settings = {"fixture_transport": self.remote.transport, "now_factory": lambda: NOW,
                    "approval": approve(targets, bounds) if approval is None else approval, **options}
        return rpd.reconstruct_stage(targets, staging_root=staging or self.staging, execute=True, bounds=bounds, **settings)

    def assertNothingStaged(self, *names):
        self.assertFalse((self.staging / ".tmp").exists())
        for name in names:
            self.assertFalse((self.staging / "work" / name).exists(), name)


class OutcomeTests(Case):
    def test_missing_baseline_exact_recovery_and_changed_upstream(self):
        first = self.run_stage([target("layer")])["receipts"][0]
        self.assertEqual(first["reproducibility_status"], "unverified_staged")
        output = first["outputs"][0]
        baseline = {Path(output["relative_path"]).name: {"sha256": output["sha256"], "size_bytes": output["size_bytes"]}}

        again = self.run_stage([target("layer", expected_outputs=baseline)], staging=self.base / "again")["receipts"][0]
        self.assertEqual(again["reproducibility_status"], "verified_exact")

        self.layer["name"] = "Revised layer"
        changed = self.run_stage([target("layer", expected_outputs=baseline)], staging=self.base / "changed")["receipts"][0]
        self.assertEqual(changed["reproducibility_status"], "changed_requires_review")
        self.assertEqual(len(changed["outputs"]), 1)  # not one missing file and one new one
        self.assertEqual(changed["outputs"][0]["expected_path"], next(iter(baseline)))
        self.assertNotEqual(changed["outputs"][0]["sha256"], output["sha256"])

        gone = {"other.json": {"sha256": "0" * 64, "size_bytes": 1}}
        partial = self.run_stage([target("layer", expected_outputs=gone)], staging=self.base / "gone")["receipts"][0]
        self.assertEqual(partial["reproducibility_status"], "partial")

    def test_receipt_covers_network_use_approval_and_read_back(self):
        targets = [target("layer"), hail("hail")]
        report = self.run_stage(targets)
        self.assertEqual(report["mode"], "bounded_fixture")
        self.assertEqual(report["counts_by_status"], {"unverified_staged": 2})
        digest = rpd.reconstruction_request(targets, self.bounds)["request_sha256"]
        for receipt, host in zip(report["receipts"], (FEMA, NOAA)):
            saved = yaml.safe_load((self.staging / "receipts" / f"{receipt['record_id']}.yml").read_text())
            self.assertEqual(saved, receipt)
            self.assertEqual(saved["retrieval"]["approval_sha256"], digest)
            network = saved["retrieval"]["network"]
            self.assertEqual((network["hosts"], network["requests"], network["stopped_by"]), ([host], 1, None))
            self.assertGreater(network["bytes_received"], 0)
            self.assertEqual(saved["staging_verification"]["files_verified"], 1)
            self.assertNotIn("https://", json.dumps(saved["retrieval"]))
            self.assertNotIn("Example Reviewer", json.dumps(saved))
        self.assertEqual(report["usage"]["network_requests"], 2)
        self.assertEqual(report["usage"]["network_bytes"],
                         sum(r["retrieval"]["network"]["bytes_received"] for r in report["receipts"]))

    def test_receipt_schema_requires_the_bounded_fields_and_has_no_live_mode(self):
        good = self.run_stage([target("layer")])["receipts"][0]
        rpd.validate_receipt_schema(good)
        retrieval = good["retrieval"]
        network = retrieval["network"]
        for broken in (
            {**good, "retrieval": {**retrieval, "mode": "live"}},
            {**good, "retrieval": {k: v for k, v in retrieval.items() if k != "approval_sha256"}},
            {**good, "retrieval": {k: v for k, v in retrieval.items() if k != "network"}},
            {**good, "retrieval": {**retrieval, "network": None}},
            {**good, "retrieval": {**retrieval, "network": {**network, "stopped_by": "bytes"}}},
            {**good, "retrieval": {**retrieval, "network": {**network, "url": "https://x"}}},
            {k: v for k, v in good.items() if k != "staging_verification"},
        ):
            with self.assertRaises(rpd.ReconstructionError):
                rpd.validate_receipt_schema(broken)

    def test_reuse_needs_no_connection_but_only_for_the_same_area(self):
        self.run_stage([hail("hail")])
        calls = len(self.remote.seen)
        reused = self.run_stage([hail("hail")])["receipts"][0]
        self.assertTrue(reused["retrieval"]["idempotent_reuse"])
        moved = self.run_stage([hail("hail", area(west=-100.02))])["receipts"][0]
        self.assertEqual(moved["reproducibility_status"], "failed")
        self.assertIn("area of interest", moved["error"])
        self.assertEqual(len(self.remote.seen), calls)


class ApprovalTests(Case):
    def refuse(self, pattern, approval, targets=None, **options):
        with self.assertRaisesRegex(rpd.ReconstructionError, pattern):
            self.run_stage(targets or [target("layer")], approval=approval, **options)
        self.assertEqual(self.remote.seen, [])
        self.assertFalse(self.staging.exists())

    def test_unusable_approvals_are_refused_before_any_connection(self):
        targets = [target("layer")]
        good = approve(targets, self.bounds)
        day = timedelta(days=1)
        self.refuse("not valid", {})
        self.refuse("not been approved", rpd.reconstruction_request(targets, self.bounds))
        self.refuse("not been approved", {**good, "approved_by": "  "})
        self.refuse("expired", {**good, "expires_at": NOW.isoformat()})
        self.refuse("future", {**good, "approved_at": (NOW + day / 2).isoformat()})
        self.refuse("longer than 7 days", {**good, "expires_at": (NOW + 8 * day).isoformat()})
        self.refuse("time zone", {**good, "expires_at": "2026-01-03T00:00:00"})
        self.refuse("not an ISO", {**good, "expires_at": "tomorrow"})
        edited = json.loads(json.dumps(good))
        edited["request"]["limits"]["max_bytes"] *= 2
        self.refuse("edited", edited)
        live = json.loads(json.dumps(good))
        live["request"]["mode"] = "live"
        self.refuse("not valid", {**live, "request_sha256": approvals.request_digest(live["request"])})

    def test_any_difference_needs_a_new_approval(self):
        good = approve([hail("hail")], self.bounds)
        self.refuse("different request", good, [hail("other")])
        self.refuse("different request", good, [hail("hail", area(west=-100.02))])
        self.refuse("different request", good, [hail("hail"), target("extra")])
        self.refuse("different request", good, [hail("hail")], bounds=rpd.ExecutionBounds(
            min_interval_seconds=0, max_seconds=20, max_requests=41))
        longer = hail("hail")
        longer.parameters["end_date"] = "2023-02-28"
        self.refuse("different request", good, [longer])
        with_baseline = target("hail", "noaa-swdi", "download_dataset", aoi=area(), parameters=hail("x").parameters,
                               expected_outputs={"a.json": {"sha256": "0" * 64}})
        self.refuse("different request", good, [with_baseline])

    def test_an_approval_is_used_once(self):
        first = [target("layer")]
        approval = approve(first, self.bounds)
        self.run_stage(first, approval=approval)
        calls = len(self.remote.seen)
        for folder in ("work", "receipts"):
            (self.staging / folder).rename(self.base / folder)
        with self.assertRaisesRegex(rpd.ReconstructionError, "already used"):
            self.run_stage(first, approval=approval)
        self.assertEqual(len(self.remote.seen), calls)

    def test_request_lists_only_what_can_run_bounded(self):
        targets = [target("layer"), target("county", "weld-county", "download_document"),
                   target("mail", "gmail", "download_document"), target("page", "public-document", "download_document")]
        rows = rpd.reconstruction_request(targets, self.bounds)["request"]["targets"]
        self.assertEqual([(row["record_id"], row["hosts"]) for row in rows], [("layer", [FEMA])])
        report = self.run_stage(targets)
        self.assertEqual([r["reproducibility_status"] for r in report["receipts"]],
                         ["unverified_staged", "unresolved", "skipped_non_reproducible", "unresolved"])
        self.assertEqual({host for host, _ in self.remote.seen}, {FEMA})


class LiveStaysDisabledTests(Case):
    def test_transport_must_be_offline_and_carry_the_run_limits(self):
        from dataclasses import replace
        targets = [target("layer")]
        factories = {
            "limited to this machine": lambda limits, cancel: BoundedTransport(limits, cancel=cancel),
            "does not enforce": lambda limits, cancel: self.remote.transport(replace(limits, max_bytes=10**9), cancel),
            "does not enforce .*cancellation": lambda limits, cancel: self.remote.transport(limits),
        }
        for number, (message, factory) in enumerate(factories.items()):
            with self.subTest(message), self.assertRaisesRegex(rpd.ReconstructionError, message):
                self.run_stage(targets, fixture_transport=factory, staging=self.base / f"s{number}")
        with self.assertRaisesRegex(rpd.ReconstructionError, "disabled"):
            self.run_stage(targets, fixture_transport=None)
        with self.assertRaisesRegex(rpd.ReconstructionError, "cannot be injected"):
            self.run_stage(targets, providers={"x": AcquisitionProvider()})
        self.assertEqual(self.remote.seen, [])

    def test_command_line_can_request_and_check_but_never_execute(self):
        jobs = self.base / "col/research/acquisition-queue/jobs"
        jobs.mkdir(parents=True)
        (self.base / "col/bookworks.yml").write_text("{}\n")
        (self.base / "col/catalogs/areas-of-interest").mkdir(parents=True)
        geometry = {"type": "Polygon", "coordinates": [[[-100, 40], [-99.9, 40], [-99.9, 40.1], [-100, 40.1], [-100, 40]]]}
        (self.base / "col/catalogs/areas-of-interest/invented-area.yml").write_text(
            yaml.safe_dump({**area(), "geometry": geometry}))
        job = {"record_type": "acquisition_job", "provider": "noaa-swdi", "operation": "download_dataset"}
        for name, aoi in (("known", "invented-area"), ("unknown", "absent-area")):
            (jobs / f"{name}.yml").write_text(yaml.safe_dump(
                {**job, "id": name, "parameters": {**hail("x").parameters, "aoi_id": aoi}}))

        def run(*arguments):
            return subprocess.run(
                [sys.executable, str(ROOT / "shared/scripts/reconstruct_provider_data.py"), "--jobs-dir", str(jobs),
                 "--staging-root", str(self.staging), *map(str, arguments)],
                cwd=self.base / "col", capture_output=True, text=True)

        request = self.base / "request.yml"
        written = run("--write-approval-request", request)
        self.assertEqual(written.returncode, 0, written.stderr)
        record = yaml.safe_load(request.read_text())
        self.assertEqual([row["record_id"] for row in record["request"]["targets"]], ["known"])
        self.assertEqual(record["request"]["targets"][0]["aoi"]["geometry"], geometry)
        self.assertIsNone(record["approved_by"])
        self.assertNotEqual(run("--write-approval-request", request).returncode, 0)  # never overwritten
        self.assertIn("not been approved", run("--check-approval", request).stderr)

        now = datetime.now(timezone.utc)
        record.update(approved_by="Example Reviewer", approved_at=now - timedelta(minutes=1), expires_at=now + timedelta(days=1))
        signed = self.base / "signed.yml"
        signed.write_text(yaml.safe_dump(record))
        checked = run("--check-approval", signed)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn("remains disabled", checked.stdout)
        self.assertIn("different request", run("--check-approval", signed, "--max-bytes", 99).stderr)
        for arguments in (("--execute",), ("--execute", "--check-approval", signed)):
            refused = run(*arguments)
            self.assertEqual(refused.returncode, 1)
            self.assertIn("disabled", refused.stderr)
        self.assertFalse(self.staging.exists())


class FailureTests(Case):
    def test_bad_responses_leave_a_receipt_and_no_files(self):
        big = b'{"name":"' + b"x" * 400_000 + b'"}'
        answers = {
            "bytes": (200, {}, big),
            "host": (302, {"Location": "https://example.invalid/"}, b""),
            "scheme": (302, {"Location": "ftp://hazards.fema.gov/"}, b""),
            "redirects": (302, {"Location": f"https://{FEMA}/again"}, b""),
            "credentials": (302, {"Location": f"https://{FEMA}/?token=hidden-value"}, b""),
            "html": (200, {}, b"<html>Please verify you are human</html>"),
            "server error": (503, {}, b""),
            "truncated": (200, {"Content-Length": "500"}, b"{}"),
        }
        bounds = rpd.ExecutionBounds(min_interval_seconds=0, max_seconds=20, max_bytes=100_000)
        for number, (reason, answer) in enumerate(answers.items()):
            with self.subTest(reason):
                self.remote.answer(lambda host, *_: answer if host == FEMA else (200, {}, b"{}"))
                staging = self.base / f"run-{number}"
                report = self.run_stage([target("bad")], bounds=bounds, staging=staging)
                receipt = report["receipts"][0]
                self.assertEqual(receipt["reproducibility_status"], "failed")
                self.assertEqual(receipt["outputs"], [])
                stopped = receipt["retrieval"]["network"]["stopped_by"]
                self.assertEqual(stopped, reason if reason in ("bytes", "host", "scheme", "redirects", "credentials") else None)
                self.assertLessEqual(report["usage"]["network_bytes"], 100_001)
                self.assertNotIn("hidden-value", json.dumps(receipt))
                self.assertEqual([p.name for p in staging.rglob("*") if p.is_file() and "approvals" not in p.parts], ["bad.yml"])

    def test_one_failure_does_not_stop_or_contaminate_the_next(self):
        self.remote.answer(lambda host, *rest: (500, {}, b"") if host == FEMA else self.respond(host, *rest))
        report = self.run_stage([target("bad"), target("good", "usfws-nwi")])
        self.assertEqual(report["counts_by_status"], {"failed": 1, "unverified_staged": 1})
        self.assertNothingStaged("bad")
        self.assertTrue((self.staging / "work/good").is_dir())

    def test_budget_is_shared_by_the_whole_run(self):
        names = ["one", "two", "three"]
        bounds = rpd.ExecutionBounds(min_interval_seconds=0, max_seconds=20, max_requests=2)
        report = self.run_stage([target(n) for n in names], bounds=bounds)
        self.assertEqual([r["reproducibility_status"] for r in report["receipts"]], ["unverified_staged"] * 2 + ["failed"])
        last = report["receipts"][2]
        self.assertIn("request limit", last["error"])
        self.assertIsNone(last["retrieval"]["network"])
        self.assertFalse((self.staging / "receipts/three.yml").exists())  # never attempted, so it can run later
        self.assertEqual(len(self.remote.seen), 2)

        self.layer["name"] = "x" * 3000
        bounds = rpd.ExecutionBounds(min_interval_seconds=0, max_seconds=20, max_bytes=5000)
        report = self.run_stage([target(n) for n in names], bounds=bounds, staging=self.base / "bytes")
        self.assertEqual([r["reproducibility_status"] for r in report["receipts"]], ["unverified_staged", "failed", "failed"])
        self.assertEqual(report["receipts"][1]["retrieval"]["network"]["stopped_by"], "bytes")
        self.assertLessEqual(report["usage"]["network_bytes"], 5001)

    def test_cancellation_discards_the_current_call_and_skips_the_rest(self):
        cancel = threading.Event()

        def respond(*request):
            cancel.set()
            return self.respond(*request)

        self.remote.answer(respond)
        report = self.run_stage([target("one"), target("two")], cancel=cancel)
        self.assertEqual(report["counts_by_status"], {"failed": 2})
        self.assertEqual(report["receipts"][0]["retrieval"]["network"]["stopped_by"], "cancelled")
        self.assertIn("cancelled before", report["receipts"][1]["error"])
        self.assertEqual(len(self.remote.seen), 1)
        self.assertNothingStaged("one", "two")


class StagingTests(Case):
    """Misbehaving adapters, substituted where the reviewed adapter would be built."""

    def stage(self, act, **options):
        class Adapter(AcquisitionProvider):
            name, version, supported_operations = "fema-nfhl", "1", ("describe_layer",)

            def __init__(self, transport):
                self.transport = transport

            def describe_layer(self, request):
                out = request.archive_root / "a.json"
                out.write_text("{}")
                return AcquisitionResult("completed", "ok", act(self.transport, request.archive_root, out) or [out])

        with mock.patch.object(rpd, "bounded_provider", lambda name, transport: Adapter(transport)):
            return self.run_stage([target("layer")], **options)["receipts"][0]

    def assertRefused(self, receipt, pattern):
        self.assertEqual(receipt["reproducibility_status"], "failed")
        self.assertRegex(receipt["error"], pattern)
        self.assertNothingStaged("layer")

    def test_a_limit_the_adapter_hid_still_discards_its_output(self):
        def hide(transport, *_):
            try:
                transport.open("https://example.invalid/")
            except Exception:
                pass

        receipt = self.stage(hide)
        self.assertRefused(receipt, "not in the allowed hosts")
        self.assertEqual(receipt["retrieval"]["network"]["stopped_by"], "host")

    def test_only_reported_plain_files_are_promoted(self):
        outside = self.base / "outside.json"
        outside.write_text("{}")
        cases = {
            "did not report": lambda _, folder, out: (folder / "b.json").write_text("{}") and None,
            "plain file": lambda _, folder, out: (folder / "b.json").symlink_to(outside),
            "escapes": lambda _, folder, out: [out, outside],
            "twice": lambda _, folder, out: [out, out],
            "ValueError": lambda *_: int("x"),
        }
        for message, act in cases.items():
            with self.subTest(message):
                self.staging = self.base / f"staging-{len(message)}-{message[:3]}"
                self.assertRefused(self.stage(act), message)
        self.assertEqual(outside.read_text(), "{}")

    def test_files_are_read_back_after_promotion(self):
        rename = Path.rename

        def tamper(path, destination):
            result = rename(path, destination)
            (Path(destination) / "a.json").write_text("[]")
            return result

        with mock.patch.object(Path, "rename", tamper):
            self.assertRefused(self.stage(lambda *_: None), "changed while it was promoted")

    def test_interruption_during_promotion_leaves_no_unexplained_files(self):
        with mock.patch.object(rpd, "_verify_promoted", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.stage(lambda *_: None)
        self.assertNothingStaged("layer")
        self.assertFalse((self.staging / "receipts/layer.yml").exists())


if __name__ == "__main__":
    unittest.main()
