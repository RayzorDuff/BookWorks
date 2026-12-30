#!/usr/bin/env python3
"""Standalone BookWorks release preparation, notes rendering, validation, and guarded publication.

Subcommands:
  prepare   Update VERSION, VERSION.yml, README.md, and CHANGELOG.md for a release PR
            (never commits, pushes, tags, or publishes; supports --dry-run).
  notes     Render deterministic Markdown release notes from the reviewed CHANGELOG.md
            section (stdout or explicit local file; refuses top-level releases/).
  check     Validate consistent release metadata, changelog, notes, tag history/ancestry,
            and engine test/example checks.
  publish   Dry-run readiness plan by default; with --publish --expected-sha <sha>,
            verifies the exact public repository (including stable repository ID),
            effective tag push destination (rejecting unexpected hosts/rewrites/multi-push),
            clean checkout, approved main commit, green push CI workflow+job, and immutable
            annotated tags before creating an annotated vX.Y.Z tag and GitHub release.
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
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_PUBLIC_REPO = "RayzorDuff/BookWorks"
DEFAULT_PUBLIC_REPO_ID = 1516039577
DEFAULT_CI_WORKFLOW = "CI"
DEFAULT_CI_JOB = "engine"
FORBIDDEN_ENGINE_DIRS = (
    "publications",
    "catalogs",
    "research",
    "archive",
    "migration",
    "releases",
    "composites",
)
DISABLED_PUSH_SENTINELS = {"no_push", "disabled", "false", "none", "/dev/null"}

SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$"
)
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SCP_SSH_RE = re.compile(r"^(?:(?P<user>[^@/\s]+)@)?(?P<host>[A-Za-z0-9.-]+):(?P<path>[^\s?#]+)$")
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


@dataclass(frozen=True)
class RemoteTagState:
    exists: bool
    tag_object_sha: str | None
    commit_sha: str | None
    is_annotated: bool


@dataclass(frozen=True)
class LocalTagState:
    exists: bool
    tag_object_sha: str | None
    commit_sha: str | None
    is_annotated: bool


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


def sanitize_url(url: str) -> str:
    """Remove any embedded credentials/userinfo before displaying a Git URL."""
    raw = url.strip()
    if not raw:
        return ""
    if "://" in raw:
        parts = urlsplit(raw)
        host = parts.hostname or ""
        netloc = f"{host}:{parts.port}" if parts.port else host
        return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    scp = SCP_SSH_RE.fullmatch(raw)
    if scp:
        return f"{scp.group('host')}:{scp.group('path')}"
    return raw


def parse_github_repo_url(url: str) -> tuple[str, str]:
    """Strictly parse a GitHub repository URL into ``(host, 'owner/repo')``.

    Rejects non-GitHub hosts, unencrypted HTTP, query strings, fragments,
    traversal segments, and extra path components.
    """
    raw = url.strip()
    if not raw:
        raise ReleaseError("Empty Git remote URL.")
    if raw.lower() in DISABLED_PUSH_SENTINELS:
        raise ReleaseError(f"Git push URL is intentionally disabled ({raw!r}).")

    if "://" in raw:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        if scheme not in {"https", "ssh"}:
            raise ReleaseError(f"Unsupported Git remote scheme {scheme!r} in {sanitize_url(raw)!r}")
        if parts.query or parts.fragment:
            raise ReleaseError(f"Git remote URL must not contain query or fragment: {sanitize_url(raw)!r}")
        host = (parts.hostname or "").lower()
        if host != "github.com":
            raise ReleaseError(f"Unexpected Git host {host!r}; expected 'github.com'")
        if parts.port is not None and not ((scheme == "https" and parts.port == 443) or (scheme == "ssh" and parts.port == 22)):
            raise ReleaseError(f"Unexpected port {parts.port} in Git remote URL")
        raw_path = parts.path
    else:
        scp = SCP_SSH_RE.fullmatch(raw)
        if not scp:
            raise ReleaseError(f"Unsupported Git remote URL format: {sanitize_url(raw)!r}")
        host = scp.group("host").lower()
        if host != "github.com":
            raise ReleaseError(f"Unexpected Git host {host!r}; expected 'github.com'")
        raw_path = "/" + scp.group("path")

    if "\\" in raw_path:
        raise ReleaseError(f"Invalid backslash in Git remote URL: {sanitize_url(raw)!r}")
    normalized = raw_path.strip("/")
    if normalized.endswith(".git"):
        normalized = normalized[:-4]
    segments = [seg for seg in normalized.split("/") if seg]
    if len(segments) != 2 or any(seg in {".", ".."} for seg in segments):
        raise ReleaseError(
            f"Git remote URL must reference an exact 'owner/repo' path on github.com: {sanitize_url(raw)!r}"
        )
    return host, f"{segments[0]}/{segments[1]}"


def _verify_url_and_rewrites(
    root: pathlib.Path,
    runner: Runner,
    url: str,
    *,
    expected_repo: str,
    for_push: bool,
) -> str:
    """Verify ``url`` and any configured Git ``insteadOf``/``pushInsteadOf`` rewrites target ``expected_repo``."""
    _host, parsed_repo = parse_github_repo_url(url)
    if parsed_repo.lower() != expected_repo.lower():
        raise ReleaseError(
            f"Git remote URL {sanitize_url(url)!r} targets {parsed_repo!r}, "
            f"not expected repository {expected_repo!r}."
        )

    cfg = runner(["git", "config", "--get-regexp", r"^url\..*\.(insteadOf|pushInsteadOf)$"], root)
    if cfg.returncode not in (0, 1):
        raise ReleaseError("Unable to inspect Git URL rewrite configuration.")
    if cfg.returncode == 0 and cfg.stdout.strip():
        allowed_keys = {"insteadof", "pushinsteadof"} if for_push else {"insteadof"}
        for line in cfg.stdout.splitlines():
            line = line.strip()
            if not line or " " not in line:
                continue
            key, prefix = line.split(" ", 1)
            key_lower = key.lower()
            if not key_lower.startswith("url."):
                continue
            kind = key_lower.rsplit(".", 1)[-1]
            if kind not in allowed_keys:
                continue
            replacement_base = key[4 : -(len(kind) + 1)]
            if prefix and url.startswith(prefix):
                rewritten = replacement_base + url[len(prefix) :]
                try:
                    _rw_host, rw_repo = parse_github_repo_url(rewritten)
                except ReleaseError as exc:
                    raise ReleaseError(
                        f"Git URL rewrite ({kind}) redirects {sanitize_url(url)!r} to unsafe target "
                        f"{sanitize_url(rewritten)!r}: {exc}"
                    ) from exc
                if rw_repo.lower() != expected_repo.lower():
                    raise ReleaseError(
                        f"Git URL rewrite ({kind}) redirects {sanitize_url(url)!r} to {rw_repo!r}, "
                        f"not {expected_repo!r}."
                    )
    return sanitize_url(url)


def resolve_tag_push_destination(
    root: pathlib.Path,
    runner: Runner,
    *,
    expected_repo: str,
    push_url: str | None = None,
    canonical_tag_push: bool = False,
) -> tuple[str, str, str]:
    """Validate fetch origin and effective tag push destination without changing git config.

    Returns ``(push_target_arg, sanitized_push_display, sanitized_fetch_display)``.
    """
    fetch_res = runner(["git", "remote", "get-url", "--all", "origin"], root)
    if fetch_res.returncode != 0:
        raise ReleaseError("Unable to inspect origin fetch URL.")
    fetch_urls = [line.strip() for line in fetch_res.stdout.splitlines() if line.strip()]
    if len(fetch_urls) != 1:
        raise ReleaseError(
            f"Expected exactly 1 origin fetch URL, found {len(fetch_urls)}."
        )
    sanitized_fetch = _verify_url_and_rewrites(
        root, runner, fetch_urls[0], expected_repo=expected_repo, for_push=False
    )

    if push_url and canonical_tag_push:
        raise ReleaseError("Specify at most one of --push-url or --canonical-tag-push.")

    if push_url or canonical_tag_push:
        explicit = push_url.strip() if push_url else f"https://github.com/{expected_repo}.git"
        sanitized_push = _verify_url_and_rewrites(
            root, runner, explicit, expected_repo=expected_repo, for_push=True
        )
        return explicit, sanitized_push, sanitized_fetch

    push_res = runner(["git", "remote", "get-url", "--push", "--all", "origin"], root)
    if push_res.returncode != 0:
        raise ReleaseError("Unable to inspect origin push URL.")
    push_urls = [line.strip() for line in push_res.stdout.splitlines() if line.strip()]
    if len(push_urls) != 1:
        raise ReleaseError(
            f"Refusing to publish: origin has {len(push_urls)} push destinations (expected exactly 1)."
        )
    raw_push = push_urls[0]
    if raw_push.lower() in DISABLED_PUSH_SENTINELS:
        raise ReleaseError(
            f"origin pushurl is intentionally disabled ({raw_push!r}). "
            f"Pass --canonical-tag-push / CANONICAL_TAG_PUSH=1 (or --push-url https://github.com/{expected_repo}.git) "
            "to use an explicit canonical tag-only push route without modifying .git/config."
        )
    sanitized_push = _verify_url_and_rewrites(
        root, runner, raw_push, expected_repo=expected_repo, for_push=True
    )
    return "origin", sanitized_push, sanitized_fetch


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

    body_lines = section.body.splitlines()
    has_subheadings = any(line.startswith("### ") for line in body_lines)
    if has_subheadings:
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


def _check_local_tag(root: pathlib.Path, runner: Runner, tag: str) -> LocalTagState:
    exists = runner(["git", "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}"], root)
    if exists.returncode != 0:
        return LocalTagState(exists=False, tag_object_sha=None, commit_sha=None, is_annotated=False)
    obj_sha_res = runner(["git", "rev-parse", f"refs/tags/{tag}"], root)
    obj_type = runner(["git", "cat-file", "-t", f"refs/tags/{tag}"], root)
    is_annotated = obj_type.returncode == 0 and obj_type.stdout.strip() == "tag"
    commit = runner(["git", "rev-parse", f"{tag}^{{commit}}"], root)
    commit_sha = commit.stdout.strip() if commit.returncode == 0 else None
    tag_obj_sha = obj_sha_res.stdout.strip() if (is_annotated and obj_sha_res.returncode == 0) else None
    return LocalTagState(
        exists=True,
        tag_object_sha=tag_obj_sha,
        commit_sha=commit_sha,
        is_annotated=is_annotated,
    )


def _check_remote_tag(root: pathlib.Path, runner: Runner, remote_target: str, tag: str) -> RemoteTagState:
    """Query remote tag state; distinguishes annotated peeled tags from lightweight tags."""
    result = runner(
        ["git", "ls-remote", "--tags", remote_target, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],
        root,
    )
    if result.returncode != 0:
        raise ReleaseError(
            f"Unable to query remote tags for {tag}: {(result.stderr or result.stdout).strip()}"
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
        return RemoteTagState(exists=True, tag_object_sha=direct, commit_sha=peeled, is_annotated=True)
    if direct:
        # No peeled ^{} ref means the remote tag is lightweight, not annotated.
        return RemoteTagState(exists=True, tag_object_sha=None, commit_sha=direct, is_annotated=False)
    return RemoteTagState(exists=False, tag_object_sha=None, commit_sha=None, is_annotated=False)


def _check_version_progression(
    *,
    version: str,
    existing_tags: list[tuple[str, str]],
    root: pathlib.Path,
    runner: Runner,
    allow_existing_tag: bool = False,
) -> tuple[str, str | None]:
    """Return ``(release_kind, previous_tag)`` and validate prior tag annotation and ancestry."""
    target_key = parse_semver(version)
    target_tag = tag_name(version, root)
    if not existing_tags:
        return "initial", None

    # Verify all existing release tags are annotated (reject stale lightweight release tags).
    for _, existing_name in existing_tags:
        state = _check_local_tag(root, runner, existing_name)
        if not state.is_annotated:
            raise ReleaseError(
                f"Existing release tag {existing_name} is lightweight, not annotated; "
                "cannot validate release history."
            )

    tag_map = {v: t for v, t in existing_tags}
    if version in tag_map:
        if allow_existing_tag:
            earlier = [t for v, t in existing_tags if parse_semver(v) < target_key]
            prev = earlier[-1] if earlier else None
            if prev:
                anc = runner(["git", "merge-base", "--is-ancestor", f"{prev}^{{commit}}", "HEAD"], root)
                if anc.returncode != 0:
                    raise ReleaseError(
                        f"Previous release tag {prev} is not an ancestor of HEAD."
                    )
            return ("initial" if not earlier else "incremental"), prev
        raise ReleaseError(
            f"Tag {target_tag} already exists. Published release tags are immutable and must never be rewritten."
        )

    highest_version, highest_tag = existing_tags[-1]
    if target_key <= parse_semver(highest_version):
        raise ReleaseError(
            f"Target version {version} must be greater than the latest published tag {highest_tag}."
        )
    anc = runner(["git", "merge-base", "--is-ancestor", f"{highest_tag}^{{commit}}", "HEAD"], root)
    if anc.returncode != 0:
        raise ReleaseError(
            f"Previous published tag {highest_tag} is not an ancestor of HEAD; "
            "reconcile main history before preparing or validating a new release."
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
    """Validate release metadata, status, dates, changelog, notes, tag ancestry, and checks."""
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
    meta_status = str(framework.get("status") or "").strip()
    if meta_status != "released":
        raise ReleaseError(
            f"VERSION.yml framework.status must be 'released', got {meta_status!r}."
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

    existing_tags = list_release_tags(root, runner)
    release_kind, previous_tag = _check_version_progression(
        version=target_version,
        existing_tags=existing_tags,
        root=root,
        runner=runner,
        allow_existing_tag=allow_existing_tag,
    )

    raw_meta_date = framework.get("release_date")
    meta_date_str = validate_release_date(str(raw_meta_date).strip()) if raw_meta_date is not None else None
    changelog_date_str = validate_release_date(section.date) if section.date else None

    if release_kind == "incremental":
        if not meta_date_str:
            raise ReleaseError(
                f"Incremental release {target_version} requires framework.release_date in VERSION.yml."
            )
        if not changelog_date_str:
            raise ReleaseError(
                f"Incremental release {target_version} requires a dated heading '## {target_version} - YYYY-MM-DD' in CHANGELOG.md."
            )
        if meta_date_str != changelog_date_str:
            raise ReleaseError(
                f"VERSION.yml release_date ({meta_date_str}) does not match "
                f"CHANGELOG.md heading date ({changelog_date_str}) for {target_version}."
            )
    elif meta_date_str and changelog_date_str and meta_date_str != changelog_date_str:
        raise ReleaseError(
            f"VERSION.yml release_date ({meta_date_str}) does not match "
            f"CHANGELOG.md heading date ({changelog_date_str}) for {target_version}."
        )

    effective_date = meta_date_str or changelog_date_str
    target_tag = tag_name(target_version, root)
    existing_tag_commit: str | None = None
    if any(t == target_tag for _, t in existing_tags):
        local_state = _check_local_tag(root, runner, target_tag)
        if not local_state.is_annotated:
            raise ReleaseError(f"Existing tag {target_tag} is not an annotated Git tag.")
        head_commit = runner(["git", "rev-parse", "HEAD"], root)
        if head_commit.returncode != 0 or not local_state.commit_sha:
            raise ReleaseError(f"Unable to verify existing tag {target_tag} against HEAD.")
        existing_tag_commit = local_state.commit_sha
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
        release_date_override=effective_date,
    )
    run_engine_checks(root, runner, skip_checks=skip_checks)

    return {
        "version": target_version,
        "release_date": effective_date,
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
        runner=runner,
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


def _gh_api_json(root: pathlib.Path, runner: Runner, endpoint: str) -> tuple[int, Any, str, bool]:
    """Return ``(returncode, parsed_json_or_none, error_text, is_not_found)``."""
    result = runner(["gh", "api", endpoint], root)
    if result.returncode != 0:
        err = (result.stderr or result.stdout).strip()
        is_not_found = bool(re.search(r"\b404\b|not found", err, re.IGNORECASE))
        return result.returncode, None, err, is_not_found
    try:
        return 0, json.loads(result.stdout), "", False
    except json.JSONDecodeError as exc:
        raise ReleaseError(f"Invalid JSON from gh api {endpoint}: {exc}") from exc


def _verify_remote_main_sha(root: pathlib.Path, runner: Runner, repo: str, branch: str, expected_sha: str) -> None:
    code, branch_data, err, _ = _gh_api_json(root, runner, f"repos/{repo}/branches/{branch}")
    if code != 0 or not isinstance(branch_data, dict):
        raise ReleaseError(f"Unable to verify {repo} branch {branch}: {err}")
    main_sha = str(((branch_data.get("commit") or {}).get("sha")) or "")
    if main_sha != expected_sha:
        raise ReleaseError(
            f"Remote {branch} ({main_sha}) does not match EXPECTED_SHA ({expected_sha}). "
            "Merge the reviewed release preparation PR into main first; never push main directly."
        )


def _verify_required_ci(
    root: pathlib.Path,
    runner: Runner,
    *,
    repo: str,
    branch: str,
    expected_sha: str,
    ci_workflow: str,
    ci_job: str,
) -> dict[str, Any]:
    code, runs_data, err, _ = _gh_api_json(
        root,
        runner,
        f"repos/{repo}/actions/runs?head_sha={expected_sha}&event=push&branch={branch}",
    )
    if code != 0 or not isinstance(runs_data, dict):
        raise ReleaseError(f"Unable to verify push CI runs for {expected_sha}: {err}")
    runs = runs_data.get("workflow_runs") or []
    candidate_runs = [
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
    if not candidate_runs:
        raise ReleaseError(
            f"No successful completed push CI run ({ci_workflow}) found on {branch} for {expected_sha}. "
            "Wait for main-branch CI to pass before tagging or releasing."
        )

    for run in candidate_runs:
        run_id = run.get("id")
        if run_id is None:
            continue
        j_code, jobs_data, j_err, _ = _gh_api_json(root, runner, f"repos/{repo}/actions/runs/{run_id}/jobs")
        if j_code != 0 or not isinstance(jobs_data, dict):
            raise ReleaseError(f"Unable to verify CI jobs for run {run_id}: {j_err}")
        jobs = jobs_data.get("jobs") or []
        matching_jobs = [
            job
            for job in jobs
            if isinstance(job, dict)
            and str(job.get("name") or "") == ci_job
            and job.get("status") == "completed"
            and job.get("conclusion") == "success"
        ]
        if matching_jobs:
            return {"run_id": run_id, "job_name": ci_job, "job_id": matching_jobs[0].get("id")}

    raise ReleaseError(
        f"Completed push CI run(s) for {expected_sha} did not include a successful required job {ci_job!r}."
    )


def _validate_tag_alignment(
    *,
    tag: str,
    expected_sha: str,
    local_state: LocalTagState,
    remote_state: RemoteTagState,
) -> None:
    if local_state.exists:
        if not local_state.is_annotated:
            raise ReleaseError(
                f"Existing local tag {tag} is lightweight, not annotated. Refusing to replace it."
            )
        if local_state.commit_sha != expected_sha:
            raise ReleaseError(
                f"Existing local tag {tag} points to {local_state.commit_sha}, not {expected_sha}. "
                "Refusing to replace an immutable tag."
            )
    if remote_state.exists:
        if not remote_state.is_annotated:
            raise ReleaseError(
                f"Existing remote tag {tag} is lightweight, not an annotated peeled tag. "
                "Refusing to accept or replace it."
            )
        if remote_state.commit_sha != expected_sha:
            raise ReleaseError(
                f"Existing remote tag {tag} points to {remote_state.commit_sha}, not {expected_sha}. "
                "Refusing to overwrite an immutable remote tag."
            )
        if (
            local_state.exists
            and local_state.tag_object_sha
            and remote_state.tag_object_sha
            and local_state.tag_object_sha != remote_state.tag_object_sha
        ):
            raise ReleaseError(
                f"Local annotated tag {tag} ({local_state.tag_object_sha}) differs from immutable "
                f"remote tag object ({remote_state.tag_object_sha})."
            )


def publish_release(
    *,
    root: pathlib.Path,
    runner: Runner,
    version: str,
    publish: bool = False,
    expected_sha: str | None = None,
    repo: str = DEFAULT_PUBLIC_REPO,
    expected_repo_id: int | None = None,
    branch: str = "main",
    ci_workflow: str = DEFAULT_CI_WORKFLOW,
    ci_job: str = DEFAULT_CI_JOB,
    push_url: str | None = None,
    canonical_tag_push: bool = False,
    skip_checks: bool = False,
    check_remote_in_dry_run: bool = False,
) -> dict[str, Any]:
    """Plan (default dry-run) or execute guarded tag and GitHub release publication."""
    parse_semver(version)
    if not standalone_engine(root):
        raise ReleaseError("Guarded GitHub release publication is only for the standalone engine repository.")

    ensure_git_repository(root, runner)
    ensure_no_forbidden_engine_dirs(root)

    if expected_repo_id is None and repo.lower() == DEFAULT_PUBLIC_REPO.lower():
        expected_repo_id = DEFAULT_PUBLIC_REPO_ID

    if expected_sha is not None and not SHA40_RE.fullmatch(expected_sha):
        raise ReleaseError(f"EXPECTED_SHA must be a 40-character lowercase hex SHA; got {expected_sha!r}")

    status = runner(["git", "status", "--porcelain"], root)
    is_clean = status.returncode == 0 and not status.stdout.strip()
    head_res = runner(["git", "rev-parse", "HEAD"], root)
    if head_res.returncode != 0:
        raise ReleaseError("Unable to determine HEAD commit.")
    head_sha = head_res.stdout.strip()

    push_target_arg: str | None = None
    sanitized_push_url = ""
    sanitized_fetch_url = ""
    remote_config_error: str | None = None
    try:
        push_target_arg, sanitized_push_url, sanitized_fetch_url = resolve_tag_push_destination(
            root,
            runner,
            expected_repo=repo,
            push_url=push_url,
            canonical_tag_push=canonical_tag_push,
        )
    except ReleaseError as exc:
        if publish:
            raise
        remote_config_error = str(exc)

    local_tag = tag_name(version, root)
    local_state = _check_local_tag(root, runner, local_tag)

    unmet_conditions: list[str] = []
    if not is_clean:
        unmet_conditions.append("Working tree is not clean.")
    if remote_config_error:
        unmet_conditions.append(remote_config_error)
    if not expected_sha:
        unmet_conditions.append("EXPECTED_SHA is not set (required for PUBLISH=1).")
    elif head_sha != expected_sha:
        unmet_conditions.append(f"Local HEAD ({head_sha}) does not match EXPECTED_SHA ({expected_sha}).")
    if local_state.exists:
        if not local_state.is_annotated:
            unmet_conditions.append(f"Local tag {local_tag} is lightweight, not annotated.")
        elif expected_sha and local_state.commit_sha != expected_sha:
            unmet_conditions.append(
                f"Local tag {local_tag} points to {local_state.commit_sha}, not EXPECTED_SHA ({expected_sha})."
            )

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
        unmet_conditions.append(str(exc))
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
            code, repo_data, err, _ = _gh_api_json(root, runner, f"repos/{repo}")
            remote_summary["checked"] = True
            if code == 0 and isinstance(repo_data, dict):
                remote_summary["repo_full_name"] = repo_data.get("full_name")
                remote_summary["repo_id"] = repo_data.get("id")
                remote_summary["repo_private"] = repo_data.get("private")
                if expected_repo_id is not None and repo_data.get("id") != expected_repo_id:
                    unmet_conditions.append(
                        f"GitHub repository ID ({repo_data.get('id')}) does not match expected ID ({expected_repo_id})."
                    )
                if repo_data.get("private") is not False:
                    unmet_conditions.append(f"GitHub repository {repo} is not public.")
            else:
                remote_summary["repo_error"] = err
                unmet_conditions.append(f"Unable to verify remote GitHub repository: {err}")
        else:
            unmet_conditions.append(
                "Live GitHub repository ID, remote main SHA, push CI workflow/job, and remote tag checks "
                "are not verified in offline dry-run."
            )

        return {
            "mode": "dry_run",
            "ready_to_publish": False,
            "repo": repo,
            "expected_repo_id": expected_repo_id,
            "branch": branch,
            "version": version,
            "tag": local_tag,
            "release_kind": release_kind,
            "previous_tag": previous_tag,
            "head_sha": head_sha,
            "expected_sha": expected_sha,
            "clean_tree": is_clean,
            "fetch_url": sanitized_fetch_url,
            "push_url": sanitized_push_url,
            "local_tag_exists": local_state.exists,
            "local_tag_commit": local_state.commit_sha,
            "local_tag_annotated": local_state.is_annotated,
            "unmet_conditions": unmet_conditions,
            "notes_preview": notes_text,
            "remote_summary": remote_summary,
        }

    # --- LIVE PUBLISH GUARDS (all fail-closed before any mutation) ---
    assert push_target_arg is not None
    if not expected_sha:
        raise ReleaseError(
            "PUBLISH=1 requires EXPECTED_SHA=<40-char main commit SHA>. "
            "Run dry-run first and pass the exact reviewed main commit."
        )
    if expected_repo_id is None:
        raise ReleaseError(
            f"PUBLISH=1 requires --expected-repo-id for non-default repository {repo!r}."
        )
    if not is_clean:
        raise ReleaseError("Working tree must be clean before publishing a release.")
    if head_sha != expected_sha:
        raise ReleaseError(
            f"Local HEAD ({head_sha}) does not match EXPECTED_SHA ({expected_sha}). "
            f"Check out the approved {branch} revision before publishing."
        )

    # 1. Verify exact GitHub repository identity (full_name, stable numeric ID, public visibility).
    code, repo_data, err, _ = _gh_api_json(root, runner, f"repos/{repo}")
    if code != 0 or not isinstance(repo_data, dict):
        raise ReleaseError(f"Unable to verify target GitHub repository {repo}: {err}")
    if str(repo_data.get("full_name") or "").lower() != repo.lower():
        raise ReleaseError(f"Repository mismatch: expected {repo}, got {repo_data.get('full_name')!r}")
    if repo_data.get("id") != expected_repo_id:
        raise ReleaseError(
            f"Repository ID mismatch for {repo}: expected {expected_repo_id}, got {repo_data.get('id')!r}."
        )
    if repo_data.get("private") is not False:
        raise ReleaseError(f"Refusing to publish public engine release to non-public repository {repo}.")

    # 2. Verify remote main branch HEAD matches EXPECTED_SHA.
    _verify_remote_main_sha(root, runner, repo, branch, expected_sha)

    # 3. Verify successful push CI workflow AND required job on main for EXPECTED_SHA.
    ci_info = _verify_required_ci(
        root,
        runner,
        repo=repo,
        branch=branch,
        expected_sha=expected_sha,
        ci_workflow=ci_workflow,
        ci_job=ci_job,
    )

    # 4. Run full local checks unless explicitly skipped.
    run_engine_checks(root, runner, skip_checks=skip_checks)

    # 5. Re-check remote main + tag alignment immediately before any tag mutation.
    _verify_remote_main_sha(root, runner, repo, branch, expected_sha)
    remote_state = _check_remote_tag(root, runner, push_target_arg, local_tag)
    _validate_tag_alignment(
        tag=local_tag,
        expected_sha=expected_sha,
        local_state=local_state,
        remote_state=remote_state,
    )

    if remote_state.exists:
        # Never fabricate a new local tag object when an immutable annotated remote tag exists.
        tag_action = "verified_existing" if local_state.exists else "verified_existing_remote"
    else:
        if not local_state.exists:
            create_tag = runner(
                ["git", "tag", "-a", local_tag, "-m", f"BookWorks {local_tag}", expected_sha],
                root,
            )
            if create_tag.returncode != 0:
                raise ReleaseError(
                    f"Failed to create annotated tag {local_tag}: {(create_tag.stderr or create_tag.stdout).strip()}"
                )
            tag_action = "created_and_pushed"
        else:
            tag_action = "pushed_existing_local"

        # Final pre-push re-check of remote main and remote tag before pushing.
        _verify_remote_main_sha(root, runner, repo, branch, expected_sha)
        recheck_remote = _check_remote_tag(root, runner, push_target_arg, local_tag)
        if recheck_remote.exists:
            _validate_tag_alignment(
                tag=local_tag,
                expected_sha=expected_sha,
                local_state=_check_local_tag(root, runner, local_tag),
                remote_state=recheck_remote,
            )
            tag_action = "verified_existing"
        else:
            push_tag = runner(["git", "push", push_target_arg, f"refs/tags/{local_tag}"], root)
            if push_tag.returncode != 0:
                raise ReleaseError(
                    f"Failed to push tag {local_tag}: {(push_tag.stderr or push_tag.stdout).strip()}"
                )

    # 6. Check existing GitHub release; distinguish 404 from API/auth/server failures.
    code, existing_release, err, is_not_found = _gh_api_json(
        root, runner, f"repos/{repo}/releases/tags/{local_tag}"
    )
    if code == 0 and isinstance(existing_release, dict):
        return {
            "mode": "published",
            "repo": repo,
            "repo_id": expected_repo_id,
            "version": version,
            "tag": local_tag,
            "commit_sha": expected_sha,
            "ci_run_id": ci_info["run_id"],
            "ci_job": ci_info["job_name"],
            "tag_action": tag_action,
            "release_action": "already_exists",
            "release_url": existing_release.get("html_url"),
        }
    if not is_not_found:
        raise ReleaseError(
            f"Unexpected GitHub API error checking existing release {local_tag}: {err}"
        )

    # Re-verify remote main and remote annotated tag immediately before creating GitHub release.
    _verify_remote_main_sha(root, runner, repo, branch, expected_sha)
    final_remote_tag = _check_remote_tag(root, runner, push_target_arg, local_tag)
    if not final_remote_tag.exists or not final_remote_tag.is_annotated or final_remote_tag.commit_sha != expected_sha:
        raise ReleaseError(
            f"Pre-release verification failed: remote annotated tag {local_tag} does not resolve to {expected_sha}."
        )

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
        "repo_id": expected_repo_id,
        "version": version,
        "tag": local_tag,
        "commit_sha": expected_sha,
        "ci_run_id": ci_info["run_id"],
        "ci_job": ci_info["job_name"],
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
        print("  1. Review diffs:       git diff -- VERSION VERSION.yml README.md CHANGELOG.md")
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
        print(f"                         make release VERSION={version} EXPECTED_SHA=$(git rev-parse HEAD)")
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
    print("  Readiness:        NOT READY FOR PUBLICATION (dry-run only; review unmet conditions below)")
    print(f"  Target repo:      {result['repo']} (expected ID: {result['expected_repo_id']}, branch: {result['branch']})")
    print(f"  Release kind:     {result['release_kind']}")
    if result["previous_tag"]:
        print(f"  Previous tag:     {result['previous_tag']}")
    print(f"  Local HEAD:       {result['head_sha']}")
    if result["expected_sha"]:
        match = "MATCH" if result["head_sha"] == result["expected_sha"] else "MISMATCH"
        print(f"  EXPECTED_SHA:     {result['expected_sha']} ({match})")
    print(f"  Clean checkout:   {'yes' if result['clean_tree'] else 'NO'}")
    print(f"  Origin fetch URL: {result['fetch_url'] or 'invalid/unverified'}")
    print(f"  Tag push target:  {result['push_url'] or 'invalid/disabled'}")
    if result["local_tag_exists"]:
        print(
            f"  Local tag {tag}:  exists -> {result['local_tag_commit']} "
            f"({'annotated' if result['local_tag_annotated'] else 'LIGHTWEIGHT - invalid'})"
        )
    else:
        print(f"  Local tag {tag}:  not created yet")

    print("\nUnmet publication readiness conditions:")
    for item in result["unmet_conditions"]:
        print(f"  - {item}")

    if result["notes_preview"]:
        print("\n--- Deterministic Markdown release notes preview ---")
        print(result["notes_preview"], end="")
        print("--- End release notes preview ---")

    print("\nGuarded operator publication command (run only after main merge + green push CI):")
    sha_hint = result["expected_sha"] or "<approved-main-sha>"
    print(f"  make release VERSION={version} PUBLISH=1 EXPECTED_SHA={sha_hint}")
    print("  (If origin pushurl is intentionally disabled, add CANONICAL_TAG_PUSH=1 without changing .git/config.)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")

    p_prep = sub.add_parser("prepare", help="Prepare release metadata and changelog without committing or tagging.")
    p_prep.add_argument("--version", required=True, help="Semantic version, e.g. 1.1.0")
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
    p_pub.add_argument("--version", required=True, help="Semantic version, e.g. 1.1.0")
    p_pub.add_argument("--publish", action="store_true", help="Actually create tag and publish GitHub release.")
    p_pub.add_argument("--expected-sha", help="Exact 40-char approved main commit SHA (required with --publish).")
    p_pub.add_argument("--repo", default=DEFAULT_PUBLIC_REPO, help="Expected GitHub owner/name.")
    p_pub.add_argument("--expected-repo-id", type=int, help="Expected stable numeric GitHub repository ID.")
    p_pub.add_argument("--branch", default="main", help="Approved release branch (default: main).")
    p_pub.add_argument("--ci-workflow", default=DEFAULT_CI_WORKFLOW, help="Required GitHub Actions workflow name.")
    p_pub.add_argument("--ci-job", default=DEFAULT_CI_JOB, help="Required GitHub Actions job name.")
    p_pub.add_argument("--push-url", help="Explicit validated GitHub tag-only push URL (does not alter .git/config).")
    p_pub.add_argument(
        "--canonical-tag-push",
        action="store_true",
        help="Push tag to canonical https://github.com/<repo>.git without modifying a disabled origin pushurl.",
    )
    p_pub.add_argument("--skip-checks", action="store_true", help="Skip redundant local make test/examples.")
    p_pub.add_argument("--check-remote", action="store_true", help="Also query GitHub repo metadata in dry-run.")
    p_pub.add_argument("--root", type=pathlib.Path, default=ROOT)

    return parser


def main(argv: list[str] | None = None, *, runner: Runner = default_runner) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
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
                expected_repo_id=args.expected_repo_id,
                branch=args.branch,
                ci_workflow=args.ci_workflow,
                ci_job=args.ci_job,
                push_url=args.push_url,
                canonical_tag_push=args.canonical_tag_push,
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
