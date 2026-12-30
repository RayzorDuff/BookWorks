#!/usr/bin/env python3
"""Verify and audit external source assets and content-addressed attachments.

Read-only tool: never mutates source workspaces, attachment blobs, or manifests.
Resolves exact paths, canonical Unicode equivalents (NFC/NFD), and verified
content-addressed SHA-256 extension variants within the configured workspace
only, rejecting hash mismatches, ambiguous candidates, cross-workspace fallback,
and unsafe paths.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

import yaml

try:
    from asset_workspaces import (
        AssetResolutionError,
        AssetURIError,
        WorkspaceConfigError,
        load_asset_roots,
        resolve_verified_asset,
        sha256_file,
    )
    from engine_context import collection_root
except ModuleNotFoundError:
    from shared.scripts.asset_workspaces import (
        AssetResolutionError,
        AssetURIError,
        WorkspaceConfigError,
        load_asset_roots,
        resolve_verified_asset,
        sha256_file,
    )
    from shared.scripts.engine_context import collection_root


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("record must be a YAML mapping")
    return data


def _display_path(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def audit_entry(
    *,
    source_label: str,
    uri: str,
    roots: dict[str, Path],
    expected_sha256: str | None = None,
    expected_size_bytes: int | None = None,
    strict: bool = True,
) -> dict[str, Any]:
    """Audit one external asset or attachment reference without mutating anything."""
    entry: dict[str, Any] = {
        "source": source_label,
        "uri": uri,
        "expected_sha256": expected_sha256,
        "status": "ok",
        "match_kind": None,
        "resolved_path": None,
        "sha256": None,
        "size_bytes": None,
        "reason": None,
        "message": None,
        "candidates": [],
        "warnings": [],
    }
    try:
        resolved = resolve_verified_asset(
            uri,
            roots,
            expected_sha256=expected_sha256,
            expected_size_bytes=expected_size_bytes,
            require_configured=strict,
        )
    except AssetResolutionError as exc:
        entry["status"] = "error"
        entry["reason"] = exc.reason
        entry["message"] = str(exc)
        entry["candidates"] = [str(p) for p in exc.candidates]
        return entry
    except AssetURIError as exc:
        entry["status"] = "error"
        entry["reason"] = "invalid_uri"
        entry["message"] = str(exc)
        return entry

    if resolved is None:
        entry["status"] = "unconfigured"
        entry["reason"] = "workspace_unconfigured"
        entry["message"] = f"workspace is not configured for {uri}"
        return entry

    entry["match_kind"] = resolved.match_kind
    entry["resolved_path"] = str(resolved.resolved_path)
    entry["sha256"] = resolved.sha256
    entry["size_bytes"] = resolved.size_bytes
    if resolved.match_kind != "exact":
        entry["warnings"].append(
            f"resolved via {resolved.match_kind} to {resolved.resolved_path.name} "
            "(manifest and archive preserved unchanged)"
        )
    if resolved.sibling_variants:
        sibling_names = ", ".join(p.name for p in resolved.sibling_variants)
        entry["warnings"].append(
            f"coexisting sibling variant(s) in directory: {sibling_names}"
        )
    return entry


def audit_source_catalog(
    catalog_root: Path,
    roots: dict[str, Path],
    *,
    root: Path | None = None,
    strict: bool = True,
) -> list[dict[str, Any]]:
    """Audit all ``asset`` entries in a source-document catalog directory."""
    display_root = root or catalog_root.parent
    results: list[dict[str, Any]] = []
    if not catalog_root.is_dir():
        return results

    for record_path in sorted(catalog_root.glob("*.yml")):
        label = _display_path(record_path, display_root)
        try:
            record = load_yaml(record_path)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            results.append(
                {
                    "source": label,
                    "uri": None,
                    "status": "error",
                    "reason": "invalid_record",
                    "message": str(exc),
                    "warnings": [],
                }
            )
            continue
        asset = record.get("asset")
        if not isinstance(asset, dict):
            continue
        uri = asset.get("uri")
        if not isinstance(uri, str) or not uri.strip():
            results.append(
                {
                    "source": label,
                    "uri": None,
                    "status": "error",
                    "reason": "invalid_record",
                    "message": "asset.uri is required",
                    "warnings": [],
                }
            )
            continue
        expected_sha = asset.get("sha256")
        expected_size = asset.get("size_bytes")
        results.append(
            audit_entry(
                source_label=label,
                uri=uri,
                roots=roots,
                expected_sha256=expected_sha if isinstance(expected_sha, str) else None,
                expected_size_bytes=expected_size if isinstance(expected_size, int) else None,
                strict=strict,
            )
        )
    return results


def audit_attachment_manifest(
    manifest_path: Path,
    roots: dict[str, Path],
    *,
    root: Path | None = None,
    strict: bool = True,
) -> list[dict[str, Any]]:
    """Audit a Gmail/source attachment manifest read-only."""
    display_root = root or manifest_path.parent
    label_base = _display_path(manifest_path, display_root)
    try:
        manifest = load_yaml(manifest_path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return [
            {
                "source": label_base,
                "uri": None,
                "status": "error",
                "reason": "invalid_manifest",
                "message": str(exc),
                "warnings": [],
            }
        ]

    attachments = manifest.get("attachments")
    if not isinstance(attachments, list):
        return [
            {
                "source": label_base,
                "uri": None,
                "status": "error",
                "reason": "invalid_manifest",
                "message": "attachment manifest must contain an 'attachments' list",
                "warnings": [],
            }
        ]

    results: list[dict[str, Any]] = []
    for index, item in enumerate(attachments, start=1):
        label = f"{label_base}#attachment[{index}]"
        if not isinstance(item, dict):
            results.append(
                {
                    "source": label,
                    "uri": None,
                    "status": "error",
                    "reason": "invalid_manifest",
                    "message": "attachment entry must be a YAML mapping",
                    "warnings": [],
                }
            )
            continue
        blob_uri = item.get("blob_uri") or item.get("uri")
        expected_sha = item.get("sha256")
        expected_size = item.get("size_bytes")
        if not isinstance(blob_uri, str) or not blob_uri.strip():
            results.append(
                {
                    "source": label,
                    "uri": None,
                    "status": "error",
                    "reason": "invalid_manifest",
                    "message": "attachment entry requires blob_uri (or uri)",
                    "warnings": [],
                }
            )
            continue
        if not isinstance(expected_sha, str) or not expected_sha.strip():
            results.append(
                {
                    "source": label,
                    "uri": blob_uri,
                    "status": "error",
                    "reason": "invalid_hash",
                    "message": "attachment entry requires authoritative sha256",
                    "warnings": [],
                }
            )
            continue
        results.append(
            audit_entry(
                source_label=label,
                uri=blob_uri,
                roots=roots,
                expected_sha256=expected_sha,
                expected_size_bytes=expected_size if isinstance(expected_size, int) else None,
                strict=strict,
            )
        )
    return results


def summarize_audit(entries: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = {
        "total": len(entries),
        "verified": 0,
        "exact": 0,
        "unicode_equivalent": 0,
        "extension_variant": 0,
        "unconfigured": 0,
        "errors": 0,
        "warnings": 0,
    }
    error_reasons: dict[str, int] = {}
    for entry in entries:
        status = entry.get("status")
        if status == "ok":
            counts["verified"] += 1
            kind = entry.get("match_kind")
            if kind in counts:
                counts[kind] += 1
        elif status == "unconfigured":
            counts["unconfigured"] += 1
        else:
            counts["errors"] += 1
            reason = str(entry.get("reason") or "unknown")
            error_reasons[reason] = error_reasons.get(reason, 0) + 1
        counts["warnings"] += len(entry.get("warnings") or [])
    return {
        "read_only": True,
        "summary": counts,
        "error_reasons": dict(sorted(error_reasons.items())),
        "entries": entries,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail when a referenced asset workspace is not configured (default unless --audit).",
    )
    parser.add_argument(
        "--audit",
        action="store_true",
        help="Run a read-only integrity audit with detailed diagnostics across catalogs and manifests.",
    )
    parser.add_argument(
        "--catalog-root",
        type=Path,
        help="Source-document catalog directory (defaults to <collection>/catalogs/source-documents).",
    )
    parser.add_argument(
        "--attachment-manifest",
        action="append",
        type=Path,
        default=[],
        help="Optional attachment manifest YAML to include in the read-only audit (repeatable).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="Optional .bookworks.local.yml path override.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit the audit report as JSON.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    root = collection_root()
    catalog_root = (
        args.catalog_root.expanduser().resolve()
        if args.catalog_root
        else root / "catalogs" / "source-documents"
    )
    strict = args.strict or not args.audit

    try:
        roots = load_asset_roots(args.config.expanduser().resolve() if args.config else None)
    except WorkspaceConfigError as exc:
        print(f"Asset validation error: {exc}", file=sys.stderr)
        return 1

    entries: list[dict[str, Any]] = []
    entries.extend(audit_source_catalog(catalog_root, roots, root=root, strict=strict))
    for manifest_path in args.attachment_manifest:
        entries.extend(
            audit_attachment_manifest(
                manifest_path.expanduser().resolve(),
                roots,
                root=root,
                strict=strict,
            )
        )

    report = summarize_audit(entries)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=False))
        return 1 if report["summary"]["errors"] else 0

    errors = [entry for entry in entries if entry.get("status") == "error"]
    warnings = [
        (entry, warning)
        for entry in entries
        for warning in (entry.get("warnings") or [])
    ]
    unconfigured = [entry for entry in entries if entry.get("status") == "unconfigured"]

    if args.audit and warnings:
        print("Asset audit notices:")
        for entry, warning in warnings:
            print(f"  - {entry['source']} ({entry['uri']}): {warning}")
    if args.audit and unconfigured:
        print("Asset audit unconfigured workspaces:")
        for entry in unconfigured:
            print(f"  - {entry['source']}: {entry['message']}")

    if errors:
        print("Asset validation errors:", file=sys.stderr)
        for entry in errors:
            reason = entry.get("reason") or "error"
            print(f"  - {entry['source']} [{reason}]: {entry['message']}", file=sys.stderr)
        return 1

    summary = report["summary"]
    if args.audit:
        print(
            f"Audited {summary['total']} asset(s) (read-only): "
            f"{summary['verified']} verified "
            f"({summary['exact']} exact, {summary['unicode_equivalent']} unicode_equivalent, "
            f"{summary['extension_variant']} extension_variant), "
            f"{summary['unconfigured']} unconfigured, {summary['errors']} error(s), "
            f"{summary['warnings']} notice(s)."
        )
    else:
        print(f"Validated {summary['verified']} external source asset(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
