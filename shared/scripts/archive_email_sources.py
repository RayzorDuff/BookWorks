#!/usr/bin/env python3
"""Create a portable, bounded ZIP from one or more configured Gmail source archives."""
from __future__ import annotations

import sys
import argparse
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import zipfile

import yaml

try:
    from shared.scripts.asset_workspaces import load_asset_roots
except ImportError:  # pragma: no cover
    from asset_workspaces import load_asset_roots  # type: ignore

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
DEFAULT_DEFINITION_ROOT = ROOT / "catalogs/email-sources"
DEFAULT_CONFIG = ROOT / ".bookworks.local.yml"
PROPERTY_CORPUS_DEFINITION = ROOT / "catalogs/source-corpora/property-correspondence.yml"
SENSITIVE_FILENAMES = {
    ".bookworks.local.yml",
    ".env",
    "credentials.json",
    "client_secret.json",
    "token.json",
    "gmail-token.json",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_definition(source_id: str, definition_root: Path) -> dict:
    path = definition_root / f"{source_id}.yml"
    if not path.is_file():
        raise ValueError(f"Email source definition not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if data.get("id") != source_id:
        raise ValueError(f"{path}: id does not match requested source {source_id!r}")
    archive = data.get("archive") or {}
    workspace = archive.get("workspace")
    relative_path = archive.get("relative_path")
    if not workspace or not relative_path:
        raise ValueError(f"{path}: archive.workspace and archive.relative_path are required")
    return data


def iter_source_files(root: Path):
    if not root.is_dir():
        raise ValueError(f"Configured email archive directory does not exist: {root}")
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Refusing to archive symlink: {path}")
        if not path.is_file():
            continue
        if path.name in SENSITIVE_FILENAMES:
            raise ValueError(f"Refusing to archive sensitive configuration/credential file: {path}")
        if path.name == ".DS_Store":
            continue
        yield path


def _property_corpus_member_ids() -> set[str]:
    if not PROPERTY_CORPUS_DEFINITION.is_file():
        return set()
    data = yaml.safe_load(PROPERTY_CORPUS_DEFINITION.read_text(encoding="utf-8")) or {}
    return {str(value) for value in data.get("email_source_ids") or [] if str(value)}


def create_archive(source_ids: list[str], output: Path, *, config: Path, definition_root: Path) -> dict:
    property_members = _property_corpus_member_ids()
    selected_property_members = sorted(set(source_ids) & property_members)
    if selected_property_members:
        raise ValueError(
            "Property correspondence source IDs are logical memberships in the shared "
            "property-correspondence corpus, not separate physical archive directories: "
            + ", ".join(selected_property_members)
            + ". Use `make property-correspondence-bundle` for a bounded canonical-corpus handoff."
        )
    roots = load_asset_roots(config)
    if not roots:
        raise ValueError(f"No asset_roots are configured in {config}")
    output = output.expanduser().resolve(strict=False)
    output.parent.mkdir(parents=True, exist_ok=True)

    manifest = {
        "archive_type": "bookworks_email_source_bundle",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_ids": source_ids,
        "sources": [],
        "files": [],
    }

    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for source_id in source_ids:
            data = load_definition(source_id, definition_root)
            archive = data["archive"]
            workspace = str(archive["workspace"])
            relative_path = str(archive["relative_path"]).strip("/")
            workspace_root = roots.get(workspace)
            if workspace_root is None:
                raise ValueError(f"Workspace {workspace!r} required by {source_id!r} is not configured in {config}")
            source_root = (workspace_root / Path(relative_path)).resolve(strict=False)
            resolved_workspace = workspace_root.resolve(strict=False)
            try:
                source_root.relative_to(resolved_workspace)
            except ValueError as exc:
                raise ValueError(f"Archive path for {source_id!r} escapes configured workspace {workspace!r}") from exc

            file_count = 0
            total_bytes = 0
            for path in iter_source_files(source_root):
                relative = path.relative_to(source_root).as_posix()
                size = path.stat().st_size
                digest = sha256_file(path)
                member = f"sources/{source_id}/{relative}"
                bundle.write(path, member)
                manifest["files"].append({
                    "source_id": source_id,
                    "relative_path": relative,
                    "size_bytes": size,
                    "sha256": digest,
                })
                file_count += 1
                total_bytes += size

            manifest["sources"].append({
                "source_id": source_id,
                "source_set": data.get("source_set"),
                "workspace": workspace,
                "relative_path": relative_path,
                "file_count": file_count,
                "total_bytes": total_bytes,
            })

        manifest_bytes = yaml.safe_dump(manifest, sort_keys=False).encode("utf-8")
        bundle.writestr("bookworks-email-source-bundle.yml", manifest_bytes)

    manifest["output"] = str(output)
    manifest["archive_size_bytes"] = output.stat().st_size
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="append", required=True, dest="sources", help="catalogs/email-sources id; repeat for multiple source sets")
    parser.add_argument("--output", required=True, type=Path, help="ZIP file to create")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="local workspace configuration")
    parser.add_argument("--definition-root", type=Path, default=DEFAULT_DEFINITION_ROOT, help="email-source definition directory")
    args = parser.parse_args()
    try:
        result = create_archive(args.sources, args.output, config=args.config, definition_root=args.definition_root)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"Wrote {result['output']}")
    print(f"Source sets: {len(result['sources'])}")
    print(f"Files: {len(result['files'])}")
    print(f"Archive bytes: {result['archive_size_bytes']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
