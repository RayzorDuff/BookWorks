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

SYNTHETIC_REPO = "example-org/example-engine"
SYNTHETIC_REPO_ID = 9990001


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
    origin_url: str = f"https://github.com/{SYNTHETIC_REPO}.git",
) -> Path:
    repo = base / "engine"
    repo.mkdir(parents=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "Synthetic Maintainer")
    _git(repo, "config", "user.email", "maintainer@example.invalid")
    _git(repo, "remote", "add", "origin", origin_url)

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
        main_sha_sequence: list[str] | None = None,
        ci_runs: list[dict] | None = None,
        ci_jobs: list[dict] | None = None,
        # remote_tags maps tag -> (tag_obj_sha_or_None, commit_sha)
        # When tag_obj_sha is None, simulates a lightweight remote tag (no ^{}).
        remote_tags: dict[str, tuple[str | None, str]] | None = None,
        existing_release: dict | None = None,
        release_lookup_error: tuple[int, str] | None = None,
    ) -> None:
        self.repo = repo
        self.head_sha = _git(repo, "rev-parse", "HEAD")
        self.github_repo = github_repo or {
            "full_name": SYNTHETIC_REPO,
            "id": SYNTHETIC_REPO_ID,
            "private": False,
        }
        self.main_sha = main_sha or self.head_sha
        self.main_sha_sequence = list(main_sha_sequence or [])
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
        self.ci_jobs = (
            ci_jobs
            if ci_jobs is not None
            else [{"id": 7001, "name": "engine", "status": "completed", "conclusion": "success"}]
        )
        self.remote_tags: dict[str, tuple[str | None, str]] = dict(remote_tags or {})
        self.existing_release = existing_release
        self.release_lookup_error = release_lookup_error
        self.commands: list[list[str]] = []
        self.captured_notes: str | None = None

    def __call__(self, command: list[str], cwd: Path) -> rb.CommandResult:
        self.commands.append(list(command))
        if command[:2] == ["make", "test"] or command[:2] == ["make", "examples"]:
            return rb.CommandResult(0, f"synthetic {command[1]} ok\n")
        if command[:2] == ["git", "ls-remote"]:
            lines = []
            for tag, (tag_obj_sha, commit_sha) in self.remote_tags.items():
                if f"refs/tags/{tag}" in command:
                    if tag_obj_sha is not None:
                        lines.append(f"{tag_obj_sha}\trefs/tags/{tag}")
                        lines.append(f"{commit_sha}\trefs/tags/{tag}^{{}}")
                    else:
                        # Lightweight tag: only direct commit SHA, no ^{}.
                        lines.append(f"{commit_sha}\trefs/tags/{tag}")
            return rb.CommandResult(0, "\n".join(lines) + ("\n" if lines else ""))
        if command[:2] == ["git", "push"]:
            ref = command[-1]
            if ref.startswith("refs/tags/"):
                tag = ref.removeprefix("refs/tags/")
                tag_obj = _git(cwd, "rev-parse", f"refs/tags/{tag}")
                commit_sha = _git(cwd, "rev-parse", f"{tag}^{{commit}}")
                obj_type = _git(cwd, "cat-file", "-t", f"refs/tags/{tag}")
                self.remote_tags[tag] = (tag_obj if obj_type == "tag" else None, commit_sha)
            return rb.CommandResult(0, f"synthetic pushed {ref}\n")
        if command[:2] == ["gh", "api"]:
            endpoint = command[2]
            if endpoint == f"repos/{self.github_repo['full_name']}" or endpoint == f"repos/{SYNTHETIC_REPO}":
                return rb.CommandResult(0, json.dumps(self.github_repo))
            if endpoint.endswith("/branches/main"):
                sha = self.main_sha_sequence.pop(0) if self.main_sha_sequence else self.main_sha
                return rb.CommandResult(0, json.dumps({"commit": {"sha": sha}}))
            if "/actions/runs?" in endpoint:
                return rb.CommandResult(0, json.dumps({"workflow_runs": self.ci_runs}))
            if endpoint.endswith("/jobs"):
                return rb.CommandResult(0, json.dumps({"jobs": self.ci_jobs}))
            if "/releases/tags/" in endpoint:
                if self.release_lookup_error is not None:
                    code, err_text = self.release_lookup_error
                    return rb.CommandResult(code, "", err_text)
                if self.existing_release is not None:
                    return rb.CommandResult(0, json.dumps(self.existing_release))
                return rb.CommandResult(1, "", "gh: Not Found (HTTP 404)")
            return rb.CommandResult(1, "", f"unexpected gh api endpoint: {endpoint}")
        if command[:3] == ["gh", "release", "create"]:
            notes_idx = command.index("--notes-file") + 1
            self.captured_notes = Path(command[notes_idx]).read_text(encoding="utf-8")
            tag = command[3]
            return rb.CommandResult(0, f"https://github.com/{SYNTHETIC_REPO}/releases/tag/{tag}\n")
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
                    "1.1.0",
                    "--release-date",
                    "2026-12-30",
                    "--root",
                    str(repo),
                ],
                runner=harness,
            )
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual((repo / "VERSION").read_text(encoding="utf-8"), "1.1.0\n")
        meta = yaml.safe_load((repo / "VERSION.yml").read_text(encoding="utf-8"))
        self.assertEqual(meta["framework"]["version"], "1.1.0")
        self.assertEqual(meta["framework"]["release_date"], "2026-12-30")
        self.assertIn("Current framework version: **1.1.0**.", (repo / "README.md").read_text(encoding="utf-8"))
        changelog = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## Unreleased\n\n## 1.1.0 - 2026-12-30", changelog)
        self.assertIn("## 1.0.0\n\nFirst standalone release of the engine.", changelog)
        self.assertFalse((repo / "releases").exists())

        output = out.getvalue()
        self.assertIn("Release kind:     incremental", output)
        self.assertIn("make release-notes VERSION=1.1.0", output)
        self.assertIn("make release-check VERSION=1.1.0", output)
        self.assertIn("git switch -c release/v1.1.0", output)
        self.assertNotIn("git push origin main", output)
        self.assertNotIn("releases/bookworks", output)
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
                    "1.1.0",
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
                ["prepare", "--version", "1.1.0", "--release-date", "2026-12-30", "--root", str(repo)],
                runner=harness,
            )
        self.assertEqual(rc, 1)
        self.assertIn("placeholder", err.getvalue())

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
                ["prepare", "--version", "1.1.0", "--release-date", "2026-12-30", "--root", str(repo2)],
                runner=failing_runner,
            )
        self.assertEqual(rc2, 1)
        self.assertEqual((repo2 / "VERSION").read_text(encoding="utf-8"), before_version)
        self.assertEqual((repo2 / "CHANGELOG.md").read_text(encoding="utf-8"), before_changelog)

    def test_release_notes_are_deterministic_and_refuse_top_level_releases_dir(self) -> None:
        repo = _make_synthetic_repo(self.base)
        harness = FakePublishHarness(repo)
        rb.prepare_release(
            root=repo, runner=harness, version="1.1.0", release_date="2026-12-30", skip_checks=True
        )
        notes_a = rb.render_release_notes(root=repo, version="1.1.0", runner=harness)
        notes_b = rb.render_release_notes(root=repo, version="1.1.0", runner=harness)
        self.assertEqual(notes_a, notes_b)
        self.assertIn("# BookWorks v1.1.0", notes_a)
        self.assertIn("Release date: 2026-12-30", notes_a)
        self.assertIn("Previous release tag: `v1.0.0`", notes_a)

        err = io.StringIO()
        with redirect_stderr(err):
            rc = rb.main(
                [
                    "notes",
                    "--version",
                    "1.1.0",
                    "--output",
                    str(repo / "releases" / "v1.1.0.md"),
                    "--root",
                    str(repo),
                ],
                runner=harness,
            )
        self.assertEqual(rc, 1)
        self.assertIn("releases/", err.getvalue())
        self.assertFalse((repo / "releases").exists())

    def test_release_check_enforces_both_dates_status_ancestry_and_forbidden_dirs(self) -> None:
        repo = _make_synthetic_repo(self.base)
        harness = FakePublishHarness(repo)
        rb.prepare_release(
            root=repo, runner=harness, version="1.1.0", release_date="2026-12-30", skip_checks=True
        )
        validated = rb.validate_release_state(root=repo, runner=harness, version="1.1.0", skip_checks=False)
        self.assertEqual(validated["version"], "1.1.0")
        self.assertEqual(validated["release_date"], "2026-12-30")

        # 1. Incremental release missing date in CHANGELOG heading fails closed.
        cl = repo / "CHANGELOG.md"
        orig_cl = cl.read_text(encoding="utf-8")
        cl.write_text(orig_cl.replace("## 1.1.0 - 2026-12-30", "## 1.1.0"), encoding="utf-8")
        with self.assertRaisesRegex(rb.ReleaseError, "dated heading"):
            rb.validate_release_state(root=repo, runner=harness, version="1.1.0", skip_checks=True)
        cl.write_text(orig_cl, encoding="utf-8")

        # 2. Incremental release missing release_date in VERSION.yml fails closed.
        vy = repo / "VERSION.yml"
        orig_vy = vy.read_text(encoding="utf-8")
        vy.write_text(
            yaml.safe_dump({"framework": {"name": "BookWorks", "version": "1.1.0", "status": "released"}}),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(rb.ReleaseError, "framework.release_date"):
            rb.validate_release_state(root=repo, runner=harness, version="1.1.0", skip_checks=True)

        # 3. Non-'released' status fails closed.
        vy.write_text(
            yaml.safe_dump(
                {"framework": {"name": "BookWorks", "version": "1.1.0", "status": "draft", "release_date": "2026-12-30"}}
            ),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(rb.ReleaseError, "framework.status"):
            rb.validate_release_state(root=repo, runner=harness, version="1.1.0", skip_checks=True)
        vy.write_text(orig_vy, encoding="utf-8")

        # 4. Divergent unmerged prior tag (not ancestor of HEAD) fails closed.
        _git(repo, "add", "VERSION", "VERSION.yml", "README.md", "CHANGELOG.md")
        _git(repo, "commit", "-m", "Prep 1.1.0")
        orig_branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        _git(repo, "checkout", "--orphan", "unmerged-side")
        _git(repo, "commit", "-m", "Unrelated commit")
        _git(repo, "tag", "-a", "v1.0.5", "-m", "Side tag")
        _git(repo, "checkout", orig_branch)
        with self.assertRaisesRegex(rb.ReleaseError, "not an ancestor"):
            rb.validate_release_state(root=repo, runner=harness, version="1.1.0", skip_checks=True)


class GuardedPublishSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = _make_synthetic_repo(self.base)
        harness = FakePublishHarness(self.repo)
        rb.prepare_release(
            root=self.repo, runner=harness, version="1.1.0", release_date="2026-12-30", skip_checks=True
        )
        _git(self.repo, "add", "VERSION", "VERSION.yml", "README.md", "CHANGELOG.md")
        _git(self.repo, "commit", "-m", "Prepare 1.1.0")
        self.head_sha = _git(self.repo, "rev-parse", "HEAD")

    def test_dry_run_shows_unmet_readiness_and_never_prints_credentials(self) -> None:
        _git(
            self.repo,
            "remote",
            "set-url",
            "origin",
            f"https://super-secret-token-value@github.com/{SYNTHETIC_REPO}.git",
        )
        harness = FakePublishHarness(self.repo)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = rb.main(
                [
                    "publish",
                    "--version",
                    "1.1.0",
                    "--repo",
                    SYNTHETIC_REPO,
                    "--expected-repo-id",
                    str(SYNTHETIC_REPO_ID),
                    "--root",
                    str(self.repo),
                ],
                runner=harness,
            )
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("NOT READY FOR PUBLICATION", text)
        self.assertIn("EXPECTED_SHA is not set", text)
        self.assertIn("not verified in offline dry-run", text)
        self.assertNotIn("super-secret-token-value", text)
        self.assertFalse(any(cmd[:2] == ["git", "push"] for cmd in harness.commands))

    def test_rejects_bad_hosts_pushurl_mismatch_multi_push_and_url_rewrites(self) -> None:
        harness = FakePublishHarness(self.repo)

        # 1. Unexpected host (suffix trick) rejected.
        _git(self.repo, "remote", "set-url", "origin", f"https://evil-github.com/{SYNTHETIC_REPO}.git")
        with self.assertRaisesRegex(rb.ReleaseError, "Unexpected Git host"):
            rb.publish_release(
                root=self.repo, runner=harness, version="1.1.0", publish=True,
                expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID, skip_checks=True,
            )

        # 2. Fetch URL matches, but configured pushurl targets another repo -> rejected.
        _git(self.repo, "remote", "set-url", "origin", f"https://github.com/{SYNTHETIC_REPO}.git")
        _git(self.repo, "remote", "set-url", "--push", "origin", "https://github.com/other-org/other-repo.git")
        with self.assertRaisesRegex(rb.ReleaseError, "not expected repository"):
            rb.publish_release(
                root=self.repo, runner=harness, version="1.1.0", publish=True,
                expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID, skip_checks=True,
            )

        # 3. Multiple push destinations -> rejected.
        _git(self.repo, "remote", "set-url", "--push", "origin", f"https://github.com/{SYNTHETIC_REPO}.git")
        _git(self.repo, "remote", "set-url", "--add", "--push", "origin", f"git@github.com:{SYNTHETIC_REPO}.git")
        with self.assertRaisesRegex(rb.ReleaseError, "2 push destinations"):
            rb.publish_release(
                root=self.repo, runner=harness, version="1.1.0", publish=True,
                expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID, skip_checks=True,
            )

        # 4. Git url.*.pushInsteadOf redirecting to another repository -> rejected
        #    both on origin push resolution AND on explicit canonical tag push.
        _git(self.repo, "config", "--unset-all", "remote.origin.pushurl")
        _git(self.repo, "config", "url.https://github.com/attacker/hijack.git.pushInsteadOf", f"https://github.com/{SYNTHETIC_REPO}.git")
        with self.assertRaisesRegex(rb.ReleaseError, "attacker/hijack"):
            rb.publish_release(
                root=self.repo, runner=harness, version="1.1.0", publish=True,
                expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID, skip_checks=True,
            )
        with self.assertRaisesRegex(rb.ReleaseError, "Git URL rewrite"):
            rb.publish_release(
                root=self.repo, runner=harness, version="1.1.0", publish=True,
                expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID,
                canonical_tag_push=True, skip_checks=True,
            )
        _git(self.repo, "config", "--unset-all", "url.https://github.com/attacker/hijack.git.pushInsteadOf")

    def test_disabled_pushurl_requires_explicit_canonical_tag_push_without_mutating_config(self) -> None:
        _git(self.repo, "remote", "set-url", "--push", "origin", "no_push")
        harness = FakePublishHarness(self.repo)

        # Without explicit canonical tag push, disabled pushurl fails cleanly.
        with self.assertRaisesRegex(rb.ReleaseError, "intentionally disabled"):
            rb.publish_release(
                root=self.repo, runner=harness, version="1.1.0", publish=True,
                expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID, skip_checks=True,
            )

        # With canonical_tag_push=True, pushes tag directly to canonical URL and leaves pushurl=no_push intact!
        result = rb.publish_release(
            root=self.repo, runner=harness, version="1.1.0", publish=True,
            expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID,
            canonical_tag_push=True, skip_checks=True,
        )
        self.assertEqual(result["tag_action"], "created_and_pushed")
        self.assertEqual(result["release_action"], "created")
        self.assertEqual(_git(self.repo, "remote", "get-url", "--push", "origin"), "no_push")
        pushes = [cmd for cmd in harness.commands if cmd[:2] == ["git", "push"]]
        self.assertEqual(pushes, [["git", "push", f"https://github.com/{SYNTHETIC_REPO}.git", "refs/tags/v1.1.0"]])

    def test_rejects_repo_id_mismatch_missing_ci_job_non_404_release_error_and_midflight_main_drift(self) -> None:
        # 1. Repository ID mismatch fails closed.
        bad_id = FakePublishHarness(
            self.repo,
            github_repo={"full_name": SYNTHETIC_REPO, "id": 12345, "private": False},
        )
        with self.assertRaisesRegex(rb.ReleaseError, "Repository ID mismatch"):
            rb.publish_release(
                root=self.repo, runner=bad_id, version="1.1.0", publish=True,
                expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID, skip_checks=True,
            )

        # 2. Successful workflow run lacking the required 'engine' job fails closed.
        missing_job = FakePublishHarness(
            self.repo,
            ci_jobs=[{"id": 7002, "name": "other-job", "status": "completed", "conclusion": "success"}],
        )
        with self.assertRaisesRegex(rb.ReleaseError, "required job 'engine'"):
            rb.publish_release(
                root=self.repo, runner=missing_job, version="1.1.0", publish=True,
                expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID, skip_checks=True,
            )

        # 3. Non-404 API error when looking up existing release fails closed (never assumes not-found).
        api_err = FakePublishHarness(self.repo, release_lookup_error=(1, "HTTP 500 Internal Server Error"))
        with self.assertRaisesRegex(rb.ReleaseError, "Unexpected GitHub API error"):
            rb.publish_release(
                root=self.repo, runner=api_err, version="1.1.0", publish=True,
                expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID, skip_checks=True,
            )
        self.assertFalse(any(cmd[:3] == ["gh", "release", "create"] for cmd in api_err.commands))

        # 4. Pre-mutation re-check catches remote main advancing before tag push.
        _git(self.repo, "tag", "-d", "v1.1.0")
        drift_harness = FakePublishHarness(
            self.repo,
            main_sha_sequence=[self.head_sha, "f" * 40],
        )
        with self.assertRaisesRegex(rb.ReleaseError, "Remote main"):
            rb.publish_release(
                root=self.repo, runner=drift_harness, version="1.1.0", publish=True,
                expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID, skip_checks=True,
            )
        self.assertFalse(any(cmd[:2] == ["git", "push"] for cmd in drift_harness.commands))

    def test_remote_lightweight_tag_and_tag_object_mismatch_rejected_and_remote_only_retry_does_not_fabricate_local_tag(self) -> None:
        # 1. Negative retry: remote lightweight tag (no ^{}) pointing to expected_sha -> REJECTED!
        lw_harness = FakePublishHarness(self.repo, remote_tags={"v1.1.0": (None, self.head_sha)})
        with self.assertRaisesRegex(rb.ReleaseError, "lightweight"):
            rb.publish_release(
                root=self.repo, runner=lw_harness, version="1.1.0", publish=True,
                expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID, skip_checks=True,
            )

        # 2. Positive retry: remote annotated peeled tag exists, local tag does NOT exist ->
        #    must NOT fabricate a new local tag, must NOT push, and creates GitHub release cleanly.
        remote_tag_obj = "a" * 40
        remote_only = FakePublishHarness(
            self.repo,
            remote_tags={"v1.1.0": (remote_tag_obj, self.head_sha)},
            existing_release=None,
        )
        res = rb.publish_release(
            root=self.repo, runner=remote_only, version="1.1.0", publish=True,
            expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID, skip_checks=True,
        )
        self.assertEqual(res["tag_action"], "verified_existing_remote")
        self.assertEqual(res["release_action"], "created")
        self.assertFalse(any(cmd[:3] == ["git", "tag", "-a"] for cmd in remote_only.commands))
        self.assertFalse(any(cmd[:2] == ["git", "push"] for cmd in remote_only.commands))
        self.assertNotIn("v1.1.0", _git(self.repo, "tag", "--list").splitlines())

        # 3. Negative retry: local annotated tag exists with a DIFFERENT tag object SHA than remote -> REJECTED!
        _git(self.repo, "tag", "-a", "v1.1.0", "-m", "Different local tag", self.head_sha)
        mismatch_obj = FakePublishHarness(
            self.repo,
            remote_tags={"v1.1.0": ("b" * 40, self.head_sha)},
        )
        with self.assertRaisesRegex(rb.ReleaseError, "differs from immutable remote tag object"):
            rb.publish_release(
                root=self.repo, runner=mismatch_obj, version="1.1.0", publish=True,
                expected_sha=self.head_sha, repo=SYNTHETIC_REPO, expected_repo_id=SYNTHETIC_REPO_ID, skip_checks=True,
            )


if __name__ == "__main__":
    unittest.main()
