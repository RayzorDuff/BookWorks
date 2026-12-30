#!/usr/bin/env python3
"""Standalone BookWorks release preparation, notes rendering, validation, and guarded publication.

Subcommands:
  prepare   Update VERSION, VERSION.yml, README.md, and CHANGELOG.md for a release PR
            (never commits, pushes, tags, or publishes; supports --dry-run).
  notes     Render deterministic Markdown release notes from the reviewed CHANGELOG.md
            section (stdout or explicit local file; refuses top-level releases/).
  check     Validate consistent release metadata, changelog, notes, tag history, and
            engine test/example checks.
  publish   Dry-run plan by default; with --publish --expected-sha <sha>, verifies the
            public repository, clean checkout, approved main commit, green push CI, and
            immutable tags before creating an annotated vX.Y.Z tag and GitHub release.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import datetime as dt
import json
import pathlib
import re
import subprocess
import sys
import tempfile
from typing import Any, Callable, Iterable

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_PUBLIC_REPO = "RayzorDuff/BookWorks"
DEFAULT_CI_WORKFLOW = "CI"
FORBIDDEN_ENGINE_DIRS = (
    "publications",
    "catalogs",
    "research",
    "archive",
    "migration",
    "releases",
    "composites",
)

SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$"
)
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
README_VERSION_RE = re.compile(
    r"^(Current framework version:\s*\*\*)([^*]+)(\*\*\.)$", re.MULTILINE
)
CHANGELOG_HEADING_RE = re.compile(
    r"^##\s+(?:\[)?(?P<label>[^\]\n]+?)(?:\])?(?:\s+-\s+(?P<date>\d{4}-\d{2}-\d{2}))?\s*$",
    re.MULTILINE,
)
PLACEHOLDER_RE = re.compile(
    r"(?:\bTODO\b|\bTBD\b|\bFIXME\b|\bXXX\b|\[placeholder\]|<insert\b)",
    re.IGNORECASE,
)


class ReleaseError(RuntimeError):
    """Structured fail-closed error for release operations."""


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str = ""


Runner = Callable[[list[str], pathlib.Path], CommandResult]


def default_runner(command: list[str], cwd: pathlib.Path) -> CommandResult:
    proc = subprocess.run(
        command,
        cwd=cwd,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return CommandResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def parse_semver(version: str) -> tuple[int, int, int, int, tuple[tuple[int, int | str], ...]]:
    match = SEMVER_RE.fullmatch(version.strip())
    if not match:
        raise ReleaseError(f"Invalid semantic version: {version!r}")
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    prerelease = match.group(4)
    if not prerelease:
        return (major, minor, patch, 1, ())
    parts: list[tuple[int, int | str]] = []
    for token in prerelease.split("."):
        if token.isdigit():
            parts.append((0, int(token)))
        else:
            parts.append((1, token))
    return (major, minor, patch, 0, tuple(parts))


def validate_release_date(value: str) -> str:
    try:
        parsed = dt.date.fromisoformat(value)
    except ValueError as exc:
        raise ReleaseError(f"Invalid release date {value!r}; expected YYYY-MM-DD") from exc
    return parsed.isoformat()


def standalone_engine(root: pathlib.Path = ROOT) -> bool:
    """The standalone engine repository has no top-level publications directory."""
    return not (root / "publications").is_dir()


def tag_prefix(root: pathlib.Path = ROOT) -> str:
    return "v" if standalone_engine(root) else "bookworks-v"


def tag_name(version: str, root: pathlib.Path = ROOT) -> str:
    return f"{tag_prefix(root)}{version}"


def check_targets(root: pathlib.Path = ROOT) -> tuple[str, str]:
    return ("test", "examples") if standalone_engine(root) else ("validate", "build")


def ensure_git_repository(root: pathlib.Path, runner: Runner) -> None:
    result = runner(["git", "rev-parse", "--show-toplevel"], root)
    if result.returncode != 0:
        raise ReleaseError("Release helper must run inside a Git working tree.")
    top = pathlib.Path(result.stdout.strip()).resolve()
    if top != root.resolve():
        raise ReleaseError(f"Git root ({top}) does not match BookWorks root ({root.resolve()}).")


def ensure_clean_tree(root: pathlib.Path, runner: Runner, *, allow_dirty: bool = False) -> None:
    status = runner(["git", "status", "--porcelain"], root)
    if status.returncode != 0:
        raise ReleaseError(status.stderr.strip() or status.stdout.strip() or "Unable to inspect Git status.")
    if status.stdout.strip() and not allow_dirty:
        raise ReleaseError(
            "Working tree is not clean. Commit or stash changes first, "
            "or rerun with --allow-dirty / ALLOW_DIRTY=1 for preparation only."
        )


def ensure_no_forbidden_engine_dirs(root: pathlib.Path) -> None:
    if not standalone_engine(root):
        return
    present = [name for name in FORBIDDEN_ENGINE_DIRS if (root / name).exists()]
    if present:
        raise ReleaseError(
            "Forbidden collection directory present in standalone engine: " + ", ".join(present)
        )


def ensure_output_not_in_releases(output_path: pathlib.Path, root: pathlib.Path) -> None:
    if not standalone_engine(root):
        return
    resolved_out = output_path.expanduser().resolve(strict=False)
    forbidden = (root / "releases").resolve(strict=False)
    try:
        resolved_out.relative_to(forbidden)
    except ValueError:
        return
    raise ReleaseError(
        "Refusing to write release notes under a top-level releases/ directory; "
        "public engine CI forbids top-level releases/. Output to stdout or a path outside releases/."
    )


def list_release_tags(root: pathlib.Path, runner: Runner) -> list[tuple[str, str]]:
    """Return ``[(version, tag)]`` sorted ascending by SemVer."""
    prefix = tag_prefix(root)
    result = runner(["git", "tag", "--list", f"{prefix}*"], root)
    if result.returncode != 0:
        raise ReleaseError(result.stderr.strip() or "Unable to list Git tags.")
    parsed: list[tuple[str, str]] = []
    for raw in result.stdout.splitlines():
        name = raw.strip()
        if not name.startswith(prefix):
            continue
        ver = name.removeprefix(prefix)
        if SEMVER_RE.fullmatch(ver):
            parsed.append((ver, name))
    parsed.sort(key=lambda item: parse_semver(item[0]))
    return parsed


def load_version_metadata(path: pathlib.Path) -> dict[str, Any]:
    if not path.is_file():
        raise ReleaseError(f"Missing required version metadata: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ReleaseError(f"Expected a YAML mapping in {path}")
    framework = data.get("framework")
    if not isinstance(framework, dict):
        raise ReleaseError(f"Expected framework mapping in {path}")
    return data


def read_readme_version(text: str) -> str:
    match = README_VERSION_RE.search(text)
    if not match:
        raise ReleaseError("Could not locate 'Current framework version: **...**.' in README.md")
    return match.group(2).strip()


def update_readme(text: str, version: str) -> str:
    updated, count = README_VERSION_RE.subn(rf"\g<1>{version}\g<3>", text, count=1)
    if count != 1:
        raise ReleaseError("Could not locate 'Current framework version: **...**.' in README.md")
    return updated


@dataclass(frozen=True)
class ChangelogSection:
    label: str
    date: str | None
    body: str
    start: int
    end: int
    heading_end: int


def parse_changelog_sections(text: str) -> list[ChangelogSection]:
    matches = list(CHANGELOG_HEADING_RE.finditer(text))
    sections: list[ChangelogSection] = []
    for idx, match in enumerate(matches):
        start = match.start()
        heading_end = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = text[heading_end:end].strip()
        sections.append(
            ChangelogSection(
                label=match.group("label").strip(),
                date=match.group("date"),
                body=body,
                start=start,
                end=end,
                heading_end=heading_end,
            )
        )
    return sections


def find_changelog_section(text: str, label: str) -> ChangelogSection | None:
    for section in parse_changelog_sections(text):
        if section.label.lower() == label.lower():
            return section
    return None


def validate_notes_body(body: str, *, version: str) -> None:
    if not body.strip():
        raise ReleaseError(f"CHANGELOG.md section for {version} is empty; add reviewed release notes first.")
    placeholder = PLACEHOLDER_RE.search(body)
    if placeholder:
        raise ReleaseError(
            f"CHANGELOG.md section for {version} contains placeholder text ({placeholder.group(0)!r}); "
            "replace placeholders with reviewed release notes."
        )


def promote_changelog(text: str, *, version: str, release_date: str) -> str:
    """Create or verify a dated release section while preserving Unreleased and earlier entries."""
    unreleased = find_changelog_section(text, "Unreleased")
    if unreleased is None:
        raise ReleaseError("CHANGELOG.md must contain a '## Unreleased' section.")
    existing = find_changelog_section(text, version)
    if existing is not None:
        validate_notes_body(existing.body, version=version)
        expected_heading = f"## {version} - {release_date}"
        current_heading = text[existing.start : existing.heading_end].strip()
        if current_heading == expected_heading:
            return text
        return text[: existing.start] + expected_heading + text[existing.heading_end :]

    validate_notes_body(unreleased.body, version=version)
    before = text[: unreleased.start]
    after = text[unreleased.end :].lstrip("\n")
    promoted = (
        f"## Unreleased\n\n"
        f"## {version} - {release_date}\n\n"
        f"{unreleased.body.strip()}\n"
    )
    if after:
        promoted += "\n" + after
    return before + promoted


def render_release_notes(
    *,
    root: pathlib.Path,
    version: str,
    runner: Runner | None = None,
    changelog_text: str | None = None,
    release_date_override: str | None = None,
) -> str:
    """Render deterministic, human-readable Markdown release notes from CHANGELOG.md."""
    parse_semver(version)
    changelog = (
        changelog_text
        if changelog_text is not None
        else (root / "CHANGELOG.md").read_text(encoding="utf-8")
    )
    section = find_changelog_section(changelog, version)
    if section is None:
        raise ReleaseError(
            f"CHANGELOG.md has no section for version {version}. "
            f"Prepare the release section before generating release notes."
        )
    validate_notes_body(section.body, version=version)

    release_date = release_date_override or section.date
    if release_date is None and (root / "VERSION.yml").is_file():
        meta = load_version_metadata(root / "VERSION.yml")
        fw = meta["framework"]
        if str(fw.get("version") or "").strip() == version and fw.get("release_date"):
            release_date = str(fw["release_date"]).strip()

    prior_tag: str | None = None
    if runner is not None:
        try:
            tags = list_release_tags(root, runner)
            earlier = [t for v, t in tags if parse_semver(v) < parse_semver(version)]
            if earlier:
                prior_tag = earlier[-1]
        except ReleaseError:
            prior_tag = None

    lines: list[str] = [f"# BookWorks v{version}", ""]
    if release_date:
        lines.append(f"Release date: {release_date}")
    lines.append("License: MPL-2.0")
    lines.append("")

    # Preserve curated prose and structured subsections from the reviewed changelog section.
    body_lines = section.body.splitlines()
    has_subheadings = any(line.startswith("### ") for line in body_lines)
    if has_subheadings:
        # Emit any opening paragraph before the first ### under ## Summary.
        intro: list[str] = []
        rest_start = 0
        for idx, line in enumerate(body_lines):
            if line.startswith("### "):
                rest_start = idx
                break
            intro.append(line)
        else:
            rest_start = len(body_lines)
        intro_text = "\n".join(intro).strip()
        if intro_text:
            lines.extend(["## Summary", "", intro_text, ""])
        rest_text = "\n".join(body_lines[rest_start:]).strip()
        if rest_text:
            lines.extend([rest_text, ""])
    else:
        # Split opening summary prose from bullet list if both are present.
        bullet_idx = next(
            (i for i, line in enumerate(body_lines) if line.lstrip().startswith(("- ", "* "))),
            None,
        )
        if bullet_idx is None:
            lines.extend(["## Summary", "", section.body.strip(), ""])
        else:
            intro_text = "\n".join(body_lines[:bullet_idx]).strip()
            bullets_text = "\n".join(body_lines[bullet_idx:]).strip()
            if intro_text:
                lines.extend(["## Summary", "", intro_text, ""])
            if bullets_text:
                lines.extend(["## Changes", "", bullets_text, ""])

    lines.extend(
        [
            "## Release Metadata",
            "",
            f"- Engine version: `{version}`",
            f"- Release tag: `{tag_name(version, root)}`",
        ]
    )
    if prior_tag:
        lines.append(f"- Previous release tag: `{prior_tag}`")
    lines.append("")
    return "\n".join(lines)


def _check_version_progression(
    *,
    version: str,
    existing_tags: list[tuple[str, str]],
    root: pathlib.Path,
    allow_existing_tag: bool = False,
) -> tuple[str, str | None]:
    """Return ``(release_kind, previous_tag)`` or fail closed on invalid progression."""
    target_key = parse_semver(version)
    target_tag = tag_name(version, root)
    if not existing_tags:
        return "initial", None

    tag_map = {v: t for v, t in existing_tags}
    if version in tag_map:
        if allow_existing_tag:
            earlier = [t for v, t in existing_tags if parse_semver(v) < target_key]
            return ("initial" if not earlier else "incremental"), (earlier[-1] if earlier else None)
        raise ReleaseError(
            f"Tag {target_tag} already exists. Published release tags are immutable and must never be rewritten."
        )

    highest_version, highest_tag = existing_tags[-1]
    if target_key <= parse_semver(highest_version):
        raise ReleaseError(
            f"Target version {version} must be greater than the latest published tag {highest_tag}."
        )
    return "incremental", highest_tag


def run_engine_checks(root: pathlib.Path, runner: Runner, *, skip_checks: bool) -> None:
    if skip_checks:
        return
    for target in check_targets(root):
        print(f"Running make {target} ...")
        result = runner(["make", target], root)
        combined = (result.stdout or "") + (result.stderr or "")
        if combined:
            print(combined, end="" if combined.endswith("\n") else "\n")
        if result.returncode != 0:
            raise ReleaseError(f"make {target} failed with exit code {result.returncode}")


def validate_release_state(
    *,
    root: pathlib.Path,
    runner: Runner,
    version: str | None = None,
    skip_checks: bool = False,
    allow_existing_tag: bool = True,
) -> dict[str, Any]:
    """Validate release metadata, changelog, release notes, tags, and engine checks."""
    ensure_git_repository(root, runner)
    ensure_no_forbidden_engine_dirs(root)

    version_path = root / "VERSION"
    metadata_path = root / "VERSION.yml"
    readme_path = root / "README.md"
    changelog_path = root / "CHANGELOG.md"
    for required in (version_path, metadata_path, readme_path, changelog_path):
        if not required.is_file():
            raise ReleaseError(f"Missing required release file: {required.name}")

    file_version = version_path.read_text(encoding="utf-8").strip()
    parse_semver(file_version)
    target_version = version or file_version
    parse_semver(target_version)

    if file_version != target_version:
        raise ReleaseError(
            f"VERSION ({file_version}) does not match requested release version ({target_version})."
        )

    metadata = load_version_metadata(metadata_path)
    framework = metadata["framework"]
    meta_version = str(framework.get("version") or "").strip()
    if meta_version != target_version:
        raise ReleaseError(
            f"VERSION.yml framework.version ({meta_version!r}) does not match VERSION ({target_version!r})."
        )

    readme_version = read_readme_version(readme_path.read_text(encoding="utf-8"))
    if readme_version != target_version:
        raise ReleaseError(
            f"README.md current framework version ({readme_version!r}) does not match VERSION ({target_version!r})."
        )

    changelog_text = changelog_path.read_text(encoding="utf-8")
    if find_changelog_section(changelog_text, "Unreleased") is None:
        raise ReleaseError("CHANGELOG.md is missing a '## Unreleased' section.")
    section = find_changelog_section(changelog_text, target_version)
    if section is None:
        raise ReleaseError(f"CHANGELOG.md is missing a section for {target_version}.")
    validate_notes_body(section.body, version=target_version)

    meta_date = framework.get("release_date")
    if meta_date is not None:
        meta_date_str = validate_release_date(str(meta_date).strip())
        if section.date and section.date != meta_date_str:
            raise ReleaseError(
                f"VERSION.yml release_date ({meta_date_str}) does not match "
                f"CHANGELOG.md heading date ({section.date}) for {target_version}."
            )
    else:
        meta_date_str = section.date

    existing_tags = list_release_tags(root, runner)
    release_kind, previous_tag = _check_version_progression(
        version=target_version,
        existing_tags=existing_tags,
        root=root,
        allow_existing_tag=allow_existing_tag,
    )

    if release_kind == "incremental" and not meta_date_str:
        raise ReleaseError(
            f"Incremental release {target_version} requires a release_date in VERSION.yml and CHANGELOG.md."
        )

    target_tag = tag_name(target_version, root)
    existing_tag_commit: str | None = None
    if any(t == target_tag for _, t in existing_tags):
        tag_type = runner(["git", "cat-file", "-t", target_tag], root)
        if tag_type.returncode != 0 or tag_type.stdout.strip() != "tag":
            raise ReleaseError(f"Existing tag {target_tag} is not an annotated Git tag.")
        tag_commit = runner(["git", "rev-parse", f"{target_tag}^{{commit}}"], root)
        head_commit = runner(["git", "rev-parse", "HEAD"], root)
        if tag_commit.returncode != 0 or head_commit.returncode != 0:
            raise ReleaseError(f"Unable to verify existing tag {target_tag} against HEAD.")
        existing_tag_commit = tag_commit.stdout.strip()
        if existing_tag_commit != head_commit.stdout.strip():
            raise ReleaseError(
                f"Existing tag {target_tag} resolves to {existing_tag_commit}, "
                f"not HEAD ({head_commit.stdout.strip()})."
            )

    notes = render_release_notes(
        root=root,
        version=target_version,
        runner=runner,
        changelog_text=changelog_text,
        release_date_override=meta_date_str,
    )
    run_engine_checks(root, runner, skip_checks=skip_checks)

    return {
        "version": target_version,
        "release_date": meta_date_str,
        "release_kind": release_kind,
        "tag": target_tag,
        "previous_tag": previous_tag,
        "existing_tag_commit": existing_tag_commit,
        "notes": notes,
    }


def _restore(backups: dict[pathlib.Path, bytes | None]) -> None:
    for path, content in backups.items():
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(content)


def prepare_release(
    *,
    root: pathlib.Path,
    runner: Runner,
    version: str,
    release_date: str,
    status: str | None = None,
    allow_dirty: bool = False,
    skip_checks: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    parse_semver(version)
    release_date = validate_release_date(release_date)
    ensure_git_repository(root, runner)
    ensure_no_forbidden_engine_dirs(root)
    ensure_clean_tree(root, runner, allow_dirty=allow_dirty or dry_run)

    existing_tags = list_release_tags(root, runner)
    release_kind, previous_tag = _check_version_progression(
        version=version,
        existing_tags=existing_tags,
        root=root,
        allow_existing_tag=False,
    )

    version_path = root / "VERSION"
    metadata_path = root / "VERSION.yml"
    readme_path = root / "README.md"
    changelog_path = root / "CHANGELOG.md"

    current_version = version_path.read_text(encoding="utf-8").strip()
    metadata = load_version_metadata(metadata_path)
    framework = metadata["framework"]
    framework["version"] = version
    framework["release_date"] = release_date
    framework["status"] = status or "released"

    new_version_text = version + "\n"
    new_metadata_text = yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True)
    new_readme_text = update_readme(readme_path.read_text(encoding="utf-8"), version)
    new_changelog_text = promote_changelog(
        changelog_path.read_text(encoding="utf-8"),
        version=version,
        release_date=release_date,
    )
    notes_preview = render_release_notes(
        root=root,
        version=version,
        runner=runner,
        changelog_text=new_changelog_text,
        release_date_override=release_date,
    )

    if not dry_run:
        paths = (version_path, metadata_path, readme_path, changelog_path)
        backups = {path: path.read_bytes() if path.exists() else None for path in paths}
        try:
            version_path.write_text(new_version_text, encoding="utf-8")
            metadata_path.write_text(new_metadata_text, encoding="utf-8")
            readme_path.write_text(new_readme_text, encoding="utf-8")
            changelog_path.write_text(new_changelog_text, encoding="utf-8")
            run_engine_checks(root, runner, skip_checks=skip_checks)
        except Exception:
            _restore(backups)
            raise

    return {
        "dry_run": dry_run,
        "release_kind": release_kind,
        "previous_version": current_version,
        "previous_tag": previous_tag,
        "version": version,
        "release_date": release_date,
        "tag": tag_name(version, root),
        "notes_preview": notes_preview,
    }


def _origin_matches_repo(remote_url: str, repo: str) -> bool:
    cleaned = remote_url.strip().rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    expected_https = f"github.com/{repo}".lower()
    expected_ssh = f"github.com:{repo}".lower()
    lower = cleaned.lower()
    return lower.endswith(expected_https) or lower.endswith(expected_ssh)


def _gh_api_json(root: pathlib.Path, runner: Runner, endpoint: str) -> tuple[int, Any, str]:
    result = runner(["gh", "api", endpoint], root)
    if result.returncode != 0:
        return result.returncode, None, (result.stderr or result.stdout).strip()
    try:
        return 0, json.loads(result.stdout), ""
    except json.JSONDecodeError as exc:
        raise ReleaseError(f"Invalid JSON from gh api {endpoint}: {exc}") from exc


def _check_remote_tag(root: pathlib.Path, runner: Runner, tag: str) -> tuple[bool, str | None]:
    """Return ``(exists, target_commit_sha_or_none)`` from origin without mutating remote."""
    result = runner(["git", "ls-remote", "--tags", "origin", f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"], root)
    if result.returncode != 0:
        raise ReleaseError(
            f"Unable to query origin tags for {tag}: {(result.stderr or result.stdout).strip()}"
        )
    direct: str | None = None
    peeled: str | None = None
    for line in result.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) != 2:
            continue
        sha, ref = parts
        if ref == f"refs/tags/{tag}^{{}}":
            peeled = sha
        elif ref == f"refs/tags/{tag}":
            direct = sha
    if peeled:
        return True, peeled
    if direct:
        return True, direct
    return False, None


def _check_local_tag(root: pathlib.Path, runner: Runner, tag: str) -> tuple[bool, str | None, bool]:
    """Return ``(exists, target_commit_sha, is_annotated)``."""
    exists = runner(["git", "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}"], root)
    if exists.returncode != 0:
        return False, None, False
    obj_type = runner(["git", "cat-file", "-t", f"refs/tags/{tag}"], root)
    is_annotated = obj_type.returncode == 0 and obj_type.stdout.strip() == "tag"
    commit = runner(["git", "rev-parse", f"{tag}^{{commit}}"], root)
    commit_sha = commit.stdout.strip() if commit.returncode == 0 else None
    return True, commit_sha, is_annotated


def publish_release(
    *,
    root: pathlib.Path,
    runner: Runner,
    version: str,
    publish: bool = False,
    expected_sha: str | None = None,
    repo: str = DEFAULT_PUBLIC_REPO,
    branch: str = "main",
    ci_workflow: str = DEFAULT_CI_WORKFLOW,
    skip_checks: bool = False,
    check_remote_in_dry_run: bool = False,
) -> dict[str, Any]:
    """Plan (default dry-run) or execute guarded tag and GitHub release publication."""
    parse_semver(version)
    if not standalone_engine(root):
        raise ReleaseError("Guarded GitHub release publication is only for the standalone engine repository.")

    ensure_git_repository(root, runner)
    ensure_no_forbidden_engine_dirs(root)

    if expected_sha is not None and not SHA40_RE.fullmatch(expected_sha):
        raise ReleaseError(f"EXPECTED_SHA must be a 40-character lowercase hex SHA; got {expected_sha!r}")

    # Validate local release metadata & notes first (metadata/notes only unless explicitly checking).
    status = runner(["git", "status", "--porcelain"], root)
    is_clean = status.returncode == 0 and not status.stdout.strip()
    head_res = runner(["git", "rev-parse", "HEAD"], root)
    if head_res.returncode != 0:
        raise ReleaseError("Unable to determine HEAD commit.")
    head_sha = head_res.stdout.strip()

    remote_res = runner(["git", "remote", "get-url", "origin"], root)
    origin_url = remote_res.stdout.strip() if remote_res.returncode == 0 else ""
    origin_ok = bool(origin_url) and _origin_matches_repo(origin_url, repo)

    local_tag = tag_name(version, root)
    local_tag_exists, local_tag_commit, local_tag_annotated = _check_local_tag(root, runner, local_tag)

    # Try metadata & notes validation; in dry-run, still check metadata/notes strictly
    # unless the release metadata has not yet been prepared (then report cleanly).
    metadata_errors: list[str] = []
    notes_text: str | None = None
    release_kind = "incremental"
    previous_tag: str | None = None
    try:
        validated = validate_release_state(
            root=root,
            runner=runner,
            version=version,
            skip_checks=True,
            allow_existing_tag=True,
        )
        notes_text = validated["notes"]
        release_kind = validated["release_kind"]
        previous_tag = validated["previous_tag"]
    except ReleaseError as exc:
        if publish:
            raise
        metadata_errors.append(str(exc))
        # In dry-run, if Unreleased has content, preview what notes would look like once prepared.
        changelog_path = root / "CHANGELOG.md"
        if changelog_path.is_file():
            changelog_text = changelog_path.read_text(encoding="utf-8")
            unreleased = find_changelog_section(changelog_text, "Unreleased")
            if unreleased and unreleased.body.strip():
                try:
                    promoted = promote_changelog(
                        changelog_text,
                        version=version,
                        release_date=dt.date.today().isoformat(),
                    )
                    notes_text = render_release_notes(
                        root=root,
                        version=version,
                        runner=runner,
                        changelog_text=promoted,
                        release_date_override=dt.date.today().isoformat(),
                    )
                except ReleaseError:
                    notes_text = None

    if not publish:
        remote_summary: dict[str, Any] = {"checked": False}
        if check_remote_in_dry_run:
            code, repo_data, err = _gh_api_json(root, runner, f"repos/{repo}")
            remote_summary["checked"] = True
            if code == 0 and isinstance(repo_data, dict):
                remote_summary["repo_full_name"] = repo_data.get("full_name")
                remote_summary["repo_private"] = repo_data.get("private")
            else:
                remote_summary["repo_error"] = err
        return {
            "mode": "dry_run",
            "repo": repo,
            "branch": branch,
            "version": version,
            "tag": local_tag,
            "release_kind": release_kind,
            "previous_tag": previous_tag,
            "head_sha": head_sha,
            "expected_sha": expected_sha,
            "clean_tree": is_clean,
            "origin_ok": origin_ok,
            "origin_url": origin_url,
            "local_tag_exists": local_tag_exists,
            "local_tag_commit": local_tag_commit,
            "local_tag_annotated": local_tag_annotated,
            "metadata_errors": metadata_errors,
            "notes_preview": notes_text,
            "remote_summary": remote_summary,
        }

    # --- LIVE PUBLISH GUARDS (all fail-closed before any mutation) ---
    if not expected_sha:
        raise ReleaseError(
            "PUBLISH=1 requires EXPECTED_SHA=<40-char main commit SHA>. "
            "Run dry-run first and pass the exact reviewed main commit."
        )
    if not is_clean:
        raise ReleaseError("Working tree must be clean before publishing a release.")
    if not origin_ok:
        raise ReleaseError(
            f"origin remote ({origin_url!r}) does not match expected public repository {repo!r}."
        )
    if head_sha != expected_sha:
        raise ReleaseError(
            f"Local HEAD ({head_sha}) does not match EXPECTED_SHA ({expected_sha}). "
            f"Check out the approved {branch} revision before publishing."
        )

    # 1. Verify GitHub repository identity and public visibility.
    code, repo_data, err = _gh_api_json(root, runner, f"repos/{repo}")
    if code != 0 or not isinstance(repo_data, dict):
        raise ReleaseError(f"Unable to verify target GitHub repository {repo}: {err}")
    if str(repo_data.get("full_name") or "").lower() != repo.lower():
        raise ReleaseError(f"Repository mismatch: expected {repo}, got {repo_data.get('full_name')!r}")
    if repo_data.get("private") is not False:
        raise ReleaseError(f"Refusing to publish public engine release to non-public repository {repo}.")

    # 2. Verify main branch HEAD on GitHub matches EXPECTED_SHA.
    code, branch_data, err = _gh_api_json(root, runner, f"repos/{repo}/branches/{branch}")
    if code != 0 or not isinstance(branch_data, dict):
        raise ReleaseError(f"Unable to verify {repo} branch {branch}: {err}")
    main_sha = str(((branch_data.get("commit") or {}).get("sha")) or "")
    if main_sha != expected_sha:
        raise ReleaseError(
            f"Remote {branch} ({main_sha}) does not match EXPECTED_SHA ({expected_sha}). "
            "Merge the reviewed release preparation PR into main first; never push main directly."
        )

    # 3. Verify successful push CI workflow run on main for EXPECTED_SHA.
    code, runs_data, err = _gh_api_json(
        root,
        runner,
        f"repos/{repo}/actions/runs?head_sha={expected_sha}&event=push&branch={branch}",
    )
    if code != 0 or not isinstance(runs_data, dict):
        raise ReleaseError(f"Unable to verify push CI runs for {expected_sha}: {err}")
    runs = runs_data.get("workflow_runs") or []
    matching_green = [
        run
        for run in runs
        if isinstance(run, dict)
        and run.get("head_sha") == expected_sha
        and run.get("event") == "push"
        and run.get("head_branch") == branch
        and run.get("status") == "completed"
        and run.get("conclusion") == "success"
        and (not ci_workflow or str(run.get("name") or "") == ci_workflow)
    ]
    if not matching_green:
        raise ReleaseError(
            f"No successful completed push CI run ({ci_workflow}) found on {branch} for {expected_sha}. "
            "Wait for main-branch CI to pass before tagging or releasing."
        )

    # 4. Run full local checks unless explicitly skipped.
    run_engine_checks(root, runner, skip_checks=skip_checks)

    # 5. Inspect local and remote tags cleanly (immutable; support partial-completion retry).
    if local_tag_exists:
        if not local_tag_annotated:
            raise ReleaseError(
                f"Existing local tag {local_tag} is lightweight, not annotated. Refusing to replace it."
            )
        if local_tag_commit != expected_sha:
            raise ReleaseError(
                f"Existing local tag {local_tag} points to {local_tag_commit}, not {expected_sha}. "
                "Refusing to replace an immutable tag."
            )

    remote_tag_exists, remote_tag_commit = _check_remote_tag(root, runner, local_tag)
    if remote_tag_exists and remote_tag_commit != expected_sha:
        raise ReleaseError(
            f"Existing remote tag {local_tag} points to {remote_tag_commit}, not {expected_sha}. "
            "Refusing to overwrite an immutable remote tag."
        )

    tag_action = "verified_existing"
    if not local_tag_exists:
        create_tag = runner(
            ["git", "tag", "-a", local_tag, "-m", f"BookWorks {local_tag}", expected_sha],
            root,
        )
        if create_tag.returncode != 0:
            raise ReleaseError(
                f"Failed to create annotated tag {local_tag}: {(create_tag.stderr or create_tag.stdout).strip()}"
            )
        tag_action = "created_and_pushed" if not remote_tag_exists else "created_local_matching_remote"

    if not remote_tag_exists:
        push_tag = runner(["git", "push", "origin", f"refs/tags/{local_tag}"], root)
        if push_tag.returncode != 0:
            raise ReleaseError(
                f"Failed to push tag {local_tag}: {(push_tag.stderr or push_tag.stdout).strip()}"
            )
        if tag_action == "verified_existing":
            tag_action = "pushed_existing_local"

    # 6. Check existing GitHub release (safe partial-completion recovery).
    code, existing_release, _err = _gh_api_json(root, runner, f"repos/{repo}/releases/tags/{local_tag}")
    if code == 0 and isinstance(existing_release, dict):
        return {
            "mode": "published",
            "repo": repo,
            "version": version,
            "tag": local_tag,
            "commit_sha": expected_sha,
            "ci_run_id": matching_green[0].get("id"),
            "tag_action": tag_action,
            "release_action": "already_exists",
            "release_url": existing_release.get("html_url"),
        }

    assert notes_text is not None
    with tempfile.TemporaryDirectory() as tmpdir:
        notes_file = pathlib.Path(tmpdir) / f"bookworks-{local_tag}-notes.md"
        notes_file.write_text(notes_text, encoding="utf-8")
        create_rel = runner(
            [
                "gh",
                "release",
                "create",
                local_tag,
                "--repo",
                repo,
                "--verify-tag",
                "--title",
                f"BookWorks {local_tag}",
                "--notes-file",
                str(notes_file),
            ],
            root,
        )
    if create_rel.returncode != 0:
        raise ReleaseError(
            f"Failed to create GitHub release {local_tag}: {(create_rel.stderr or create_rel.stdout).strip()}"
        )

    return {
        "mode": "published",
        "repo": repo,
        "version": version,
        "tag": local_tag,
        "commit_sha": expected_sha,
        "ci_run_id": matching_green[0].get("id"),
        "tag_action": tag_action,
        "release_action": "created",
        "release_url": create_rel.stdout.strip() or f"https://github.com/{repo}/releases/tag/{local_tag}",
    }


def _print_prepare_summary(result: dict[str, Any], root: pathlib.Path) -> None:
    version = result["version"]
    tag = result["tag"]
    kind = result["release_kind"]
    header = (
        "BookWorks release preparation DRY RUN (no files modified)."
        if result["dry_run"]
        else "BookWorks release preparation complete (no commit, push, tag, or publish performed)."
    )
    print(f"\n{header}")
    print(f"  Release kind:     {kind}")
    print(f"  Previous version: {result['previous_version']}")
    if result["previous_tag"]:
        print(f"  Previous tag:     {result['previous_tag']}")
    print(f"  Prepared version: {version}")
    print(f"  Release date:     {result['release_date']}")
    print(f"  Target tag:       {tag}")

    if standalone_engine(root):
        print("\nNext steps (reviewed pull-request workflow):")
        print(f"  1. Review diffs:       git diff -- VERSION VERSION.yml README.md CHANGELOG.md")
        print(f"  2. Preview notes:      make release-notes VERSION={version}")
        print(f"  3. Validate release:   make release-check VERSION={version}")
        print(f"  4. Commit on a branch: git switch -c release/{tag}")
        print("                         git add VERSION VERSION.yml README.md CHANGELOG.md")
        print(f'                         git commit -m "chore: prepare {tag} release"')
        print(f"                         git push -u origin release/{tag}")
        print("  5. Open a pull request, pass CI, and merge into main via normal review.")
        print("     Do not push directly to main, force-push, or create a top-level releases/ directory.")
        print("  6. After main CI succeeds for the merged commit, inspect the release plan:")
        print("                         git switch main && git pull --ff-only origin main")
        print(f"                         make release VERSION={version}")
        print("  7. Publish the annotated tag and GitHub release only with explicit operator opt-in:")
        print(f"                         make release VERSION={version} PUBLISH=1 EXPECTED_SHA=$(git rev-parse HEAD)")
    else:
        print("\nNext steps (collection compatibility mode):")
        print("  git diff -- VERSION VERSION.yml README.md CHANGELOG.md")
        print("  Commit on a reviewed branch and follow the collection's release procedure.")


def _print_publish_dry_run(result: dict[str, Any]) -> None:
    version = result["version"]
    tag = result["tag"]
    print(f"\nBookWorks release DRY RUN for {tag} (no tag created, nothing pushed or published).")
    print(f"  Target repo:      {result['repo']} (branch: {result['branch']})")
    print(f"  Release kind:     {result['release_kind']}")
    if result["previous_tag"]:
        print(f"  Previous tag:     {result['previous_tag']}")
    print(f"  Local HEAD:       {result['head_sha']}")
    if result["expected_sha"]:
        match = "MATCH" if result["head_sha"] == result["expected_sha"] else "MISMATCH"
        print(f"  EXPECTED_SHA:     {result['expected_sha']} ({match})")
    print(f"  Clean checkout:   {'yes' if result['clean_tree'] else 'NO'}")
    print(f"  Origin matches:   {'yes' if result['origin_ok'] else 'NO'} ({result['origin_url'] or 'unset'})")
    if result["local_tag_exists"]:
        print(
            f"  Local tag {tag}:  exists -> {result['local_tag_commit']} "
            f"({'annotated' if result['local_tag_annotated'] else 'LIGHTWEIGHT - invalid'})"
        )
    else:
        print(f"  Local tag {tag}:  not created yet")

    if result["metadata_errors"]:
        print("\nRelease metadata / changelog checks not yet satisfied:")
        for err in result["metadata_errors"]:
            print(f"  - {err}")
    else:
        print("\nRelease metadata and changelog checks: PASS")

    if result["notes_preview"]:
        print("\n--- Deterministic Markdown release notes preview ---")
        print(result["notes_preview"], end="")
        print("--- End release notes preview ---")

    print("\nGuarded operator publication command (run only after main merge + green push CI):")
    sha_hint = result["expected_sha"] or result["head_sha"]
    print(f"  make release VERSION={version} PUBLISH=1 EXPECTED_SHA={sha_hint}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")

    p_prep = sub.add_parser("prepare", help="Prepare release metadata and changelog without committing or tagging.")
    p_prep.add_argument("--version", required=True, help="Semantic version, e.g. 1.0.1")
    p_prep.add_argument("--release-date", default=dt.date.today().isoformat(), help="ISO date YYYY-MM-DD")
    p_prep.add_argument("--status", help="Optional framework status written to VERSION.yml")
    p_prep.add_argument("--allow-dirty", action="store_true")
    p_prep.add_argument("--skip-checks", action="store_true")
    p_prep.add_argument("--dry-run", action="store_true", help="Validate and preview without writing files.")
    p_prep.add_argument("--root", type=pathlib.Path, default=ROOT)

    p_notes = sub.add_parser("notes", help="Render deterministic Markdown release notes from CHANGELOG.md.")
    p_notes.add_argument("--version", help="Semantic version (defaults to VERSION file)")
    p_notes.add_argument("--output", type=pathlib.Path, help="Optional output file path (outside releases/)")
    p_notes.add_argument("--root", type=pathlib.Path, default=ROOT)

    p_check = sub.add_parser("check", help="Validate release metadata, changelog, notes, tags, and checks.")
    p_check.add_argument("--version", help="Semantic version (defaults to VERSION file)")
    p_check.add_argument("--skip-checks", action="store_true", help="Skip make test/examples during check")
    p_check.add_argument("--root", type=pathlib.Path, default=ROOT)

    p_pub = sub.add_parser("publish", help="Dry-run plan (default) or guarded tag and GitHub release publication.")
    p_pub.add_argument("--version", required=True, help="Semantic version, e.g. 1.0.1")
    p_pub.add_argument("--publish", action="store_true", help="Actually create tag and publish GitHub release.")
    p_pub.add_argument("--expected-sha", help="Exact 40-char approved main commit SHA (required with --publish).")
    p_pub.add_argument("--repo", default=DEFAULT_PUBLIC_REPO, help="Expected GitHub owner/name.")
    p_pub.add_argument("--branch", default="main", help="Approved release branch (default: main).")
    p_pub.add_argument("--ci-workflow", default=DEFAULT_CI_WORKFLOW, help="Required GitHub Actions workflow name.")
    p_pub.add_argument("--skip-checks", action="store_true", help="Skip redundant local make test/examples.")
    p_pub.add_argument("--check-remote", action="store_true", help="Also query GitHub repo metadata in dry-run.")
    p_pub.add_argument("--root", type=pathlib.Path, default=ROOT)

    return parser


def main(argv: list[str] | None = None, *, runner: Runner = default_runner) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # Backward compatibility: `release_bookworks.py --version X.Y.Z ...` maps to `prepare`.
    if raw_argv and raw_argv[0].startswith("-") and raw_argv[0] not in {"-h", "--help"}:
        raw_argv = ["prepare", *raw_argv]

    parser = build_parser()
    args = parser.parse_args(raw_argv)
    if not args.command:
        parser.print_help()
        return 2

    root = args.root.expanduser().resolve()
    try:
        if args.command == "prepare":
            result = prepare_release(
                root=root,
                runner=runner,
                version=args.version,
                release_date=args.release_date,
                status=args.status,
                allow_dirty=args.allow_dirty,
                skip_checks=args.skip_checks,
                dry_run=args.dry_run,
            )
            _print_prepare_summary(result, root)
            if args.dry_run:
                print("\n--- Deterministic Markdown release notes preview ---")
                print(result["notes_preview"], end="")
                print("--- End release notes preview ---")
            return 0

        if args.command == "notes":
            version = args.version or (root / "VERSION").read_text(encoding="utf-8").strip()
            notes = render_release_notes(root=root, version=version, runner=runner)
            if args.output:
                ensure_output_not_in_releases(args.output, root)
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(notes, encoding="utf-8")
                print(f"Wrote release notes for v{version} to {args.output}")
            else:
                print(notes, end="")
            return 0

        if args.command == "check":
            validated = validate_release_state(
                root=root,
                runner=runner,
                version=args.version,
                skip_checks=args.skip_checks,
            )
            print(
                f"Release check passed for BookWorks v{validated['version']} "
                f"({validated['release_kind']}, tag {validated['tag']})."
            )
            return 0

        if args.command == "publish":
            result = publish_release(
                root=root,
                runner=runner,
                version=args.version,
                publish=args.publish,
                expected_sha=args.expected_sha,
                repo=args.repo,
                branch=args.branch,
                ci_workflow=args.ci_workflow,
                skip_checks=args.skip_checks,
                check_remote_in_dry_run=args.check_remote,
            )
            if result["mode"] == "dry_run":
                _print_publish_dry_run(result)
                return 0
            print(
                f"Published BookWorks {result['tag']} at {result['commit_sha']} "
                f"(tag: {result['tag_action']}, release: {result['release_action']})."
            )
            if result.get("release_url"):
                print(f"  Release URL: {result['release_url']}")
            return 0
    except ReleaseError as exc:
        print(f"Release error: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
