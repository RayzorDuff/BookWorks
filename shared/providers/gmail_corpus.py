from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .base import ProviderError
from .email_source_definitions import load_email_source_definition
from .gmail_api import GmailApiClient
from .gmail_archive import ArchivedMessage, GmailMessageArchive
from .source_corpus_definitions import load_source_corpus_definition

try:
    from shared.scripts.asset_workspaces import load_asset_roots
except ImportError:  # pragma: no cover
    from scripts.asset_workspaces import load_asset_roots  # type: ignore


@dataclass(frozen=True)
class GmailCorpusSelection:
    corpus_id: str
    source_summaries: tuple[dict[str, Any], ...]
    messages: tuple[dict[str, Any], ...]
    union_thread_count: int

    @property
    def union_message_count(self) -> int:
        return len(self.messages)

    @property
    def overlapping_message_count(self) -> int:
        return sum(1 for item in self.messages if len(item.get("source_ids") or []) > 1)

    def as_metadata(self) -> dict[str, Any]:
        return {
            "corpus_id": self.corpus_id,
            "source_count": len(self.source_summaries),
            "sources": list(self.source_summaries),
            "union_message_count": self.union_message_count,
            "union_thread_count": self.union_thread_count,
            "overlapping_message_count": self.overlapping_message_count,
        }


class GmailCorpusCoordinator:
    """Coordinate several logical Gmail sources into one canonical raw-message corpus."""

    def __init__(
        self,
        *,
        client_factory: Callable[[], GmailApiClient] | None = None,
        roots: dict[str, Path] | None = None,
    ) -> None:
        self._client_factory = client_factory or GmailApiClient.from_local_credentials
        self.roots = roots if roots is not None else load_asset_roots()

    @staticmethod
    def _definition_map(corpus: dict[str, Any], definitions: dict[str, dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for source_id in corpus.get("email_source_ids") or []:
            source_id = str(source_id)
            result[source_id] = definitions[source_id] if definitions is not None else load_email_source_definition(source_id)
        return result

    def select(
        self,
        corpus: dict[str, Any],
        *,
        definitions: dict[str, dict[str, Any]] | None = None,
    ) -> GmailCorpusSelection:
        corpus_id = str(corpus.get("id") or "").strip()
        if not corpus_id:
            raise ProviderError("Gmail source corpus requires an id")
        source_ids = [str(item) for item in corpus.get("email_source_ids") or []]
        if not source_ids:
            raise ProviderError("Gmail source corpus requires email_source_ids")
        source_defs = self._definition_map(corpus, definitions)
        client = self._client_factory()
        by_message: dict[str, dict[str, Any]] = {}
        source_summaries: list[dict[str, Any]] = []

        for source_id in source_ids:
            definition = source_defs[source_id]
            selection = client.select_messages(
                dict(definition["selector"]),
                include_spam_trash=bool(definition.get("include_spam_trash", False)),
                thread_mode=str(definition.get("thread_mode") or "matched_messages_only"),
            )
            project_ids = [str(item) for item in definition.get("project_ids") or []]
            source_summaries.append({
                "source_id": source_id,
                "status": definition.get("status"),
                "project_ids": project_ids,
                "thread_mode": definition.get("thread_mode", "matched_messages_only"),
                "message_count": len(selection.message_ids),
                "thread_count": len(selection.thread_ids),
                "list_pages": selection.list_pages,
                "selector_sources": list(selection.selector_sources),
            })
            for message_id, thread_id in selection.messages:
                item = by_message.setdefault(
                    message_id,
                    {
                        "gmail_message_id": message_id,
                        "gmail_thread_id": thread_id,
                        "source_ids": [],
                        "memberships": [],
                    },
                )
                existing_thread = str(item.get("gmail_thread_id") or "")
                if existing_thread and thread_id and existing_thread != thread_id:
                    raise ProviderError(
                        f"Gmail message {message_id} resolved to conflicting thread IDs: "
                        f"{existing_thread} vs {thread_id}"
                    )
                if not existing_thread and thread_id:
                    item["gmail_thread_id"] = thread_id
                if source_id not in item["source_ids"]:
                    item["source_ids"].append(source_id)
                    item["memberships"].append({
                        "email_source_id": source_id,
                        "project_ids": project_ids,
                    })

        messages = sorted(by_message.values(), key=lambda item: str(item["gmail_message_id"]))
        thread_ids = {
            str(item.get("gmail_thread_id") or "")
            for item in messages
            if str(item.get("gmail_thread_id") or "")
        }
        return GmailCorpusSelection(
            corpus_id=corpus_id,
            source_summaries=tuple(source_summaries),
            messages=tuple(messages),
            union_thread_count=len(thread_ids),
        )

    def _archive_for_definition(self, definition: dict[str, Any]) -> GmailMessageArchive:
        archive = definition.get("archive") or {}
        return GmailMessageArchive(
            workspace=str(archive.get("workspace") or ""),
            relative_path=str(archive.get("relative_path") or ""),
            source_set=str(definition.get("source_set") or definition.get("id") or ""),
            project_ids=[str(item) for item in definition.get("project_ids") or []],
            roots=self.roots,
        )

    def _canonical_archive(self, corpus: dict[str, Any]) -> GmailMessageArchive:
        archive = corpus.get("archive")
        if not isinstance(archive, dict):
            raise ProviderError("Gmail source corpus requires archive.workspace and archive.relative_path")
        return GmailMessageArchive(
            workspace=str(archive.get("workspace") or ""),
            relative_path=str(archive.get("relative_path") or ""),
            source_set=str(corpus.get("id") or ""),
            project_ids=[str(item) for item in corpus.get("publication_ids") or []],
            roots=self.roots,
        )

    def _existing_member_records(
        self,
        corpus: dict[str, Any],
        definitions: dict[str, dict[str, Any]],
    ) -> dict[str, list[tuple[str, GmailMessageArchive, dict[str, Any]]]]:
        result: dict[str, list[tuple[str, GmailMessageArchive, dict[str, Any]]]] = {}
        canonical = corpus.get("archive") or {}
        canonical_target = (
            str(canonical.get("workspace") or ""),
            str(canonical.get("relative_path") or "").strip("/"),
        )
        for source_id in corpus.get("email_source_ids") or []:
            source_id = str(source_id)
            definition = definitions[source_id]
            archive_cfg = definition.get("archive") or {}
            target = (
                str(archive_cfg.get("workspace") or ""),
                str(archive_cfg.get("relative_path") or "").strip("/"),
            )
            if target == canonical_target:
                continue
            archive = self._archive_for_definition(definition)
            for message_id, record in archive.archived_message_records().items():
                result.setdefault(message_id, []).append((source_id, archive, record))
        return result

    def preview(
        self,
        corpus: dict[str, Any],
        *,
        definitions: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        source_defs = self._definition_map(corpus, definitions)
        selection = self.select(corpus, definitions=source_defs)
        canonical = self._canonical_archive(corpus)
        canonical_ids = set(canonical.archived_message_records())
        existing_members = self._existing_member_records(corpus, source_defs)
        reusable = {
            str(item["gmail_message_id"])
            for item in selection.messages
            if str(item["gmail_message_id"]) not in canonical_ids
            and str(item["gmail_message_id"]) in existing_members
        }
        selected_ids = {str(item["gmail_message_id"]) for item in selection.messages}
        canonical_selected = selected_ids & canonical_ids
        fetch_required = selected_ids - canonical_selected - reusable
        multiply_archived = {
            message_id for message_id, values in existing_members.items()
            if message_id in selected_ids and len(values) > 1
        }
        return {
            "status": "completed",
            "provider": "gmail",
            "network_access": True,
            "message_content_retrieved": False,
            "attachments_retrieved": False,
            "artifacts_written": False,
            **selection.as_metadata(),
            "canonical_already_archived_message_count": len(canonical_selected),
            "reusable_existing_member_archive_message_count": len(reusable),
            "multiply_archived_existing_message_count": len(multiply_archived),
            "gmail_raw_fetch_required_count": len(fetch_required),
            "recommendation": (
                "Canonical acquisition can reuse existing member-archive raw messages by URI and fetch only "
                "messages not already represented in the canonical or member archives."
            ),
        }

    @staticmethod
    def _archived_from_record(
        archive: GmailMessageArchive,
        record: dict[str, Any],
    ) -> ArchivedMessage:
        raw = record.get("raw_message") or {}
        return ArchivedMessage(
            gmail_message_id=str(record.get("gmail_message_id") or ""),
            gmail_thread_id=str(record.get("gmail_thread_id") or ""),
            raw_uri=str(raw.get("uri") or ""),
            metadata_uri=archive.metadata_uri_for(str(record.get("gmail_message_id") or "")),
            sha256=str(raw.get("sha256") or ""),
            size_bytes=int(raw.get("size_bytes") or 0),
            disposition="already_archived",
        )

    @staticmethod
    def _require_acquisition_approval(
        corpus: dict[str, Any],
        definitions: dict[str, dict[str, Any]],
    ) -> None:
        corpus_id = str(corpus.get("id") or "<unknown>")
        if corpus.get("status") != "active":
            raise ProviderError(
                f"Gmail source corpus {corpus_id!r} is not active; run and approve preview before acquisition"
            )
        approval = corpus.get("acquisition_approval")
        if not isinstance(approval, dict) or approval.get("status") != "approved":
            raise ProviderError(
                f"Gmail source corpus {corpus_id!r} has no approved acquisition gate; preview approval is required"
            )
        inactive = sorted(
            source_id for source_id, definition in definitions.items()
            if definition.get("status") != "active"
        )
        if inactive:
            raise ProviderError(
                f"Gmail source corpus {corpus_id!r} has non-active member source(s): {', '.join(inactive)}"
            )

    def acquire(
        self,
        corpus: dict[str, Any],
        *,
        definitions: dict[str, dict[str, Any]] | None = None,
        extract_attachments: bool = True,
    ) -> dict[str, Any]:
        source_defs = self._definition_map(corpus, definitions)
        self._require_acquisition_approval(corpus, source_defs)
        selection = self.select(corpus, definitions=source_defs)
        canonical = self._canonical_archive(corpus)
        canonical_records = canonical.archived_message_records()
        existing_members = self._existing_member_records(corpus, source_defs)
        client = self._client_factory()
        archived: list[ArchivedMessage] = []
        fetched_count = 0
        adopted_count = 0

        for item in selection.messages:
            message_id = str(item["gmail_message_id"])
            if message_id in canonical_records:
                archived_item = self._archived_from_record(canonical, canonical_records[message_id])
            elif message_id in existing_members:
                origin_source_id, origin_archive, origin_record = sorted(
                    existing_members[message_id], key=lambda value: value[0]
                )[0]
                archived_item = canonical.adopt_archived_message(
                    origin_record,
                    origin_source_set=origin_source_id,
                    origin_metadata_uri=origin_archive.metadata_uri_for(message_id),
                )
                adopted_count += 1
            else:
                archived_item = canonical.archive_raw_message(client.get_raw_message(message_id))
                fetched_count += 1
            canonical.set_source_memberships(message_id, list(item.get("memberships") or []))
            archived.append(archived_item)

        manifests = canonical.write_corpus_manifests()
        attachment_result: dict[str, Any] = {}
        if extract_attachments:
            attachment_result = canonical.extract_attachments()
            manifests = attachment_result
        receipt_uri = canonical.write_acquisition_receipt(
            selector={"email_source_ids": [str(item) for item in corpus.get("email_source_ids") or []]},
            thread_mode="member_source_modes_preserved",
            selected_count=selection.union_message_count,
            archived=archived,
        )
        return {
            "status": "completed",
            "provider": "gmail",
            **selection.as_metadata(),
            "message_content_retrieved": fetched_count > 0,
            "gmail_raw_message_fetch_count": fetched_count,
            "adopted_existing_raw_message_count": adopted_count,
            "canonical_already_archived_message_count": sum(
                1 for item in archived if item.disposition == "already_archived"
            ),
            "canonical_archive_workspace": canonical.workspace,
            "canonical_archive_relative_path": canonical.relative_path,
            "acquisition_receipt_uri": receipt_uri,
            **manifests,
        }


def load_gmail_corpus(corpus_id: str) -> dict[str, Any]:
    corpus = load_source_corpus_definition(corpus_id)
    if not corpus.get("email_source_ids"):
        raise ProviderError(f"Source corpus {corpus_id!r} has no email_source_ids")
    if not corpus.get("archive"):
        raise ProviderError(f"Source corpus {corpus_id!r} has no canonical archive target")
    return corpus
