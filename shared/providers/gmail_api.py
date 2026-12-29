#!/usr/bin/env python3
from __future__ import annotations

import sys
import base64
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .base import ProviderError, ProviderSchemaError


class GmailHistoryExpiredError(ProviderError):
    """Saved Gmail history cursor is no longer valid and requires bounded rescan."""

from .gmail_auth import GmailAuthError, credential_paths, load_credentials, validate_private_paths

try:
    from shared.scripts.asset_workspaces import load_asset_roots
except ImportError:  # acquisition_queue.py imports providers with shared/ on sys.path
    from scripts.asset_workspaces import load_asset_roots  # type: ignore


GMAIL_API_ROOT = "https://gmail.googleapis.com/gmail/v1"
ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

REPO_ROOT = collection_root()


@dataclass(frozen=True)
class GmailSelection:
    messages: tuple[tuple[str, str], ...]
    list_pages: int
    selector_sources: tuple[str, ...]

    @property
    def message_ids(self) -> tuple[str, ...]:
        return tuple(message_id for message_id, _ in self.messages)

    @property
    def thread_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(thread_id for _, thread_id in self.messages if thread_id))


@dataclass(frozen=True)
class GmailPreview:
    matched_message_count: int
    matched_thread_count: int
    list_pages: int
    sample_message_ids: tuple[str, ...]
    sample_thread_ids: tuple[str, ...]
    selector_sources: tuple[str, ...]

    def as_metadata(self) -> dict[str, Any]:
        return {
            "matched_message_count": self.matched_message_count,
            "matched_thread_count": self.matched_thread_count,
            "list_pages": self.list_pages,
            "sample_message_ids": list(self.sample_message_ids),
            "sample_thread_ids": list(self.sample_thread_ids),
            "selector_sources": list(self.selector_sources),
        }




@dataclass(frozen=True)
class GmailHistoryDelta:
    start_history_id: str
    end_history_id: str
    pages: int
    changed_message_ids: tuple[str, ...]
    added_message_ids: tuple[str, ...]
    deleted_message_ids: tuple[str, ...]
    labels_added_message_ids: tuple[str, ...]
    labels_removed_message_ids: tuple[str, ...]

    @property
    def has_changes(self) -> bool:
        return bool(self.changed_message_ids)

    def as_metadata(self) -> dict[str, Any]:
        return {
            "start_history_id": self.start_history_id,
            "end_history_id": self.end_history_id,
            "history_pages": self.pages,
            "changed_message_count": len(self.changed_message_ids),
            "added_message_count": len(self.added_message_ids),
            "deleted_message_count": len(self.deleted_message_ids),
            "labels_added_message_count": len(self.labels_added_message_ids),
            "labels_removed_message_count": len(self.labels_removed_message_ids),
        }


@dataclass(frozen=True)
class GmailRawMessage:
    message_id: str
    thread_id: str
    label_ids: tuple[str, ...]
    history_id: str | None
    internal_date: str | None
    size_estimate: int | None
    raw_bytes: bytes


class GmailApiClient:
    """Minimal read-only Gmail REST client for bounded selection and raw archival."""

    def __init__(self, session: Any, *, user_id: str = "me", timeout: float = 30.0) -> None:
        self.session = session
        self.user_id = user_id
        self.timeout = timeout

    @classmethod
    def from_local_credentials(cls) -> "GmailApiClient":
        try:
            paths = credential_paths()
            validate_private_paths(
                paths,
                repo_root=REPO_ROOT,
                asset_roots=load_asset_roots().values(),
            )
            credentials = load_credentials(paths)
            try:
                from google.auth.transport.requests import AuthorizedSession
            except ImportError as exc:
                raise GmailAuthError(
                    "Gmail OAuth dependencies are not installed. Run 'make update-deps' and retry."
                ) from exc
            return cls(AuthorizedSession(credentials))
        except GmailAuthError as exc:
            raise ProviderError(str(exc)) from exc

    def _get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        history_cursor: bool = False,
    ) -> dict[str, Any]:
        url = f"{GMAIL_API_ROOT}/{path.lstrip('/')}"
        try:
            response = self.session.get(url, params=params or {}, timeout=self.timeout)
        except Exception as exc:
            raise ProviderError(f"Gmail API request failed: {exc}", retryable=True) from exc
        status = int(getattr(response, "status_code", 0) or 0)
        if status < 200 or status >= 300:
            retryable = status == 429 or status >= 500
            detail = ""
            try:
                payload = response.json()
                detail = str(((payload.get("error") or {}).get("message")) or "").strip()
            except Exception:
                detail = str(getattr(response, "text", "") or "").strip()
            suffix = f": {detail}" if detail else ""
            if status == 404 and history_cursor:
                raise GmailHistoryExpiredError(
                    f"Gmail history cursor is invalid or expired{suffix}", retryable=False
                )
            raise ProviderError(f"Gmail API returned HTTP {status} for {path}{suffix}", retryable=retryable)
        try:
            payload = response.json()
        except Exception as exc:
            raise ProviderError("Gmail API returned an invalid JSON response", retryable=True) from exc
        if not isinstance(payload, dict):
            raise ProviderError("Gmail API returned a non-object JSON response", retryable=True)
        return payload

    def get_profile_history_id(self) -> str:
        payload = self._get_json(
            f"users/{quote(self.user_id, safe='')}/profile",
            params={"fields": "historyId"},
        )
        history_id = str(payload.get("historyId") or "").strip()
        if not history_id:
            raise ProviderError("Gmail profile returned no historyId")
        return history_id

    @staticmethod
    def _page_items(payload: dict[str, Any], key: str, known: set[str]) -> list[dict[str, Any]]:
        """Return a list page's items; an omitted list is valid only in an otherwise familiar page."""
        if key not in payload:
            unknown = sorted(set(payload) - known)
            if unknown:
                raise ProviderSchemaError(f"Gmail response has no {key} list but unfamiliar field(s): {', '.join(unknown)}")
            return []
        items = payload[key]
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise ProviderSchemaError(f"Gmail response {key} is not a list of objects")
        return items

    @staticmethod
    def _history_message_ids(record: dict[str, Any], key: str) -> list[str]:
        values: list[str] = []
        for item in record.get(key) or []:
            if not isinstance(item, dict):
                continue
            message = item.get("message") if isinstance(item.get("message"), dict) else item
            message_id = str(message.get("id") or "").strip() if isinstance(message, dict) else ""
            if message_id:
                values.append(message_id)
        return values

    def list_history(self, start_history_id: str) -> GmailHistoryDelta:
        start_history_id = str(start_history_id or "").strip()
        if not start_history_id:
            raise ProviderError("Gmail history synchronization requires start_history_id")

        changed: list[str] = []
        added: list[str] = []
        deleted: list[str] = []
        labels_added: list[str] = []
        labels_removed: list[str] = []
        page_token: str | None = None
        pages = 0
        end_history_id = start_history_id

        while True:
            params: dict[str, Any] = {
                "startHistoryId": start_history_id,
                "maxResults": 500,
            }
            if page_token:
                params["pageToken"] = page_token
            payload = self._get_json(
                f"users/{quote(self.user_id, safe='')}/history",
                params=params,
                history_cursor=True,
            )
            pages += 1
            if payload.get("historyId") is None:
                raise ProviderSchemaError("Gmail history response lacks historyId")
            end_history_id = str(payload["historyId"])
            for record in self._page_items(payload, "history", {"historyId", "nextPageToken"}):
                generic = []
                for item in record.get("messages") or []:
                    if isinstance(item, dict) and item.get("id"):
                        generic.append(str(item["id"]))
                record_added = self._history_message_ids(record, "messagesAdded")
                record_deleted = self._history_message_ids(record, "messagesDeleted")
                record_labels_added = self._history_message_ids(record, "labelsAdded")
                record_labels_removed = self._history_message_ids(record, "labelsRemoved")
                changed.extend(generic)
                changed.extend(record_added)
                changed.extend(record_deleted)
                changed.extend(record_labels_added)
                changed.extend(record_labels_removed)
                added.extend(record_added)
                deleted.extend(record_deleted)
                labels_added.extend(record_labels_added)
                labels_removed.extend(record_labels_removed)
            page_token = str(payload.get("nextPageToken") or "") or None
            if not page_token:
                break

        dedupe = lambda values: tuple(dict.fromkeys(values))
        return GmailHistoryDelta(
            start_history_id=start_history_id,
            end_history_id=end_history_id,
            pages=pages,
            changed_message_ids=dedupe(changed),
            added_message_ids=dedupe(added),
            deleted_message_ids=dedupe(deleted),
            labels_added_message_ids=dedupe(labels_added),
            labels_removed_message_ids=dedupe(labels_removed),
        )

    def list_messages(
        self,
        *,
        query: str | None = None,
        label_ids: list[str] | None = None,
        include_spam_trash: bool = False,
    ) -> tuple[list[dict[str, str]], int]:
        messages: list[dict[str, str]] = []
        page_token: str | None = None
        pages = 0
        while True:
            params: dict[str, Any] = {
                "maxResults": 500,
                "includeSpamTrash": "true" if include_spam_trash else "false",
            }
            if query:
                params["q"] = query
            if label_ids:
                params["labelIds"] = list(label_ids)
            if page_token:
                params["pageToken"] = page_token
            payload = self._get_json(f"users/{quote(self.user_id, safe='')}/messages", params=params)
            pages += 1
            if "messages" not in payload and "resultSizeEstimate" not in payload:
                raise ProviderSchemaError("Gmail message list has neither messages nor resultSizeEstimate")
            if "messages" not in payload and payload["resultSizeEstimate"] and not messages:
                raise ProviderSchemaError("Gmail message list reports matches but contains no messages")
            for item in self._page_items(payload, "messages", {"resultSizeEstimate", "nextPageToken"}):
                if not item.get("id"):
                    raise ProviderSchemaError("Gmail message list entry lacks an id")
                messages.append({
                    "id": str(item["id"]),
                    "threadId": str(item.get("threadId") or ""),
                })
            page_token = str(payload.get("nextPageToken") or "") or None
            if not page_token:
                break
        return messages, pages

    def get_message_identity(self, message_id: str) -> dict[str, str]:
        payload = self._get_json(
            f"users/{quote(self.user_id, safe='')}/messages/{quote(message_id, safe='')}",
            params={"format": "minimal", "fields": "id,threadId"},
        )
        if not payload.get("id"):
            raise ProviderError(f"Gmail message lookup returned no ID for {message_id}")
        return {"id": str(payload["id"]), "threadId": str(payload.get("threadId") or "")}

    def get_thread_message_identities(self, thread_id: str) -> list[dict[str, str]]:
        payload = self._get_json(
            f"users/{quote(self.user_id, safe='')}/threads/{quote(thread_id, safe='')}",
            params={"format": "minimal", "fields": "id,messages(id,threadId)"},
        )
        messages: list[dict[str, str]] = []
        thread_messages = payload.get("messages")
        if not isinstance(thread_messages, list) or not thread_messages:
            raise ProviderSchemaError("Gmail thread response lacks its messages")
        for item in thread_messages:
            if not isinstance(item, dict) or not item.get("id"):
                raise ProviderSchemaError("Gmail thread message lacks an id")
            messages.append({
                "id": str(item["id"]),
                "threadId": str(item.get("threadId") or thread_id),
            })
        return messages

    def select_messages(
        self,
        selector: dict[str, Any],
        *,
        include_spam_trash: bool = False,
        thread_mode: str = "matched_messages_only",
    ) -> GmailSelection:
        by_id: dict[str, str] = {}
        selector_sources: list[str] = []
        pages = 0

        query = str(selector.get("query") or "").strip() or None
        label_ids = [str(v).strip() for v in selector.get("label_ids") or [] if str(v).strip()]
        if query or label_ids:
            listed, page_count = self.list_messages(
                query=query,
                label_ids=label_ids or None,
                include_spam_trash=include_spam_trash,
            )
            pages += page_count
            selector_sources.extend(
                key for key, present in (("query", bool(query)), ("label_ids", bool(label_ids))) if present
            )
            for item in listed:
                by_id.setdefault(item["id"], item.get("threadId", ""))

        message_ids = [str(v).strip() for v in selector.get("message_ids") or [] if str(v).strip()]
        if message_ids:
            selector_sources.append("message_ids")
            for message_id in message_ids:
                identity = self.get_message_identity(message_id)
                by_id.setdefault(identity["id"], identity.get("threadId", ""))

        explicit_thread_ids = [str(v).strip() for v in selector.get("thread_ids") or [] if str(v).strip()]
        if explicit_thread_ids:
            selector_sources.append("thread_ids")
            for thread_id in explicit_thread_ids:
                for identity in self.get_thread_message_identities(thread_id):
                    by_id.setdefault(identity["id"], identity.get("threadId", thread_id))

        if thread_mode == "complete_matched_threads":
            for thread_id in list(dict.fromkeys(tid for tid in by_id.values() if tid)):
                for identity in self.get_thread_message_identities(thread_id):
                    by_id.setdefault(identity["id"], identity.get("threadId", thread_id))

        return GmailSelection(
            messages=tuple(by_id.items()),
            list_pages=pages,
            selector_sources=tuple(dict.fromkeys(selector_sources)),
        )

    def preview(
        self,
        selector: dict[str, Any],
        *,
        include_spam_trash: bool = False,
        sample_limit: int = 20,
        thread_mode: str = "matched_messages_only",
    ) -> GmailPreview:
        sample_limit = max(0, min(int(sample_limit), 100))
        selection = self.select_messages(
            selector,
            include_spam_trash=include_spam_trash,
            thread_mode=thread_mode,
        )
        return GmailPreview(
            matched_message_count=len(selection.message_ids),
            matched_thread_count=len(selection.thread_ids),
            list_pages=selection.list_pages,
            sample_message_ids=selection.message_ids[:sample_limit],
            sample_thread_ids=selection.thread_ids[:sample_limit],
            selector_sources=selection.selector_sources,
        )

    def get_raw_message(self, message_id: str) -> GmailRawMessage:
        payload = self._get_json(
            f"users/{quote(self.user_id, safe='')}/messages/{quote(message_id, safe='')}",
            params={
                "format": "raw",
                "fields": "id,threadId,labelIds,historyId,internalDate,sizeEstimate,raw",
            },
        )
        returned_id = str(payload.get("id") or "")
        if not returned_id:
            raise ProviderError(f"Gmail raw-message lookup returned no ID for {message_id}")
        encoded = payload.get("raw")
        if not isinstance(encoded, str) or not encoded:
            raise ProviderError(f"Gmail raw-message lookup returned no raw content for {message_id}")
        try:
            padding = "=" * (-len(encoded) % 4)
            raw_bytes = base64.urlsafe_b64decode((encoded + padding).encode("ascii"))
        except Exception as exc:
            raise ProviderError(f"Gmail raw-message content is not valid base64url for {message_id}") from exc
        return GmailRawMessage(
            message_id=returned_id,
            thread_id=str(payload.get("threadId") or ""),
            label_ids=tuple(str(item) for item in payload.get("labelIds") or []),
            history_id=str(payload.get("historyId")) if payload.get("historyId") is not None else None,
            internal_date=str(payload.get("internalDate")) if payload.get("internalDate") is not None else None,
            size_estimate=int(payload["sizeEstimate"]) if payload.get("sizeEstimate") is not None else None,
            raw_bytes=raw_bytes,
        )

