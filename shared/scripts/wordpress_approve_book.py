#!/usr/bin/env python3
"""Explicitly approve a BookWorks profile and write a portable WordPress release.

Approval is a local Make action, not a Git-tracked file. Nothing is uploaded.
"""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import yaml

from build_wordpress import build_payload
from package_wordpress_media import build as package_media
from collection_extensions import release_attachments
from engine_context import engine_path, enter_collection, local_config_path, require_within, scoped_artifact_root


def media_plan(metadata, profile, book, config):
    """The publication's declared WordPress release plan for one profile."""
    declared = metadata.get("wordpress_release") or {}
    allowed = declared.get("profiles", [])
    if allowed != "*" and profile not in allowed:
        raise ValueError("An approved publication-specific WordPress media plan is required")
    folder = book
    if declared.get("images_workspace"):
        root = (config.get("asset_roots") or {}).get(declared["images_workspace"])
        if not root:
            raise ValueError(f"Configure asset_roots.{declared['images_workspace']}")
        folder = Path(root).expanduser().resolve()
    images = folder / declared.get("images_dir", "")
    for _, name, _alt in declared.get("images") or []:
        require_within(images / name, folder)
    files = [(role, images / name, alt) for role, name, alt in declared.get("images") or []]
    return bool(declared.get("cover", True)), files, declared.get("working_documents_register", False)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def deploy_script(metadata, style, protected, root):
    """deploy.sh for a release, from the collection's adapter or the generic one."""
    declared = str((metadata.get("wordpress_release") or {}).get("deploy_adapter") or "")
    if declared:
        adapter = (root / declared).resolve()
        if not adapter.is_relative_to(root.resolve()) or not adapter.is_file():
            raise ValueError("deploy_adapter must be a file inside the collection")
    else:
        adapter = engine_path("shared/wordpress/deploy.sh")
    return adapter.read_text(encoding="utf-8").replace("__STYLE__", style).replace("__PROTECTED__", protected)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True, type=Path)
    ap.add_argument("--profile", default="public-introduction")
    ap.add_argument("--slug", required=True)
    ap.add_argument("--config", type=Path)
    ap.add_argument("--style", choices=["wordpress-native", "original-html"], default="wordpress-native")
    args = ap.parse_args()
    _, relative_book = enter_collection(args.book)
    args.book = Path(relative_book)
    args.config = args.config or local_config_path()
    book = args.book.resolve()
    config = yaml.safe_load(args.config.read_text(encoding="utf-8")) or {}
    configured = scoped_artifact_root(config)
    if not configured:
        ap.error("Configure artifact_root or artifact_roots for this collection")
    artifact_root = Path(configured).expanduser().resolve()
    metadata = yaml.safe_load((book / "book.yml").read_text(encoding="utf-8"))
    if args.profile not in (metadata.get("profiles") or {}):
        ap.error(f"Unknown publication profile: {args.profile}")
    try:
        needs_cover, images, with_register = media_plan(metadata, args.profile, book, config)
    except ValueError as exc:
        ap.error(str(exc))
    # Build before granting approval: the cover must match the accepted PDF build.
    subprocess.run(["make", "build-book", f"BOOK={args.book}"], check=True)
    payload = build_payload(book, args.profile, args.slug, approved=True)
    revision = payload["source_commit"]
    profile_dir = Path("build") / metadata["slug"] / args.profile
    cover = profile_dir / "theme-cover.png"
    if needs_cover and not cover.is_file():
        ap.error(f"Missing generated cover: {cover}")
    target = artifact_root / metadata["slug"] / "wordpress" / args.profile / revision
    if args.style == "original-html":
        target = artifact_root / metadata["slug"] / "wordpress-original-html" / args.profile / revision
    if target.exists():
        ap.error(f"Release already exists; refusing to overwrite approved artifact: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".wordpress-release-", dir=target.parent) as temp:
        staging = Path(temp)
        plan = {"publication_key": metadata["slug"] + ":" + args.profile, "assets": []}
        sources = [("cover", cover, metadata["title"] + " cover artwork")] if needs_cover else []
        sources += images
        for role, source, alt in sources:
            if not source.is_file():
                ap.error(f"Missing archived image: {source}")
            plan["assets"].append({"role": role, "source": str(source.resolve()),
                                   "sha256": digest(source), "alt": alt, "caption": alt})
        plan_path = staging / "media-plan.json"
        plan_path.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
        if sources:
            package_media(plan_path, staging / "media")
        else:
            (staging / "media").mkdir()
            (staging / "media" / "assets").mkdir()
            (staging / "media" / "manifest.json").write_text(json.dumps({"schema_version": 1, "publication_key": plan["publication_key"], "assets": []}, indent=2) + "\n", encoding="utf-8")
        board_manifest_path = None
        if with_register:
            # The collection that declares a working-document register provides the hook.
            attach = release_attachments(Path.cwd()).get("working-documents-register")
            if attach is None:
                ap.error("This collection has no working-documents-register extension")
            # Snapshot links from the same Git revision as the approved WordPress payload.
            board_manifest = attach(Path.cwd(), revision)
            board_manifest_path = staging / "working-documents.json"
            board_manifest_path.write_text(
                json.dumps(board_manifest, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        payload_path = staging / "wordpress.json"
        payload_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if args.style == "original-html":
            profile_config = metadata["profiles"][args.profile]
            output_basename = profile_config.get("output_basename")
            if not output_basename:
                output_basename = f"{metadata['slug']}-{args.profile}"
            original = book / "output" / f"{output_basename}.html"
            if not original.is_file():
                ap.error(f"Missing original HTML build: {original}")
            original_dir = staging / "original-html"
            original_dir.mkdir()
            copied = original_dir / f"{args.slug}.html"
            shutil.copyfile(original, copied)
            original_receipt = {
                "schema_version": 1,
                "approval": "approved-original-html-for-wordpress-draft",
                "publication_key": plan["publication_key"],
                "source_commit": revision,
                "original_html_filename": copied.name,
                "original_html_sha256": digest(copied),
            }
            (staging / "original-html-approval.json").write_text(json.dumps(original_receipt, indent=2) + "\n", encoding="utf-8")
        receipt = {
            "schema_version": 1,
            "approval": "approved-for-wordpress-draft",
            "approved_at": datetime.now(timezone.utc).isoformat(),
            "publication_key": plan["publication_key"],
            "source_commit": revision,
            "wordpress_slug": args.slug,
            "payload_sha256": digest(payload_path),
            "media_manifest_sha256": digest(staging / "media" / "manifest.json"),
        }
        if board_manifest_path is not None:
            receipt["working_documents_sha256"] = digest(board_manifest_path)
            receipt["working_documents_count"] = len(board_manifest["documents"])
        (staging / "approval.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

        protected = str((metadata.get("wordpress_release") or {}).get("protected_deploy_script") or "")
        if protected and not re.fullmatch(r"[a-z0-9_]+\.sh", protected):
            ap.error("protected_deploy_script must be a plain script filename")
        try:
            deployment = deploy_script(metadata, args.style, protected, Path.cwd())
        except ValueError as error:
            ap.error(str(error))
        (staging / "deploy.sh").write_text(deployment, encoding="utf-8")
        (staging / "deploy.sh").chmod(0o755)

        shutil.move(str(staging), str(target))
    print(f"Approved {args.style} WordPress draft release: {target}")
    print("Release includes wordpress.json, approval.json and media/manifest.json + assets.")
    if board_manifest_path is not None:
        print("Release also includes checksummed working-documents.json.")
    print("No repository approval file or WordPress changes were made.")

if __name__ == "__main__":
    main()
