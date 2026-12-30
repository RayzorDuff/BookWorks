"""Synthetic offline regression tests for BookWorks standalone release tooling (#3)."""
from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "shared" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import release_bookworks as rb  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return proc.stdout.strip()


def _make_synthetic_repo(
    base: Path,
    *,
    version: str = "1.0.0",
    changelog: str | None = None,
    with_tag: bool = True,
    release_date: str | None = None,
) -> Path:
    repo = base / "engine"
    repo.mkdir(parents=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "Synthetic Maintainer")
    _git(repo, "config", "user.email", "maintainer@example.invalid")
    _git(repo, "remote", "add", "origin", "https://github.com/RayzorDuff/BookWorks.git")

    (repo / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    fw: dict[str, object] = {"name": "BookWorks", "version": version, "status": "released"}
    if release_date:
        fw["release_date"] = release_date
    (repo / "VERSION.yml").write_text(yaml.safe_dump({"framework": fw}, sort_keys=False), encoding="utf-8")
    (repo / "README.md").write_text(
        f"# BookWorks\n\nCurrent framework version: **{version}**.\n",
        encoding="utf-8",
    )
    if changelog is None:
        changelog = (
            "# Changelog\n\n"
            "## Unreleased\n\n"
            "### Fixes\n\n"
            "- Resolve content-addressed attachments across extension and Unicode filename variants.\n"
            "- Align standalone release tooling with reviewed pull-request workflows.\n\n"
            "## 1.0.0\n\n"
            "First standalone release of the engine.\n"
        )
    (repo / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    _git(repo, "add", "VERSION", "VERSION.yml", "README.md", "CHANGELOG.md")
    _git(repo, "commit", "-m", "Synthetic baseline")
    if with_tag:
        _git(repo, "tag", "-a", f"v{version}", "-m", f"BookWorks v{version}")
    return repo


class FakePublishHarness:
    """Routes real local git read/tag commands while mocking remote git push/ls-remote and gh calls."""

    def __init__(
        self,
        repo: Path,
        *,
        github_repo: dict | None = None,
        main_sha: str | None = None,
        ci_runs: list[dict] | None = None,
        remote_tags: dict[str, str] | None = None,
        existing_release: dict | None = None,
    ) -> None:
        self.repo = repo
        self.head_sha = _git(repo, "rev-parse", "HEAD")
        self.github_repo = github_repo or {
            "full_name": "RayzorDuff/BookWorks",
            "id": 1516039577,
            "private": False,
        }
        self.main_sha = main_sha or self.head_sha
        self.ci_runs = (
            ci_runs
            if ci_runs is not None
            else [
                {
                    "id": 9001,
                    "name": "CI",
                    "head_sha": self.main_sha,
                    "event": "push",
                    "head_branch": "main",
                    "status": "completed",
                    "conclusion": "success",
                }
            ]
        )
        self.remote_tags: dict[str, str] = dict(remote_tags or {})
        self.existing_release = existing_release
        self.commands: list[list[str]] = []
        self.captured_notes: str | None = None

    def __call__(self, command: list[str], cwd: Path) -> rb.CommandResult:
        self.commands.append(list(command))
        if command[:2] == ["make", "test"] or command[:2] == ["make", "examples"]:
            return rb.CommandResult(0, f"synthetic {command[1]} ok\n")
        if command[:2] == ["git", "ls-remote"]:
            # Querying origin tags: return synthetic remote tag lines.
            lines = []
            for tag, commit_sha in self.remote_tags.items():
                if f"refs/tags/{tag}" in command:
                    lines.append(f"{commit_sha}\trefs/tags/{tag}^{{}}")
            return rb.CommandResult(0, "\n".join(lines) + ("\n" if lines else ""))
        if command[:2] == ["git", "push"]:
            # Record pushed ref without touching any real remote.
            ref = command[-1]
            if ref.startswith("refs/tags/"):
                tag = ref.removeprefix("refs/tags/")
                commit_sha = _git(cwd, "rev-parse", f"{tag}^{{commit}}")
                self.remote_tags[tag] = commit_sha
            return rb.CommandResult(0, f"synthetic pushed {ref}\n")
        if command[:2] == ["gh", "api"]:
            endpoint = command[2]
            if endpoint == f"repos/{self.github_repo['full_name']}":
                return rb.CommandResult(0, json.dumps(self.github_repo))
            if endpoint.endswith("/branches/main"):
                return rb.CommandResult(0, json.dumps({"commit": {"sha": self.main_sha}}))
            if "/actions/runs?" in endpoint:
                return rb.CommandResult(0, json.dumps({"workflow_runs": self.ci_runs}))
            if "/releases/tags/" in endpoint:
                if self.existing_release is not None:
                    return rb.CommandResult(0, json.dumps(self.existing_release))
                return rb.CommandResult(1, "", "HTTP 404: Not Found")
            return rb.CommandResult(1, "", f"unexpected gh api endpoint: {endpoint}")
        if command[:3] == ["gh", "release", "create"]:
            notes_idx = command.index("--notes-file") + 1
            self.captured_notes = Path(command[notes_idx]).read_text(encoding="utf-8")
            tag = command[3]
            return rb.CommandResult(0, f"https://github.com/RayzorDuff/BookWorks/releases/tag/{tag}\n")
        return rb.default_runner(command, cwd)


class ReleasePreparationAndNotesTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()

    def test_prepare_incremental_updates_files_preserves_history_and_prints_safe_pr_steps(self) -> None:
        repo = _make_synthetic_repo(self.base)
        harness = FakePublishHarness(repo)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = rb.main(
                [
                    "prepare",
                    "--version",
                    "1.0.1",
                    "--release-date",
                    "2026-12-30",
                    "--root",
                    str(repo),
                ],
                runner=harness,
            )
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual((repo / "VERSION").read_text(encoding="utf-8"), "1.0.1\n")
        meta = yaml.safe_load((repo / "VERSION.yml").read_text(encoding="utf-8"))
        self.assertEqual(meta["framework"]["version"], "1.0.1")
        self.assertEqual(meta["framework"]["release_date"], "2026-12-30")
        self.assertIn("Current framework version: **1.0.1**.", (repo / "README.md").read_text(encoding="utf-8"))
        changelog = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## Unreleased\n\n## 1.0.1 - 2026-12-30", changelog)
        self.assertIn("## 1.0.0\n\nFirst standalone release of the engine.", changelog)
        self.assertFalse((repo / "releases").exists())

        output = out.getvalue()
        self.assertIn("Release kind:     incremental", output)
        self.assertIn("make release-notes VERSION=1.0.1", output)
        self.assertIn("make release-check VERSION=1.0.1", output)
        self.assertIn("git switch -c release/v1.0.1", output)
        self.assertIn("PUBLISH=1 EXPECTED_SHA=", output)
        self.assertNotIn("git push origin main", output)
        self.assertNotIn("releases/bookworks", output)
        # Never commits, tags, or pushes during prepare.
        self.assertEqual(_git(repo, "tag", "--list"), "v1.0.0")

    def test_prepare_dry_run_validates_without_modifying_files(self) -> None:
        repo = _make_synthetic_repo(self.base)
        before = {
            name: (repo / name).read_text(encoding="utf-8")
            for name in ("VERSION", "VERSION.yml", "README.md", "CHANGELOG.md")
        }
        harness = FakePublishHarness(repo)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = rb.main(
                [
                    "prepare",
                    "--version",
                    "1.0.1",
                    "--release-date",
                    "2026-12-30",
                    "--dry-run",
                    "--root",
                    str(repo),
                ],
                runner=harness,
            )
        self.assertEqual(rc, 0)
        for name, text in before.items():
            self.assertEqual((repo / name).read_text(encoding="utf-8"), text)
        self.assertIn("DRY RUN", out.getvalue())
        self.assertIn("# BookWorks v1.0.1", out.getvalue())

    def test_prepare_distinguishes_initial_release_and_rejects_existing_tag(self) -> None:
        initial_changelog = (
            "# Changelog\n\n"
            "## Unreleased\n\n"
            "## 1.0.0\n\n"
            "First standalone release of the engine.\n"
        )
        repo = _make_synthetic_repo(self.base, version="1.0.0", changelog=initial_changelog, with_tag=False)
        harness = FakePublishHarness(repo)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = rb.main(
                ["--version", "1.0.0", "--release-date", "2026-12-30", "--dry-run", "--root", str(repo)],
                runner=harness,
            )
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn("Release kind:     initial", out.getvalue())

        # Once v1.0.0 exists, preparing 1.0.0 again must fail closed.
        _git(repo, "tag", "-a", "v1.0.0", "-m", "BookWorks v1.0.0")
        err = io.StringIO()
        with redirect_stderr(err):
            rc2 = rb.main(
                ["prepare", "--version", "1.0.0", "--release-date", "2026-12-30", "--root", str(repo)],
                runner=harness,
            )
        self.assertEqual(rc2, 1)
        self.assertIn("already exists", err.getvalue())

    def test_prepare_restores_files_on_failed_checks_and_rejects_placeholders(self) -> None:
        bad_changelog = "# Changelog\n\n## Unreleased\n\n- TODO fill in later\n\n## 1.0.0\n\nInitial.\n"
        repo = _make_synthetic_repo(self.base, changelog=bad_changelog)
        harness = FakePublishHarness(repo)
        err = io.StringIO()
        with redirect_stderr(err):
            rc = rb.main(
                ["prepare", "--version", "1.0.1", "--release-date", "2026-12-30", "--root", str(repo)],
                runner=harness,
            )
        self.assertEqual(rc, 1)
        self.assertIn("placeholder", err.getvalue())

        # Failing check must restore all modified files.
        repo2 = _make_synthetic_repo(self.base / "restore-case")
        before_version = (repo2 / "VERSION").read_text(encoding="utf-8")
        before_changelog = (repo2 / "CHANGELOG.md").read_text(encoding="utf-8")

        def failing_runner(cmd: list[str], cwd: Path) -> rb.CommandResult:
            if cmd[:2] == ["make", "test"]:
                return rb.CommandResult(1, "", "unit test failed")
            return rb.default_runner(cmd, cwd)

        err2 = io.StringIO()
        with redirect_stderr(err2):
            rc2 = rb.main(
                ["prepare", "--version", "1.0.1", "--release-date", "2026-12-30", "--root", str(repo2)],
                runner=failing_runner,
            )
        self.assertEqual(rc2, 1)
        self.assertEqual((repo2 / "VERSION").read_text(encoding="utf-8"), before_version)
        self.assertEqual((repo2 / "CHANGELOG.md").read_text(encoding="utf-8"), before_changelog)

    def test_release_notes_are_deterministic_and_refuse_top_level_releases_dir(self) -> None:
        repo = _make_synthetic_repo(self.base)
        harness = FakePublishHarness(repo)
        rb.prepare_release(
            root=repo, runner=harness, version="1.0.1", release_date="2026-12-30", skip_checks=True
        )
        notes_a = rb.render_release_notes(root=repo, version="1.0.1", runner=harness)
        notes_b = rb.render_release_notes(root=repo, version="1.0.1", runner=harness)
        self.assertEqual(notes_a, notes_b)
        self.assertIn("# BookWorks v1.0.1", notes_a)
        self.assertIn("Release date: 2026-12-30", notes_a)
        self.assertIn("Previous release tag: `v1.0.0`", notes_a)

        # Writing inside top-level releases/ must fail closed.
        err = io.StringIO()
        with redirect_stderr(err):
            rc = rb.main(
                [
                    "notes",
                    "--version",
                    "1.0.1",
                    "--output",
                    str(repo / "releases" / "v1.0.1.md"),
                    "--root",
                    str(repo),
                ],
                runner=harness,
            )
        self.assertEqual(rc, 1)
        self.assertIn("releases/", err.getvalue())
        self.assertFalse((repo / "releases").exists())

        # Writing to an explicit external path succeeds.
        external_notes = self.base / "v1.0.1-notes.md"
        rc_ok = rb.main(
            ["notes", "--version", "1.0.1", "--output", str(external_notes), "--root", str(repo)],
            runner=harness,
        )
        self.assertEqual(rc_ok, 0)
        self.assertEqual(external_notes.read_text(encoding="utf-8"), notes_a)

    def test_release_check_catches_inconsistent_metadata_and_forbidden_dirs(self) -> None:
        repo = _make_synthetic_repo(self.base)
        harness = FakePublishHarness(repo)
        rb.prepare_release(
            root=repo, runner=harness, version="1.0.1", release_date="2026-12-30", skip_checks=True
        )
        validated = rb.validate_release_state(root=repo, runner=harness, version="1.0.1", skip_checks=False)
        self.assertEqual(validated["version"], "1.0.1")
        self.assertEqual(validated["previous_tag"], "v1.0.0")

        # Mismatched README version fails closed.
        readme = repo / "README.md"
        original_readme = readme.read_text(encoding="utf-8")
        readme.write_text("# BookWorks\n\nCurrent framework version: **1.0.0**.\n", encoding="utf-8")
        with self.assertRaisesRegex(rb.ReleaseError, "README.md"):
            rb.validate_release_state(root=repo, runner=harness, version="1.0.1", skip_checks=True)
        readme.write_text(original_readme, encoding="utf-8")

        # Forbidden top-level releases/ directory fails closed.
        (repo / "releases").mkdir()
        with self.assertRaisesRegex(rb.ReleaseError, "Forbidden collection directory"):
            rb.validate_release_state(root=repo, runner=harness, version="1.0.1", skip_checks=True)
        (repo / "releases").rmdir()


class GuardedPublishTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = _make_synthetic_repo(self.base)
        harness = FakePublishHarness(self.repo)
        rb.prepare_release(
            root=self.repo, runner=harness, version="1.0.1", release_date="2026-12-30", skip_checks=True
        )
        _git(self.repo, "add", "VERSION", "VERSION.yml", "README.md", "CHANGELOG.md")
        _git(self.repo, "commit", "-m", "Prepare 1.0.1")
        self.head_sha = _git(self.repo, "rev-parse", "HEAD")

    def test_publish_defaults_to_dry_run_without_mutating_git_or_github(self) -> None:
        harness = FakePublishHarness(self.repo)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = rb.main(["publish", "--version", "1.0.1", "--root", str(self.repo)], runner=harness)
        self.assertEqual(rc, 0)
        self.assertIn("DRY RUN", out.getvalue())
        self.assertIn("# BookWorks v1.0.1", out.getvalue())
        self.assertFalse(any(cmd[:2] == ["git", "push"] for cmd in harness.commands))
        self.assertFalse(any(cmd[:2] == ["git", "tag"] and "-a" in cmd for cmd in harness.commands))
        self.assertFalse(any(cmd[:3] == ["gh", "release", "create"] for cmd in harness.commands))

    def test_publish_guards_fail_closed_on_missing_sha_ci_visibility_or_branch_mismatch(self) -> None:
        harness = FakePublishHarness(self.repo)
        with self.assertRaisesRegex(rb.ReleaseError, "EXPECTED_SHA"):
            rb.publish_release(root=self.repo, runner=harness, version="1.0.1", publish=True)

        # Private repo rejected.
        private_harness = FakePublishHarness(
            self.repo,
            github_repo={"full_name": "RayzorDuff/BookWorks", "id": 1516039577, "private": True},
        )
        with self.assertRaisesRegex(rb.ReleaseError, "non-public"):
            rb.publish_release(
                root=self.repo,
                runner=private_harness,
                version="1.0.1",
                publish=True,
                expected_sha=self.head_sha,
                skip_checks=True,
            )

        # Remote main mismatch rejected.
        mismatch_harness = FakePublishHarness(self.repo, main_sha="0" * 40)
        with self.assertRaisesRegex(rb.ReleaseError, "Remote main"):
            rb.publish_release(
                root=self.repo,
                runner=mismatch_harness,
                version="1.0.1",
                publish=True,
                expected_sha=self.head_sha,
                skip_checks=True,
            )

        # Missing green push CI run rejected (pull_request run is insufficient).
        pr_only_harness = FakePublishHarness(
            self.repo,
            ci_runs=[
                {
                    "id": 9002,
                    "name": "CI",
                    "head_sha": self.head_sha,
                    "event": "pull_request",
                    "head_branch": "main",
                    "status": "completed",
                    "conclusion": "success",
                }
            ],
        )
        with self.assertRaisesRegex(rb.ReleaseError, "push CI run"):
            rb.publish_release(
                root=self.repo,
                runner=pr_only_harness,
                version="1.0.1",
                publish=True,
                expected_sha=self.head_sha,
                skip_checks=True,
            )

    def test_publish_creates_annotated_tag_pushes_only_tag_and_supports_safe_retry(self) -> None:
        harness = FakePublishHarness(self.repo)
        result = rb.publish_release(
            root=self.repo,
            runner=harness,
            version="1.0.1",
            publish=True,
            expected_sha=self.head_sha,
            skip_checks=True,
        )
        self.assertEqual(result["tag_action"], "created_and_pushed")
        self.assertEqual(result["release_action"], "created")
        self.assertEqual(_git(self.repo, "cat-file", "-t", "v1.0.1"), "tag")
        self.assertEqual(_git(self.repo, "rev-parse", "v1.0.1^{commit}"), self.head_sha)
        # Verify main was NEVER pushed — only refs/tags/v1.0.1.
        pushes = [cmd for cmd in harness.commands if cmd[:2] == ["git", "push"]]
        self.assertEqual(pushes, [["git", "push", "origin", "refs/tags/v1.0.1"]])
        self.assertIsNotNone(harness.captured_notes)
        assert harness.captured_notes is not None
        self.assertIn("# BookWorks v1.0.1", harness.captured_notes)

        # Partial-completion retry: tag exists locally & remotely, GitHub release not yet created.
        retry_harness = FakePublishHarness(
            self.repo,
            remote_tags={"v1.0.1": self.head_sha},
            existing_release=None,
        )
        retry = rb.publish_release(
            root=self.repo,
            runner=retry_harness,
            version="1.0.1",
            publish=True,
            expected_sha=self.head_sha,
            skip_checks=True,
        )
        self.assertEqual(retry["tag_action"], "verified_existing")
        self.assertEqual(retry["release_action"], "created")
        self.assertFalse(any(cmd[:2] == ["git", "push"] for cmd in retry_harness.commands))

        # Full idempotent retry: both tag and release already exist.
        done_harness = FakePublishHarness(
            self.repo,
            remote_tags={"v1.0.1": self.head_sha},
            existing_release={"html_url": "https://github.com/RayzorDuff/BookWorks/releases/tag/v1.0.1"},
        )
        done = rb.publish_release(
            root=self.repo,
            runner=done_harness,
            version="1.0.1",
            publish=True,
            expected_sha=self.head_sha,
            skip_checks=True,
        )
        self.assertEqual(done["tag_action"], "verified_existing")
        self.assertEqual(done["release_action"], "already_exists")
        self.assertFalse(any(cmd[:3] == ["gh", "release", "create"] for cmd in done_harness.commands))

    def test_publish_refuses_to_overwrite_existing_tag_on_wrong_commit(self) -> None:
        prior_sha = _git(self.repo, "rev-parse", "v1.0.0^{commit}")
        harness = FakePublishHarness(self.repo, remote_tags={"v1.0.1": prior_sha})
        with self.assertRaisesRegex(rb.ReleaseError, "immutable remote tag"):
            rb.publish_release(
                root=self.repo,
                runner=harness,
                version="1.0.1",
                publish=True,
                expected_sha=self.head_sha,
                skip_checks=True,
            )


if __name__ == "__main__":
    unittest.main()
