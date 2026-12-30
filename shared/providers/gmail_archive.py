#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
import copy
import hashlib
import json
import mimetypes
import os
from pathlib import Path
from typing import Any, Callable, Iterable

import yaml

from .base import ProviderError

try:
    from shared.scripts.asset_workspaces import (
        AssetResolutionError,
        AssetURIError,
        WorkspaceConfigError,
        asset_uri,
        content_addressed_filename,
        load_asset_roots,
        resolve_asset_uri,
        resolve_verified_asset,
    )
except ImportError:  # acquisition_queue.py imports providers with shared/ on sys.path
    from scripts.asset_workspaces import (  # type: ignore
        AssetResolutionError,
        AssetURIError,
        WorkspaceConfigError,
        asset_uri,
        content_addressed_filename,
        load_asset_roots,
        resolve_asset_uri,
        resolve_verified_asset,
    )


@dataclass(frozen=True)
class ArchivedMessage:
    gmail_message_id: str
    gmail_thread_id: str
    raw_uri: str
    metadata_uri: str
    sha256: str
    size_bytes: int
    disposition: str

    def as_manifest_entry(self) -> dict[str, Any]:
        return {
            "gmail_message_id": self.gmail_message_id,
            "gmail_thread_id": self.gmail_thread_id,
            "raw_uri": self.raw_uri,
            "metadata_uri": self.metadata_uri,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "disposition": self.disposition,
        }



def _header_text(message: Any, name: str) -> str | None:
    value = message.get(name)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _addresses(message: Any, name: str) -> list[dict[str, str]]:
    values = message.get_all(name, [])
    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    raw_values = [str(value) for value in values]
    try:
        parsed_addresses = getaddresses(raw_values, strict=False)
    except TypeError:  # Python < 3.13 has no strict parameter.
        parsed_addresses = getaddresses(raw_values)
    except ValueError:
        # Preserve normalization availability for malformed historical mail.
        parsed_addresses = []
    for display_name, address in parsed_addresses:
        address = address.strip()
        display_name = display_name.strip()
        if not address and not display_name:
            continue
        key = (display_name, address.lower())
        if key in seen:
            continue
        seen.add(key)
        item: dict[str, str] = {}
        if display_name:
            item["name"] = display_name
        if address:
            item["address"] = address
            item["address_normalized"] = address.lower()
            if "@" in address:
                item["domain"] = address.rsplit("@", 1)[1].lower()
        result.append(item)
    return result


def _normalized_date(message: Any) -> dict[str, str | None]:
    raw = _header_text(message, "Date")
    parsed: str | None = None
    if raw:
        try:
            value = parsedate_to_datetime(raw)
            if value is not None:
                if value.tzinfo is None:
                    parsed = value.isoformat()
                else:
                    parsed = value.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError):
            parsed = None
    return {"raw": raw, "iso8601": parsed}


def _reference_ids(message: Any) -> list[str]:
    raw = _header_text(message, "References")
    if not raw:
        return []
    # RFC Message-IDs are normally bracketed; retain non-bracketed tokens as a
    # conservative fallback rather than dropping provenance from malformed mail.
    import re
    bracketed = re.findall(r"<[^<>]+>", raw)
    if bracketed:
        return bracketed
    return [token for token in raw.split() if token]


def normalize_rfc_message(raw_bytes: bytes) -> dict[str, Any]:
    """Create derivative, portable metadata from canonical RFC message bytes."""
    parsed = BytesParser(policy=policy.default).parsebytes(raw_bytes)
    attachment_parts = 0
    named_parts = 0
    leaf_parts = 0
    for part in parsed.walk():
        if part.is_multipart():
            continue
        leaf_parts += 1
        filename = part.get_filename()
        disposition = part.get_content_disposition()
        if filename:
            named_parts += 1
        if disposition == "attachment" or filename:
            attachment_parts += 1
    return {
        "rfc_message_id": _header_text(parsed, "Message-ID"),
        "in_reply_to": _header_text(parsed, "In-Reply-To"),
        "references": _reference_ids(parsed),
        "subject": _header_text(parsed, "Subject"),
        "date": _normalized_date(parsed),
        "participants": {
            "from": _addresses(parsed, "From"),
            "to": _addresses(parsed, "To"),
            "cc": _addresses(parsed, "Cc"),
            "bcc": _addresses(parsed, "Bcc"),
            "reply_to": _addresses(parsed, "Reply-To"),
        },
        "mime": {
            "content_type": parsed.get_content_type(),
            "is_multipart": parsed.is_multipart(),
            "leaf_part_count": leaf_parts,
            "named_part_count": named_parts,
            "attachment_candidate_count": attachment_parts,
            "attachment_extraction": "not_started",
        },
    }



def _attachment_payload(part: Any) -> bytes:
    """Return stable bytes for an attachment-candidate MIME part."""
    decoded = part.get_payload(decode=True)
    if isinstance(decoded, bytes):
        return decoded
    payload = part.get_payload()
    if isinstance(payload, list):
        # message/rfc822 commonly appears as a list containing one parsed message.
        return b"\r\n".join(
            item.as_bytes(policy=policy.default) if hasattr(item, "as_bytes") else str(item).encode("utf-8")
            for item in payload
        )
    if isinstance(payload, str):
        charset = part.get_content_charset() or "utf-8"
        try:
            return payload.encode(charset, errors="replace")
        except LookupError:
            return payload.encode("utf-8", errors="replace")
    # Multipart attachment containers are uncommon but should still be preserved
    # as a MIME entity rather than silently skipped.
    return part.as_bytes(policy=policy.default)


def _attachment_candidates(message: Any) -> list[tuple[str, Any]]:
    """Return deterministic MIME attachment candidates without descending into attached messages."""
    result: list[tuple[str, Any]] = []

    def visit(part: Any, path: str) -> None:
        filename = part.get_filename()
        disposition = part.get_content_disposition()
        is_candidate = disposition == "attachment" or bool(filename)
        if is_candidate:
            result.append((path, part))
            return
        if part.is_multipart():
            payload = part.get_payload()
            if isinstance(payload, list):
                for index, child in enumerate(payload, start=1):
                    child_path = f"{path}.{index}" if path else str(index)
                    visit(child, child_path)

    visit(message, "")
    return result


def _suggested_filename(part: Any, part_path: str) -> str:
    filename = part.get_filename()
    if filename:
        return str(filename)
    content_type = part.get_content_type() or "application/octet-stream"
    extension = mimetypes.guess_extension(content_type) or ".bin"
    safe_part = part_path.replace(".", "-") or "1"
    return f"attachment-{safe_part}{extension}"


class GmailMessageArchive:
    """Immutable external-workspace archive for selected Gmail messages."""

    def __init__(
        self,
        *,
        workspace: str,
        relative_path: str,
        source_set: str,
        project_ids: list[str] | None = None,
        roots: dict[str, Path] | None = None,
        now_factory: Callable[[], datetime] | None = None,
    ) -> None:
        self.workspace = workspace
        self.relative_path = relative_path.strip("/")
        self.source_set = source_set
        self.project_ids = list(project_ids or [])
        self.roots = roots if roots is not None else load_asset_roots()
        self.now_factory = now_factory or (lambda: datetime.now(timezone.utc))
        try:
            self.base_uri = asset_uri(workspace, self.relative_path)
            self.base_path = resolve_asset_uri(self.base_uri, self.roots)
        except (AssetURIError, WorkspaceConfigError) as exc:
            raise ProviderError(f"Gmail archive configuration error: {exc}") from exc
        if self.base_path is None:
            raise ProviderError(
                f"Gmail archive workspace '{workspace}' is not configured in .bookworks.local.yml"
            )
        root = self.roots.get(workspace)
        if root is None or not root.exists():
            raise ProviderError(f"Gmail archive workspace does not exist locally: {root}")
        if not root.is_dir():
            raise ProviderError(f"Gmail archive workspace is not a directory: {root}")

    @staticmethod
    def _sha256(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.tmp")
        try:
            with temp.open("xb") as handle:
                handle.write(data)
                handle.flush()
            temp.replace(path)
        except FileExistsError as exc:
            raise ProviderError(f"Temporary Gmail archive file already exists: {temp}") from exc
        finally:
            if temp.exists():
                temp.unlink()

    @staticmethod
    def _replace_derivative(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.tmp")
        try:
            temp.write_bytes(data)
            temp.replace(path)
        finally:
            if temp.exists():
                temp.unlink()

    def _relative_uri(self, child: str) -> str:
        return asset_uri(self.workspace, f"{self.relative_path}/{child}")

    @staticmethod
    def _canonical_blob_rel(
        digest: str,
        *,
        content_type: str | None = None,
        original_filename: str | None = None,
    ) -> str:
        """Return the stable canonical derivative path for one attachment digest.

        SHA-256 remains the authoritative identity. Newly materialized blobs use
        a deterministic MIME-based extension (falling back to ``.blob`` when
        unknown) so cloud-backed filesystems such as macOS Google Drive File
        Provider do not rewrite extensionless filenames out from under the URI.
        Existing extensionless, ``.blob``, and extension-bearing variants remain
        readable and reusable without renaming.
        """
        filename = content_addressed_filename(
            digest,
            media_type=content_type,
            original_filename=original_filename,
        )
        return f"attachments/blobs/{filename}"

    def _verified_raw_bytes_for_record(self, record: dict[str, Any], *, message_id: str) -> bytes:
        """Resolve and verify one immutable raw message before derivative recovery."""
        raw_info = record.get("raw_message") or {}
        raw_uri = raw_info.get("uri") if isinstance(raw_info, dict) else None
        if not isinstance(raw_uri, str):
            raise ProviderError(
                f"Gmail archive metadata is incomplete for derivative recovery: {message_id}"
            )
        try:
            raw_path = resolve_asset_uri(raw_uri, self.roots)
        except (AssetURIError, WorkspaceConfigError) as exc:
            raise ProviderError(f"Gmail archive metadata has invalid raw URI: {exc}") from exc
        if raw_path is None or not raw_path.is_file():
            raise ProviderError(f"Gmail archived raw message is missing for {message_id}")
        raw_bytes = raw_path.read_bytes()
        expected = raw_info.get("sha256")
        actual = self._sha256(raw_bytes)
        if expected != actual:
            raise ProviderError(
                f"Gmail archive integrity conflict for message {message_id}: canonical hash differs"
            )
        return raw_bytes

    def _materialize_manifest_blob_from_occurrences(
        self,
        *,
        digest: str,
        occurrences: list[dict[str, Any]],
        records_by_message_id: dict[str, dict[str, Any]],
    ) -> tuple[str, int, str]:
        """Rebuild one missing final-manifest blob from verified raw message evidence.

        This is a last-mile invariant for the shared attachment manifest. Extraction may
        reuse historical derivative URIs, but it may never publish a manifest whose
        selected blob URI is missing or hash-invalid. When the selected URI is stale,
        recover the bytes from any manifest occurrence's verified raw ``.eml`` and
        materialize those bytes in the shared canonical blob store.
        """
        for occurrence in occurrences:
            message_id = str(occurrence.get("gmail_message_id") or "")
            record = records_by_message_id.get(message_id)
            if not message_id or record is None:
                continue
            raw_bytes = self._verified_raw_bytes_for_record(record, message_id=message_id)
            parsed = BytesParser(policy=policy.default).parsebytes(raw_bytes)
            for _part_path, part in _attachment_candidates(parsed):
                payload = _attachment_payload(part)
                if self._sha256(payload) != digest:
                    continue

                blob_rel = self._canonical_blob_rel(
                    digest,
                    content_type=part.get_content_type(),
                    original_filename=part.get_filename(),
                )
                blob_path = self.base_path / blob_rel
                blob_path.parent.mkdir(parents=True, exist_ok=True)
                temp = blob_path.with_name(f".{blob_path.name}.materialize.tmp")
                try:
                    with temp.open("wb") as handle:
                        handle.write(payload)
                        handle.flush()
                        os.fsync(handle.fileno())
                    temp.replace(blob_path)
                finally:
                    if temp.exists():
                        temp.unlink()

                if not blob_path.is_file() or self._sha256(blob_path.read_bytes()) != digest:
                    # Some cloud-backed filesystems can expose rename visibility
                    # inconsistently. A derivative is reproducible, so make one direct
                    # verified write before failing closed.
                    with blob_path.open("wb") as handle:
                        handle.write(payload)
                        handle.flush()
                        os.fsync(handle.fileno())
                if not blob_path.is_file() or self._sha256(blob_path.read_bytes()) != digest:
                    raise ProviderError(
                        f"Unable to materialize canonical Gmail attachment derivative for "
                        f"SHA-256 {digest} from verified message {message_id}"
                    )

                blob_uri = self._relative_uri(blob_rel)
                return blob_uri, len(payload), message_id

        raise ProviderError(
            f"Unable to reconstruct Gmail attachment SHA-256 {digest} from any verified "
            "raw-message occurrence"
        )

    def metadata_uri_for(self, message_id: str) -> str:
        return self._relative_uri(f"metadata/{message_id}.yml")

    def archived_message_records(self) -> dict[str, dict[str, Any]]:
        return {
            str(record.get("gmail_message_id")): record
            for record in self._metadata_records()
            if record.get("gmail_message_id")
        }

    def adopt_archived_message(
        self,
        record: dict[str, Any],
        *,
        origin_source_set: str,
        origin_metadata_uri: str,
    ) -> ArchivedMessage:
        """Adopt an immutable raw Gmail message by URI without copying or re-downloading it."""
        if not isinstance(record, dict) or record.get("record_type") != "gmail_archived_message":
            raise ProviderError("Gmail canonical adoption requires an archived-message metadata record")
        message_id = str(record.get("gmail_message_id") or "")
        thread_id = str(record.get("gmail_thread_id") or "")
        raw_info = record.get("raw_message") or {}
        raw_uri = raw_info.get("uri") if isinstance(raw_info, dict) else None
        digest = raw_info.get("sha256") if isinstance(raw_info, dict) else None
        if not message_id or not isinstance(raw_uri, str) or not isinstance(digest, str):
            raise ProviderError("Gmail canonical adoption metadata is incomplete")
        try:
            raw_path = resolve_asset_uri(raw_uri, self.roots)
        except (AssetURIError, WorkspaceConfigError) as exc:
            raise ProviderError(f"Gmail canonical adoption has invalid raw URI: {exc}") from exc
        if raw_path is None or not raw_path.is_file():
            raise ProviderError(f"Gmail canonical adoption raw message is missing for {message_id}")
        raw_bytes = raw_path.read_bytes()
        if self._sha256(raw_bytes) != digest:
            raise ProviderError(
                f"Gmail canonical adoption integrity conflict for message {message_id}: source hash differs"
            )

        metadata_path = self.base_path / f"metadata/{message_id}.yml"
        canonical = copy.deepcopy(record)
        canonical["source_set"] = self.source_set
        canonical["project_ids"] = self.project_ids
        canonical["canonical_adoption"] = {
            "origin_source_set": str(origin_source_set),
            "origin_metadata_uri": str(origin_metadata_uri),
            "adopted_at": self.now_factory().astimezone(timezone.utc).isoformat(),
            "raw_message_copied": False,
            "raw_message_retrieved_from_gmail": False,
        }
        disposition = "adopted_existing"
        if metadata_path.exists():
            existing = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
            existing_raw = existing.get("raw_message") if isinstance(existing, dict) else {}
            if not isinstance(existing_raw, dict) or existing_raw.get("sha256") != digest:
                raise ProviderError(
                    f"Gmail canonical metadata conflict for message {message_id}: canonical hash differs"
                )
            disposition = "already_archived"
        else:
            self._atomic_write(
                metadata_path,
                yaml.safe_dump(canonical, sort_keys=False, allow_unicode=True).encode("utf-8"),
            )

        return ArchivedMessage(
            gmail_message_id=message_id,
            gmail_thread_id=thread_id,
            raw_uri=raw_uri,
            metadata_uri=self.metadata_uri_for(message_id),
            sha256=digest,
            size_bytes=len(raw_bytes),
            disposition=disposition,
        )

    def set_source_memberships(self, message_id: str, memberships: list[dict[str, Any]]) -> None:
        metadata_path = self.base_path / f"metadata/{message_id}.yml"
        if not metadata_path.exists():
            raise ProviderError(f"Gmail canonical metadata is missing for membership update: {message_id}")
        record = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
        if not isinstance(record, dict) or record.get("record_type") != "gmail_archived_message":
            raise ProviderError(f"Invalid Gmail canonical metadata for membership update: {message_id}")
        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for membership in memberships:
            if not isinstance(membership, dict):
                continue
            source_id = str(membership.get("email_source_id") or "").strip()
            if not source_id or source_id in seen:
                continue
            seen.add(source_id)
            normalized.append({
                "email_source_id": source_id,
                "project_ids": sorted({
                    str(item).strip() for item in membership.get("project_ids") or [] if str(item).strip()
                }),
            })
        normalized.sort(key=lambda item: item["email_source_id"])
        record["source_memberships"] = normalized
        self._replace_derivative(
            metadata_path,
            yaml.safe_dump(record, sort_keys=False, allow_unicode=True).encode("utf-8"),
        )

    def archive_raw_message(self, message: Any) -> ArchivedMessage:
        message_id = str(message.message_id)
        thread_id = str(message.thread_id or "")
        raw_bytes = bytes(message.raw_bytes)
        digest = self._sha256(raw_bytes)
        raw_rel = f"messages/{message_id}.eml"
        metadata_rel = f"metadata/{message_id}.yml"
        raw_path = self.base_path / raw_rel
        metadata_path = self.base_path / metadata_rel
        disposition = "created"

        if raw_path.exists():
            if not raw_path.is_file():
                raise ProviderError(f"Gmail archive path is not a file: {raw_path}")
            existing = raw_path.read_bytes()
            if self._sha256(existing) != digest:
                raise ProviderError(
                    f"Gmail archive integrity conflict for message {message_id}: existing .eml bytes differ"
                )
            disposition = "already_archived"
        else:
            self._atomic_write(raw_path, raw_bytes)

        metadata = {
            "record_type": "gmail_archived_message",
            "provider": "gmail",
            "source_set": self.source_set,
            "project_ids": self.project_ids,
            "gmail_message_id": message_id,
            "gmail_thread_id": thread_id,
            "gmail_history_id": message.history_id,
            "gmail_label_ids": list(message.label_ids),
            "gmail_internal_date": message.internal_date,
            "gmail_size_estimate": message.size_estimate,
            "raw_message": {
                "uri": self._relative_uri(raw_rel),
                "format": "eml",
                "media_type": "message/rfc822",
                "size_bytes": len(raw_bytes),
                "sha256": digest,
                "immutable": True,
            },
            "normalized_message": normalize_rfc_message(raw_bytes),
            "attachment_extraction": "not_started",
            "acquisition": {
                "acquired_at": self.now_factory().astimezone(timezone.utc).isoformat(),
                "oauth_scope": "https://www.googleapis.com/auth/gmail.readonly",
            },
        }
        metadata_bytes = yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True).encode("utf-8")
        if metadata_path.exists():
            existing = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
            existing_raw = existing.get("raw_message") if isinstance(existing, dict) else {}
            if not isinstance(existing_raw, dict) or existing_raw.get("sha256") != digest:
                raise ProviderError(
                    f"Gmail archive metadata conflict for message {message_id}: canonical hash differs"
                )
            # Metadata is derivative and may reflect current Gmail mailbox state;
            # canonical .eml bytes remain immutable. Preserve original acquisition
            # provenance while refreshing provider metadata and normalized fields.
            existing["gmail_thread_id"] = metadata["gmail_thread_id"]
            existing["gmail_history_id"] = metadata["gmail_history_id"]
            existing["gmail_label_ids"] = metadata["gmail_label_ids"]
            existing["gmail_internal_date"] = metadata["gmail_internal_date"]
            existing["gmail_size_estimate"] = metadata["gmail_size_estimate"]
            existing["normalized_message"] = metadata["normalized_message"]
            existing["attachment_extraction"] = existing.get("attachment_extraction", "not_started")
            metadata_bytes = yaml.safe_dump(existing, sort_keys=False, allow_unicode=True).encode("utf-8")
            self._replace_derivative(metadata_path, metadata_bytes)
        else:
            self._atomic_write(metadata_path, metadata_bytes)

        return ArchivedMessage(
            gmail_message_id=message_id,
            gmail_thread_id=thread_id,
            raw_uri=self._relative_uri(raw_rel),
            metadata_uri=self._relative_uri(metadata_rel),
            sha256=digest,
            size_bytes=len(raw_bytes),
            disposition=disposition,
        )

    def _metadata_records(self) -> list[dict[str, Any]]:
        metadata_dir = self.base_path / "metadata"
        if not metadata_dir.exists():
            return []
        records: list[dict[str, Any]] = []
        for path in sorted(metadata_dir.glob("*.yml")):
            record = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if not isinstance(record, dict) or record.get("record_type") != "gmail_archived_message":
                continue
            records.append(record)
        return records

    @staticmethod
    def _message_sort_key(record: dict[str, Any]) -> tuple[int, str]:
        value = record.get("gmail_internal_date")
        try:
            millis = int(value) if value is not None else 0
        except (TypeError, ValueError):
            millis = 0
        return millis, str(record.get("gmail_message_id") or "")

    def write_corpus_manifests(self) -> dict[str, Any]:
        """Write deterministic message and per-thread derivative manifests."""
        records = self._metadata_records()
        records.sort(key=self._message_sort_key)
        messages: list[dict[str, Any]] = []
        threads: dict[str, list[dict[str, Any]]] = {}
        for record in records:
            normalized = record.get("normalized_message") or {}
            participants = normalized.get("participants") if isinstance(normalized, dict) else {}
            entry = {
                "gmail_message_id": record.get("gmail_message_id"),
                "gmail_thread_id": record.get("gmail_thread_id"),
                "gmail_internal_date": record.get("gmail_internal_date"),
                "rfc_message_id": normalized.get("rfc_message_id") if isinstance(normalized, dict) else None,
                "in_reply_to": normalized.get("in_reply_to") if isinstance(normalized, dict) else None,
                "references": normalized.get("references", []) if isinstance(normalized, dict) else [],
                "date": normalized.get("date") if isinstance(normalized, dict) else None,
                "subject": normalized.get("subject") if isinstance(normalized, dict) else None,
                "participants": participants if isinstance(participants, dict) else {},
                "raw_uri": (record.get("raw_message") or {}).get("uri"),
                "metadata_uri": self._relative_uri(f"metadata/{record.get('gmail_message_id')}.yml"),
                "sha256": (record.get("raw_message") or {}).get("sha256"),
                "attachments": record.get("attachments", []),
                "source_memberships": record.get("source_memberships", []),
            }
            messages.append(entry)
            thread_id = str(record.get("gmail_thread_id") or "")
            if thread_id:
                threads.setdefault(thread_id, []).append(entry)

        message_manifest = {
            "record_type": "gmail_message_manifest",
            "provider": "gmail",
            "source_set": self.source_set,
            "project_ids": self.project_ids,
            "message_count": len(messages),
            "messages": messages,
        }
        message_manifest_path = self.base_path / "manifests/messages.yml"
        self._replace_derivative(
            message_manifest_path,
            yaml.safe_dump(message_manifest, sort_keys=False, allow_unicode=True).encode("utf-8"),
        )

        thread_dir = self.base_path / "manifests/threads"
        thread_dir.mkdir(parents=True, exist_ok=True)
        active_names: set[str] = set()
        thread_uris: list[str] = []
        for thread_id, entries in sorted(threads.items()):
            def entry_sort_key(item: dict[str, Any]) -> tuple[int, str]:
                try:
                    millis = int(item.get("gmail_internal_date") or 0)
                except (TypeError, ValueError):
                    millis = 0
                return millis, str(item.get("gmail_message_id") or "")

            entries.sort(key=entry_sort_key)
            subject = next((item.get("subject") for item in entries if item.get("subject")), None)
            manifest = {
                "record_type": "gmail_thread_manifest",
                "provider": "gmail",
                "source_set": self.source_set,
                "project_ids": self.project_ids,
                "gmail_thread_id": thread_id,
                "message_count": len(entries),
                "subject": subject,
                "first_internal_date": entries[0].get("gmail_internal_date") if entries else None,
                "last_internal_date": entries[-1].get("gmail_internal_date") if entries else None,
                "messages": entries,
            }
            filename = f"{thread_id}.yml"
            active_names.add(filename)
            path = thread_dir / filename
            self._replace_derivative(
                path,
                yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True).encode("utf-8"),
            )
            thread_uris.append(self._relative_uri(f"manifests/threads/{filename}"))

        # Remove stale derivative thread manifests if metadata was deliberately removed.
        for path in thread_dir.glob("*.yml"):
            if path.name not in active_names:
                path.unlink()

        return {
            "message_manifest_uri": self._relative_uri("manifests/messages.yml"),
            "thread_manifest_count": len(thread_uris),
            "thread_manifest_uris": thread_uris,
            "message_count": len(messages),
        }

    def reindex(self) -> dict[str, Any]:
        """Rebuild normalized metadata/manifests from already archived .eml files."""
        metadata_dir = self.base_path / "metadata"
        normalized_count = 0
        if metadata_dir.exists():
            for metadata_path in sorted(metadata_dir.glob("*.yml")):
                record = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
                if not isinstance(record, dict) or record.get("record_type") != "gmail_archived_message":
                    continue
                message_id = str(record.get("gmail_message_id") or "")
                raw_info = record.get("raw_message") or {}
                raw_uri = raw_info.get("uri") if isinstance(raw_info, dict) else None
                if not message_id or not isinstance(raw_uri, str):
                    raise ProviderError(f"Gmail archive metadata is incomplete: {metadata_path}")
                try:
                    raw_path = resolve_asset_uri(raw_uri, self.roots)
                except (AssetURIError, WorkspaceConfigError) as exc:
                    raise ProviderError(f"Gmail archive metadata has invalid raw URI: {exc}") from exc
                if raw_path is None or not raw_path.is_file():
                    raise ProviderError(f"Gmail archived raw message is missing for {message_id}")
                raw_bytes = raw_path.read_bytes()
                expected = raw_info.get("sha256")
                actual = self._sha256(raw_bytes)
                if expected != actual:
                    raise ProviderError(f"Gmail archive integrity conflict for message {message_id}: canonical hash differs")
                record["normalized_message"] = normalize_rfc_message(raw_bytes)
                record["attachment_extraction"] = record.get("attachment_extraction", "not_started")
                self._replace_derivative(
                    metadata_path,
                    yaml.safe_dump(record, sort_keys=False, allow_unicode=True).encode("utf-8"),
                )
                normalized_count += 1
        manifests = self.write_corpus_manifests()
        return {"normalized_message_count": normalized_count, **manifests}

    def extract_attachments(self) -> dict[str, Any]:
        """Extract attachment MIME parts from canonical .eml files into a hash-deduplicated blob store.

        Attachment blobs and manifests are reproducible derivatives of the immutable raw
        message. Existing derivative blobs are reused when their recorded SHA-256 still
        verifies. If an adopted/previous derivative is missing or fails integrity, rebuild
        only that message's attachment derivatives from the verified raw .eml instead of
        re-downloading the Gmail message or mutating the origin archive.
        """
        records = self._metadata_records()
        records.sort(key=self._message_sort_key)
        unique: dict[str, dict[str, Any]] = {}
        occurrence_count = 0
        normalized_messages = 0
        recovered_derivative_messages = 0
        recovered_derivative_message_ids: list[str] = []
        invalid_existing_blob_references = 0
        repaired_canonical_blobs = 0
        final_manifest_blob_materializations = 0
        final_manifest_blob_materialization_message_ids: list[str] = []
        records_by_message_id = {
            str(record.get("gmail_message_id") or ""): record
            for record in records
            if record.get("gmail_message_id")
        }

        for record in records:
            message_id = str(record.get("gmail_message_id") or "")
            thread_id = str(record.get("gmail_thread_id") or "")
            raw_info = record.get("raw_message") or {}
            raw_uri = raw_info.get("uri") if isinstance(raw_info, dict) else None
            if not message_id or not isinstance(raw_uri, str):
                raise ProviderError("Gmail archive metadata is incomplete for attachment extraction")
            try:
                raw_path = resolve_asset_uri(raw_uri, self.roots)
            except (AssetURIError, WorkspaceConfigError) as exc:
                raise ProviderError(f"Gmail archive metadata has invalid raw URI: {exc}") from exc
            if raw_path is None or not raw_path.is_file():
                raise ProviderError(f"Gmail archived raw message is missing for {message_id}")
            raw_bytes = raw_path.read_bytes()
            actual_raw_hash = self._sha256(raw_bytes)
            if raw_info.get("sha256") != actual_raw_hash:
                raise ProviderError(
                    f"Gmail archive integrity conflict for message {message_id}: canonical hash differs"
                )

            existing_attachments = record.get("attachments")
            completed = record.get("attachment_extraction") == "completed" and isinstance(
                existing_attachments, list
            )
            reusable_by_digest: dict[str, str] = {}
            invalid_references: list[dict[str, Any]] = []

            if completed:
                for attachment in existing_attachments:
                    if not isinstance(attachment, dict):
                        invalid_references.append({"reason": "invalid_metadata"})
                        continue
                    digest = str(attachment.get("sha256") or "")
                    blob_uri = attachment.get("blob_uri")
                    reference = {"sha256": digest or None, "blob_uri": blob_uri}
                    if len(digest) != 64 or not isinstance(blob_uri, str):
                        reference["reason"] = "incomplete_metadata"
                        invalid_references.append(reference)
                        continue
                    try:
                        verified = resolve_verified_asset(
                            blob_uri,
                            self.roots,
                            expected_sha256=digest,
                            require_configured=True,
                        )
                    except AssetResolutionError as exc:
                        reason_map = {
                            "missing": "blob_missing",
                            "workspace_unconfigured": "blob_missing",
                            "not_a_file": "blob_missing",
                            "hash_mismatch": "blob_hash_mismatch",
                            "size_mismatch": "blob_hash_mismatch",
                            "invalid_hash": "blob_hash_mismatch",
                            "ambiguous_match": "blob_ambiguous",
                            "unsafe_path": "invalid_blob_uri",
                        }
                        reference["reason"] = reason_map.get(exc.reason, "invalid_blob_uri")
                        invalid_references.append(reference)
                        continue
                    except (AssetURIError, WorkspaceConfigError):
                        reference["reason"] = "invalid_blob_uri"
                        invalid_references.append(reference)
                        continue
                    if verified is None:
                        reference["reason"] = "blob_missing"
                        invalid_references.append(reference)
                        continue
                    reusable_by_digest.setdefault(digest, blob_uri)

                if not invalid_references:
                    for attachment in existing_attachments:
                        digest = str(attachment.get("sha256") or "")
                        blob_uri = str(attachment.get("blob_uri"))
                        occurrence = {
                            key: attachment.get(key)
                            for key in (
                                "gmail_message_id", "gmail_thread_id", "mime_part_path",
                                "original_filename", "suggested_filename", "content_type",
                                "content_disposition", "content_id", "size_bytes",
                            )
                        }
                        occurrence["gmail_message_id"] = occurrence.get("gmail_message_id") or message_id
                        occurrence["gmail_thread_id"] = occurrence.get("gmail_thread_id") or thread_id
                        occurrence_count += 1
                        item = unique.setdefault(
                            digest,
                            {
                                "sha256": digest,
                                "size_bytes": attachment.get("size_bytes"),
                                "blob_uri": blob_uri,
                                "media_types": [],
                                "filenames": [],
                                "occurrences": [],
                            },
                        )
                        content_type = str(attachment.get("content_type") or "application/octet-stream")
                        if content_type not in item["media_types"]:
                            item["media_types"].append(content_type)
                        filename = attachment.get("original_filename")
                        if filename and str(filename) not in item["filenames"]:
                            item["filenames"].append(str(filename))
                        item["occurrences"].append(occurrence)
                    normalized_messages += 1
                    continue

                recovered_derivative_messages += 1
                recovered_derivative_message_ids.append(message_id)
                invalid_existing_blob_references += len(invalid_references)

            parsed = BytesParser(policy=policy.default).parsebytes(raw_bytes)
            message_attachments: list[dict[str, Any]] = []
            for part_path, part in _attachment_candidates(parsed):
                payload = _attachment_payload(part)
                digest = self._sha256(payload)
                blob_uri = reusable_by_digest.get(digest)
                if blob_uri is None:
                    blob_rel = self._canonical_blob_rel(
                        digest,
                        content_type=part.get_content_type(),
                        original_filename=part.get_filename(),
                    )
                    candidate_uri = self._relative_uri(blob_rel)
                    existing_verified = None
                    try:
                        existing_verified = resolve_verified_asset(
                            candidate_uri,
                            self.roots,
                            expected_sha256=digest,
                            require_configured=True,
                        )
                    except AssetResolutionError as exc:
                        if exc.reason in {"ambiguous_match", "unsafe_path"}:
                            raise ProviderError(
                                f"Gmail attachment derivative conflict for SHA-256 {digest}: {exc}"
                            ) from exc
                        if exc.reason == "not_a_file":
                            raise ProviderError(
                                f"Gmail attachment derivative path is not a file for SHA-256 {digest}"
                            ) from exc
                    if existing_verified is not None:
                        existing_rel = existing_verified.resolved_path.relative_to(
                            self.base_path.resolve(strict=False)
                        ).as_posix()
                        blob_uri = self._relative_uri(existing_rel)
                    else:
                        blob_path = self.base_path / blob_rel
                        if blob_path.exists():
                            if not blob_path.is_file():
                                raise ProviderError(
                                    f"Gmail attachment derivative path is not a file for SHA-256 {digest}"
                                )
                            if self._sha256(blob_path.read_bytes()) != digest:
                                self._replace_derivative(blob_path, payload)
                                repaired_canonical_blobs += 1
                        else:
                            self._atomic_write(blob_path, payload)
                        blob_uri = candidate_uri

                occurrence = {
                    "gmail_message_id": message_id,
                    "gmail_thread_id": thread_id,
                    "mime_part_path": part_path or "1",
                    "original_filename": part.get_filename(),
                    "suggested_filename": _suggested_filename(part, part_path),
                    "content_type": part.get_content_type(),
                    "content_disposition": part.get_content_disposition(),
                    "content_id": _header_text(part, "Content-ID"),
                    "size_bytes": len(payload),
                }
                occurrence_count += 1
                item = unique.setdefault(
                    digest,
                    {
                        "sha256": digest,
                        "size_bytes": len(payload),
                        "blob_uri": blob_uri,
                        "media_types": [],
                        "filenames": [],
                        "occurrences": [],
                    },
                )
                content_type = str(part.get_content_type() or "application/octet-stream")
                if content_type not in item["media_types"]:
                    item["media_types"].append(content_type)
                filename = part.get_filename()
                if filename and str(filename) not in item["filenames"]:
                    item["filenames"].append(str(filename))
                item["occurrences"].append(occurrence)
                message_attachments.append(
                    {
                        "sha256": digest,
                        "blob_uri": blob_uri,
                        **occurrence,
                    }
                )

            record["attachments"] = message_attachments
            record["attachment_extraction"] = "completed"
            if invalid_references:
                record["attachment_derivative_recovery"] = {
                    "status": "rebuilt_from_verified_raw_message",
                    "invalid_reference_count": len(invalid_references),
                    "invalid_references": invalid_references,
                }
            normalized = record.get("normalized_message")
            if isinstance(normalized, dict):
                mime = normalized.get("mime")
                if isinstance(mime, dict):
                    mime["attachment_extraction"] = "completed"
                    mime["extracted_attachment_occurrence_count"] = len(message_attachments)
            metadata_path = self.base_path / f"metadata/{message_id}.yml"
            self._replace_derivative(
                metadata_path,
                yaml.safe_dump(record, sort_keys=False, allow_unicode=True).encode("utf-8"),
            )
            normalized_messages += 1

        # Final-manifest invariant: every selected blob URI must resolve and verify.
        # This catches stale canonical selections that can emerge when one digest has
        # occurrences across both historical member archives and the shared archive.
        for digest, item in sorted(unique.items()):
            blob_uri = item.get("blob_uri")
            blob_ok = False
            if isinstance(blob_uri, str):
                try:
                    verified = resolve_verified_asset(
                        blob_uri,
                        self.roots,
                        expected_sha256=digest,
                        require_configured=True,
                    )
                    blob_ok = verified is not None
                except (AssetURIError, WorkspaceConfigError):
                    blob_ok = False
            if blob_ok:
                continue

            canonical_uri, size_bytes, recovered_from_message_id = (
                self._materialize_manifest_blob_from_occurrences(
                    digest=digest,
                    occurrences=list(item.get("occurrences") or []),
                    records_by_message_id=records_by_message_id,
                )
            )
            item["blob_uri"] = canonical_uri
            item["size_bytes"] = size_bytes
            final_manifest_blob_materializations += 1
            final_manifest_blob_materialization_message_ids.append(recovered_from_message_id)

            # Normalize all metadata references for this digest to the newly verified
            # canonical derivative so a later extraction does not rediscover the same
            # stale selection. Raw-message provenance remains unchanged.
            for message_record in records:
                message_attachments = message_record.get("attachments")
                if not isinstance(message_attachments, list):
                    continue
                changed = False
                for attachment in message_attachments:
                    if not isinstance(attachment, dict):
                        continue
                    if str(attachment.get("sha256") or "") != digest:
                        continue
                    if attachment.get("blob_uri") != canonical_uri:
                        attachment["blob_uri"] = canonical_uri
                        changed = True
                if not changed:
                    continue
                message_id = str(message_record.get("gmail_message_id") or "")
                if not message_id:
                    raise ProviderError(
                        f"Gmail archive metadata is incomplete while normalizing attachment {digest}"
                    )
                metadata_path = self.base_path / f"metadata/{message_id}.yml"
                self._replace_derivative(
                    metadata_path,
                    yaml.safe_dump(
                        message_record, sort_keys=False, allow_unicode=True
                    ).encode("utf-8"),
                )

        attachments = []
        for digest, item in sorted(unique.items()):
            item["media_types"] = sorted(item["media_types"])
            item["filenames"] = sorted(item["filenames"])
            item["occurrences"].sort(
                key=lambda occurrence: (
                    str(occurrence.get("gmail_message_id") or ""),
                    str(occurrence.get("mime_part_path") or ""),
                )
            )
            attachments.append(item)

        manifest = {
            "record_type": "gmail_attachment_manifest",
            "provider": "gmail",
            "source_set": self.source_set,
            "project_ids": self.project_ids,
            "message_count": normalized_messages,
            "attachment_occurrence_count": occurrence_count,
            "unique_attachment_count": len(attachments),
            "duplicate_occurrence_count": max(0, occurrence_count - len(attachments)),
            "recovered_derivative_message_count": recovered_derivative_messages,
            "recovered_derivative_message_ids": recovered_derivative_message_ids,
            "invalid_existing_blob_reference_count": invalid_existing_blob_references,
            "repaired_canonical_blob_count": repaired_canonical_blobs,
            "final_manifest_blob_materialization_count": final_manifest_blob_materializations,
            "final_manifest_blob_materialization_message_ids": sorted(
                set(final_manifest_blob_materialization_message_ids)
            ),
            "attachments": attachments,
        }
        manifest_rel = "manifests/attachments.yml"
        self._replace_derivative(
            self.base_path / manifest_rel,
            yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True).encode("utf-8"),
        )
        # Message/thread manifests pick up updated derivative metadata separately;
        # keep their generation deterministic after attachment metadata changes.
        corpus = self.write_corpus_manifests()
        return {
            "attachment_manifest_uri": self._relative_uri(manifest_rel),
            "attachment_occurrence_count": occurrence_count,
            "unique_attachment_count": len(attachments),
            "duplicate_attachment_occurrence_count": max(0, occurrence_count - len(attachments)),
            "recovered_attachment_derivative_message_count": recovered_derivative_messages,
            "recovered_attachment_derivative_message_ids": recovered_derivative_message_ids,
            "invalid_existing_attachment_blob_reference_count": invalid_existing_blob_references,
            "repaired_canonical_attachment_blob_count": repaired_canonical_blobs,
            "final_manifest_blob_materialization_count": final_manifest_blob_materializations,
            "final_manifest_blob_materialization_message_ids": sorted(
                set(final_manifest_blob_materialization_message_ids)
            ),
            "message_count": normalized_messages,
            **corpus,
        }

    @staticmethod
    def _source_document_hash_index(catalog_root: Path) -> dict[str, list[dict[str, Any]]]:
        """Index canonical source-document catalog records by SHA-256 without resolving assets."""
        if not catalog_root.exists() or not catalog_root.is_dir():
            raise ProviderError(f"Source-document catalog directory does not exist: {catalog_root}")
        index: dict[str, list[dict[str, Any]]] = {}
        for record_path in sorted(catalog_root.glob("*.yml")):
            try:
                record = yaml.safe_load(record_path.read_text(encoding="utf-8")) or {}
            except (OSError, yaml.YAMLError) as exc:
                raise ProviderError(f"Unable to read source-document catalog record {record_path}: {exc}") from exc
            if not isinstance(record, dict) or record.get("record_type") != "source_document":
                continue
            location = record.get("asset") if isinstance(record.get("asset"), dict) else record.get("source")
            if not isinstance(location, dict):
                continue
            checksum = location.get("sha256")
            if not isinstance(checksum, str) or len(checksum) != 64:
                continue
            facts = record.get("facts") if isinstance(record.get("facts"), dict) else {}
            privacy = record.get("privacy") if isinstance(record.get("privacy"), dict) else {}
            source_location: dict[str, Any] = {}
            if isinstance(location.get("uri"), str):
                source_location["uri"] = location["uri"]
            elif isinstance(location.get("path"), str):
                source_location["path"] = location["path"]
            match = {
                "source_document_id": record.get("id"),
                "title": record.get("title"),
                "status": record.get("status"),
                "confidence": record.get("confidence"),
                "document_type": facts.get("document_type") if isinstance(facts, dict) else None,
                "document_date": facts.get("document_date") if isinstance(facts, dict) else None,
                "publication_ids": facts.get("publication_ids", []) if isinstance(facts, dict) else [],
                "sensitivity": privacy.get("sensitivity") if isinstance(privacy, dict) else None,
                "catalog_record": record_path.name,
                "source": source_location,
            }
            index.setdefault(checksum.lower(), []).append(match)
        for matches in index.values():
            matches.sort(key=lambda item: str(item.get("source_document_id") or ""))
        return index

    def reconcile_attachments(self, catalog_root: Path) -> dict[str, Any]:
        """Match extracted Gmail attachment hashes to canonical source-document hashes exactly.

        Attachment manifests are derivatives of verified raw ``.eml`` evidence. If the
        manifest points at a missing, invalid, or hash-mismatched derivative blob, run
        the normal attachment extraction/recovery pass once and reload the manifest
        before matching source documents. Raw-message integrity remains fail-closed.
        """
        manifest_path = self.base_path / "manifests/attachments.yml"

        def load_manifest() -> tuple[dict[str, Any], list[dict[str, Any]]]:
            if not manifest_path.exists():
                raise ProviderError(
                    "Gmail attachment manifest is missing; run gmail-extract-attachments before reconciliation"
                )
            loaded = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
            if not isinstance(loaded, dict) or loaded.get("record_type") != "gmail_attachment_manifest":
                raise ProviderError(f"Invalid Gmail attachment manifest: {manifest_path}")
            loaded_attachments = loaded.get("attachments")
            if not isinstance(loaded_attachments, list):
                raise ProviderError(f"Gmail attachment manifest has no attachment list: {manifest_path}")
            for entry in loaded_attachments:
                if not isinstance(entry, dict):
                    raise ProviderError("Gmail attachment manifest contains a non-mapping attachment entry")
            return loaded, loaded_attachments

        def derivative_issue(item: dict[str, Any]) -> str | None:
            checksum = item.get("sha256")
            blob_uri = item.get("blob_uri")
            if not isinstance(checksum, str) or len(checksum) != 64 or not isinstance(blob_uri, str):
                return "incomplete_attachment_identity"
            try:
                verified = resolve_verified_asset(
                    blob_uri,
                    self.roots,
                    expected_sha256=checksum,
                    require_configured=True,
                )
            except AssetResolutionError as exc:
                reason_map = {
                    "missing": "blob_missing",
                    "workspace_unconfigured": "blob_missing",
                    "not_a_file": "blob_missing",
                    "hash_mismatch": "blob_hash_mismatch",
                    "size_mismatch": "blob_hash_mismatch",
                    "invalid_hash": "blob_hash_mismatch",
                    "ambiguous_match": "blob_ambiguous",
                    "unsafe_path": "invalid_blob_uri",
                }
                return reason_map.get(exc.reason, "invalid_blob_uri")
            except (AssetURIError, WorkspaceConfigError):
                return "invalid_blob_uri"
            if verified is None:
                return "blob_missing"
            return None

        manifest, attachments = load_manifest()
        stale_derivatives: list[dict[str, Any]] = []
        for item in attachments:
            issue = derivative_issue(item)
            if issue is not None:
                stale_derivatives.append(
                    {
                        "sha256": item.get("sha256"),
                        "blob_uri": item.get("blob_uri"),
                        "reason": issue,
                    }
                )
        derivative_recovery: dict[str, Any] | None = None
        if stale_derivatives:
            # Reuse the canonical Phase 6 recovery path. It verifies immutable raw
            # message hashes before reconstructing any attachment derivative.
            derivative_recovery = self.extract_attachments()
            manifest, attachments = load_manifest()

        source_index = self._source_document_hash_index(catalog_root)
        reconciled: list[dict[str, Any]] = []
        matched_count = 0
        unmatched_count = 0
        duplicate_catalog_match_count = 0

        for item in attachments:
            if not isinstance(item, dict):
                raise ProviderError("Gmail attachment manifest contains a non-mapping attachment entry")
            checksum = item.get("sha256")
            blob_uri = item.get("blob_uri")
            if not isinstance(checksum, str) or len(checksum) != 64 or not isinstance(blob_uri, str):
                raise ProviderError("Gmail attachment manifest contains incomplete attachment identity")
            try:
                verified = resolve_verified_asset(
                    blob_uri,
                    self.roots,
                    expected_sha256=checksum,
                    require_configured=True,
                )
            except AssetResolutionError as exc:
                suffix = " after derivative recovery" if derivative_recovery is not None else ""
                if exc.reason in {"missing", "workspace_unconfigured", "not_a_file"}:
                    raise ProviderError(
                        f"Gmail attachment blob is missing for SHA-256 {checksum}{suffix}; blob URI {blob_uri}"
                    ) from exc
                if exc.reason in {"hash_mismatch", "size_mismatch", "invalid_hash"}:
                    raise ProviderError(
                        f"Gmail attachment integrity conflict for SHA-256 {checksum}{suffix}; blob URI {blob_uri}"
                    ) from exc
                raise ProviderError(
                    f"Gmail attachment resolution error for SHA-256 {checksum}{suffix}: {exc}"
                ) from exc
            except (AssetURIError, WorkspaceConfigError) as exc:
                raise ProviderError(f"Gmail attachment manifest has invalid blob URI: {exc}") from exc
            if verified is None:
                suffix = " after derivative recovery" if derivative_recovery is not None else ""
                raise ProviderError(
                    f"Gmail attachment blob is missing for SHA-256 {checksum}{suffix}; blob URI {blob_uri}"
                )

            matches = source_index.get(checksum.lower(), [])
            if matches:
                status = "exact_source_match"
                action = "use_existing_source"
                matched_count += 1
                if len(matches) > 1:
                    duplicate_catalog_match_count += 1
            else:
                status = "unmatched"
                action = "review_for_source_intake"
                unmatched_count += 1

            reconciled.append(
                {
                    "sha256": checksum,
                    "blob_uri": blob_uri,
                    "size_bytes": item.get("size_bytes"),
                    "filenames": item.get("filenames", []),
                    "occurrence_count": len(item.get("occurrences", [])) if isinstance(item.get("occurrences"), list) else 0,
                    "reconciliation_status": status,
                    "recommended_action": action,
                    "exact_source_matches": matches,
                    "notes": [
                        "Match status is based only on exact SHA-256 equality.",
                        "No source-document record was created, modified, or promoted by reconciliation.",
                    ],
                }
            )

        output = {
            "record_type": "gmail_attachment_source_reconciliation",
            "provider": "gmail",
            "source_set": self.source_set,
            "project_ids": self.project_ids,
            "attachment_manifest_uri": self._relative_uri("manifests/attachments.yml"),
            "unique_attachment_count": len(reconciled),
            "exact_source_match_count": matched_count,
            "unmatched_attachment_count": unmatched_count,
            "multiple_source_record_match_count": duplicate_catalog_match_count,
            "matching_rule": "sha256_exact",
            "derivative_recovery_triggered": derivative_recovery is not None,
            "stale_derivative_reference_count": len(stale_derivatives),
            "stale_derivative_references": stale_derivatives,
            "derivative_recovery": derivative_recovery,
            "attachments": reconciled,
        }
        output_rel = "manifests/source-reconciliation.yml"
        self._replace_derivative(
            self.base_path / output_rel,
            yaml.safe_dump(output, sort_keys=False, allow_unicode=True).encode("utf-8"),
        )
        return {
            "source_reconciliation_uri": self._relative_uri(output_rel),
            "unique_attachment_count": len(reconciled),
            "exact_source_match_count": matched_count,
            "unmatched_attachment_count": unmatched_count,
            "multiple_source_record_match_count": duplicate_catalog_match_count,
            "derivative_recovery_triggered": derivative_recovery is not None,
            "stale_derivative_reference_count": len(stale_derivatives),
            "recovered_attachment_derivative_message_count": (
                int(derivative_recovery.get("recovered_attachment_derivative_message_count") or 0)
                if derivative_recovery is not None
                else 0
            ),
            "invalid_existing_attachment_blob_reference_count": (
                int(derivative_recovery.get("invalid_existing_attachment_blob_reference_count") or 0)
                if derivative_recovery is not None
                else 0
            ),
            "repaired_canonical_attachment_blob_count": (
                int(derivative_recovery.get("repaired_canonical_attachment_blob_count") or 0)
                if derivative_recovery is not None
                else 0
            ),
            "final_manifest_blob_materialization_count": (
                int(derivative_recovery.get("final_manifest_blob_materialization_count") or 0)
                if derivative_recovery is not None
                else 0
            ),
            "final_manifest_blob_materialization_message_ids": (
                list(derivative_recovery.get("final_manifest_blob_materialization_message_ids") or [])
                if derivative_recovery is not None
                else []
            ),
        }

    @staticmethod
    def _canonicalize_selector_for_compatibility(selector: dict[str, Any]) -> dict[str, Any]:
        """Normalize known shell-escaping artifacts without broadening Gmail semantics.

        Earlier Makefile examples encouraged operators to quote Gmail queries that
        contained ``\\:``.  In POSIX shells the backslash before ``:`` is not
        required, but it was preserved into Phase 8 sync state.  Gmail accepted
        both spellings.  Treat only this historical operator-colon escape as
        equivalent so durable Phase 9 definitions can use normal Gmail syntax.
        """
        canonical: dict[str, Any] = {}
        for key, value in selector.items():
            if key == "query" and isinstance(value, str):
                canonical[key] = value.replace("\\:", ":")
            elif isinstance(value, list):
                canonical[key] = list(value)
            else:
                canonical[key] = value
        return canonical

    @staticmethod
    def _selector_fingerprint(
        selector: dict[str, Any],
        *,
        thread_mode: str,
        include_spam_trash: bool,
    ) -> str:
        canonical = json.dumps(
            {
                "selector": selector,
                "thread_mode": thread_mode,
                "include_spam_trash": bool(include_spam_trash),
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def archived_message_ids(self) -> set[str]:
        return {
            str(record.get("gmail_message_id"))
            for record in self._metadata_records()
            if record.get("gmail_message_id")
        }

    def load_sync_state(self) -> dict[str, Any] | None:
        path = self.base_path / "sync/gmail-state.yml"
        if not path.exists():
            return None
        state = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(state, dict) or state.get("record_type") != "gmail_sync_state":
            raise ProviderError(f"Invalid Gmail sync state: {path}")
        return state

    def validate_sync_state(
        self,
        state: dict[str, Any],
        *,
        selector: dict[str, Any],
        thread_mode: str,
        include_spam_trash: bool,
    ) -> None:
        expected = self._selector_fingerprint(
            selector,
            thread_mode=thread_mode,
            include_spam_trash=include_spam_trash,
        )
        actual = str(state.get("selector_fingerprint") or "")
        if actual == expected:
            return

        # Phase 8 state may contain a historical shell-escaping artifact such as
        # ``to\:example.org`` while the durable Phase 9 definition correctly uses
        # ``to:example.org``. Gmail treats these spellings equivalently. Accept only
        # that narrow compatibility case; the next successful sync rewrites state
        # with the durable selector and current fingerprint.
        state_selector = state.get("selector")
        if isinstance(state_selector, dict):
            state_thread_mode = str(state.get("thread_mode") or "matched_messages_only")
            state_include_spam_trash = bool(state.get("include_spam_trash", False))
            if (
                self._canonicalize_selector_for_compatibility(state_selector)
                == self._canonicalize_selector_for_compatibility(selector)
                and state_thread_mode == thread_mode
                and state_include_spam_trash == bool(include_spam_trash)
            ):
                return

        raise ProviderError(
            "Gmail sync selector differs from the selector recorded for this source set. "
            "Use a new source_set/archive path for a materially different selector."
        )

    def write_sync_state(
        self,
        *,
        selector: dict[str, Any],
        thread_mode: str,
        include_spam_trash: bool,
        history_id: str,
        sync_mode: str,
    ) -> str:
        history_id = str(history_id or "").strip()
        if not history_id:
            raise ProviderError("Gmail sync state requires a history_id")
        rel = "sync/gmail-state.yml"
        state = {
            "record_type": "gmail_sync_state",
            "provider": "gmail",
            "source_set": self.source_set,
            "project_ids": self.project_ids,
            "selector": selector,
            "selector_fingerprint": self._selector_fingerprint(
                selector,
                thread_mode=thread_mode,
                include_spam_trash=include_spam_trash,
            ),
            "thread_mode": thread_mode,
            "include_spam_trash": bool(include_spam_trash),
            "last_history_id": history_id,
            "last_sync_mode": sync_mode,
            "updated_at": self.now_factory().astimezone(timezone.utc).isoformat(),
            "notes": [
                "History IDs are Gmail mailbox cursors and are not message IDs.",
                "Archived .eml files remain immutable; synchronization never deletes historical archive content.",
            ],
        }
        self._replace_derivative(
            self.base_path / rel,
            yaml.safe_dump(state, sort_keys=False, allow_unicode=True).encode("utf-8"),
        )
        return self._relative_uri(rel)

    def write_sync_receipt(
        self,
        *,
        selector: dict[str, Any],
        thread_mode: str,
        sync_mode: str,
        start_history_id: str | None,
        end_history_id: str,
        changed_message_ids: list[str],
        deleted_message_ids: list[str],
        selected_message_count: int,
        archived: list[ArchivedMessage],
        history_pages: int,
    ) -> str:
        stamp = self.now_factory().astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        rel = f"manifests/sync-{stamp}.yml"
        path = self.base_path / rel
        suffix = 1
        while path.exists():
            rel = f"manifests/sync-{stamp}-{suffix}.yml"
            path = self.base_path / rel
            suffix += 1
        receipt = {
            "record_type": "gmail_sync_receipt",
            "provider": "gmail",
            "source_set": self.source_set,
            "project_ids": self.project_ids,
            "synced_at": self.now_factory().astimezone(timezone.utc).isoformat(),
            "sync_mode": sync_mode,
            "selector": selector,
            "thread_mode": thread_mode,
            "start_history_id": start_history_id,
            "end_history_id": end_history_id,
            "history_pages": history_pages,
            "changed_message_count": len(changed_message_ids),
            "deleted_message_count": len(deleted_message_ids),
            "selected_message_count": selected_message_count,
            "archived_message_count": len(archived),
            "created_message_count": sum(1 for item in archived if item.disposition == "created"),
            "already_archived_message_count": sum(
                1 for item in archived if item.disposition == "already_archived"
            ),
            "changed_message_ids": changed_message_ids,
            "deleted_message_ids": deleted_message_ids,
            "messages": [item.as_manifest_entry() for item in archived],
            "notes": [
                "Deleted or no-longer-matching Gmail messages are not removed from the immutable BookWorks archive.",
                "A bounded rescan re-evaluates only the original recorded source selector.",
            ],
        }
        self._atomic_write(
            path, yaml.safe_dump(receipt, sort_keys=False, allow_unicode=True).encode("utf-8")
        )
        return self._relative_uri(rel)

    def write_acquisition_receipt(
        self,
        *,
        selector: dict[str, Any],
        thread_mode: str,
        selected_count: int,
        archived: list[ArchivedMessage],
    ) -> str:
        stamp = self.now_factory().astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        receipt_rel = f"manifests/acquisition-{stamp}.yml"
        receipt_path = self.base_path / receipt_rel
        suffix = 1
        while receipt_path.exists():
            receipt_rel = f"manifests/acquisition-{stamp}-{suffix}.yml"
            receipt_path = self.base_path / receipt_rel
            suffix += 1
        receipt = {
            "record_type": "gmail_acquisition_receipt",
            "provider": "gmail",
            "source_set": self.source_set,
            "project_ids": self.project_ids,
            "acquired_at": self.now_factory().astimezone(timezone.utc).isoformat(),
            "selector": selector,
            "thread_mode": thread_mode,
            "selected_message_count": selected_count,
            "archived_message_count": len(archived),
            "created_message_count": sum(1 for item in archived if item.disposition == "created"),
            "already_archived_message_count": sum(
                1 for item in archived if item.disposition == "already_archived"
            ),
            "adopted_existing_message_count": sum(
                1 for item in archived if item.disposition == "adopted_existing"
            ),
            "messages": [item.as_manifest_entry() for item in archived],
            "notes": [
                "Raw .eml files are immutable canonical acquisitions.",
                "Normalized message/thread metadata is derivative of the immutable raw .eml.",
                "Attachments may be separately extracted from canonical MIME into SHA-256-addressed blobs in Phase 6.",
            ],
        }
        self._atomic_write(
            receipt_path,
            yaml.safe_dump(receipt, sort_keys=False, allow_unicode=True).encode("utf-8"),
        )
        return self._relative_uri(receipt_rel)
