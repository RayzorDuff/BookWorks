#!/usr/bin/env python3
from __future__ import annotations

from typing import Any, Callable

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError
from .gmail_api import GmailApiClient, GmailHistoryExpiredError
from .gmail_archive import GmailMessageArchive


class GmailProvider(AcquisitionProvider):
    """Bounded Gmail provider.

    Selected raw RFC messages are archived into a configured external BookWorks
    workspace. Phase 6 can derive hash-deduplicated attachment blobs from the
    canonical MIME archive without another Gmail content request. Incremental history synchronization uses Gmail history cursors with bounded-rescan fallback.
    """

    name = "gmail"
    version = "1"
    supported_operations = ("preview_messages", "acquire_messages", "sync_messages")

    _SELECTOR_KEYS = ("query", "label_ids", "message_ids", "thread_ids")
    _THREAD_MODES = {"matched_messages_only", "complete_matched_threads"}

    def __init__(
        self,
        client_factory: Callable[[], GmailApiClient] | None = None,
        archive_factory: Callable[..., GmailMessageArchive] | None = None,
    ) -> None:
        self._client_factory = client_factory or GmailApiClient.from_local_credentials
        self._archive_factory = archive_factory or GmailMessageArchive

    @classmethod
    def validate_parameters(cls, parameters: dict[str, Any]) -> dict[str, Any]:
        selector = parameters.get("selector")
        if not isinstance(selector, dict):
            raise ProviderError("Gmail acquisition requires a selector mapping")

        populated = []
        for key in cls._SELECTOR_KEYS:
            value = selector.get(key)
            if isinstance(value, str) and value.strip():
                populated.append(key)
            elif isinstance(value, list) and any(str(item).strip() for item in value):
                populated.append(key)
        if not populated:
            raise ProviderError(
                "Gmail acquisition must be bounded by at least one explicit selector: "
                "query, label_ids, message_ids, or thread_ids"
            )

        thread_mode = parameters.get("thread_mode", "matched_messages_only")
        if thread_mode not in cls._THREAD_MODES:
            raise ProviderError(
                "Gmail thread_mode must be matched_messages_only or complete_matched_threads"
            )
        sample_limit = parameters.get("sample_limit", 20)
        if isinstance(sample_limit, bool) or not isinstance(sample_limit, int) or not 0 <= sample_limit <= 100:
            raise ProviderError("Gmail sample_limit must be an integer from 0 through 100")
        max_messages = parameters.get("max_messages", 100)
        if isinstance(max_messages, bool) or not isinstance(max_messages, int) or not 1 <= max_messages <= 100000:
            raise ProviderError("Gmail max_messages must be an integer from 1 through 100000")

        return {
            "selector_keys": populated,
            "thread_mode": thread_mode,
            "include_spam_trash": bool(parameters.get("include_spam_trash", False)),
            "include_attachments": bool(parameters.get("include_attachments", True)),
            "archive_raw_message": bool(parameters.get("archive_raw_message", True)),
            "incremental": bool(parameters.get("incremental", False)),
            "sample_limit": sample_limit,
            "max_messages": max_messages,
        }

    @staticmethod
    def _base_metadata(summary: dict[str, Any], *, network_access: bool) -> dict[str, Any]:
        return {
            "provider": "gmail",
            "provider_version": "1",
            "bounded_selector": True,
            **summary,
            "network_access": network_access,
            "oauth_required": True,
            "oauth_scope": "https://www.googleapis.com/auth/gmail.readonly",
            "oauth_management_available": True,
            "message_content_retrieved": False,
            "attachments_retrieved": False,
            "artifacts_written": False,
        }

    def preview_messages(self, request: AcquisitionRequest) -> AcquisitionResult:
        summary = self.validate_parameters(request.parameters)
        if request.dry_run:
            return AcquisitionResult(
                "awaiting_review",
                "Gmail source definition is bounded and valid; dry-run performs no Gmail network access.",
                metadata=self._base_metadata(summary, network_access=False),
            )
        selector = request.parameters["selector"]
        preview = self._client_factory().preview(
            selector,
            include_spam_trash=summary["include_spam_trash"],
            sample_limit=summary["sample_limit"],
            thread_mode=summary["thread_mode"],
        )
        metadata = self._base_metadata(summary, network_access=True)
        metadata.update(preview.as_metadata())
        return AcquisitionResult(
            "completed",
            f"Gmail preview enumerated {preview.matched_message_count} message(s) across "
            f"{preview.matched_thread_count} thread(s); no message content was retrieved or archived.",
            metadata=metadata,
        )

    @staticmethod
    def _archive_parameters(parameters: dict[str, Any]) -> tuple[str, str, str, list[str]]:
        source_set = str(parameters.get("source_set") or "").strip()
        if not source_set:
            raise ProviderError("Gmail live acquisition requires source_set")
        archive = parameters.get("archive")
        if not isinstance(archive, dict):
            raise ProviderError("Gmail live acquisition requires archive.workspace and archive.relative_path")
        workspace = str(archive.get("workspace") or "").strip()
        relative_path = str(archive.get("relative_path") or "").strip().strip("/")
        if not workspace or not relative_path:
            raise ProviderError("Gmail live acquisition requires archive.workspace and archive.relative_path")
        project_ids = [str(item).strip() for item in parameters.get("project_ids") or [] if str(item).strip()]
        return source_set, workspace, relative_path, project_ids

    def acquire_messages(self, request: AcquisitionRequest) -> AcquisitionResult:
        summary = self.validate_parameters(request.parameters)
        if request.dry_run:
            return AcquisitionResult(
                "awaiting_review",
                "Gmail acquisition definition is bounded and valid; dry-run performs no Gmail network access.",
                metadata=self._base_metadata(summary, network_access=False),
            )
        if not summary["archive_raw_message"]:
            raise ProviderError("Phase 4 Gmail acquisition requires archive_raw_message=true")

        source_set, workspace, relative_path, project_ids = self._archive_parameters(request.parameters)
        selector = request.parameters["selector"]
        client = self._client_factory()
        initial_history_id = client.get_profile_history_id() if summary["incremental"] else None
        selection = client.select_messages(
            selector,
            include_spam_trash=summary["include_spam_trash"],
            thread_mode=summary["thread_mode"],
        )
        selected_count = len(selection.message_ids)
        if selected_count > summary["max_messages"]:
            raise ProviderError(
                f"Gmail selector resolved to {selected_count} messages, exceeding max_messages="
                f"{summary['max_messages']}. Preview/refine the selector or explicitly raise the cap."
            )

        archive = self._archive_factory(
            workspace=workspace,
            relative_path=relative_path,
            source_set=source_set,
            project_ids=project_ids,
        )
        archived = []
        for message_id in selection.message_ids:
            archived.append(archive.archive_raw_message(client.get_raw_message(message_id)))
        manifests = archive.write_corpus_manifests()
        attachment_result = None
        if summary["include_attachments"]:
            attachment_result = archive.extract_attachments()
            manifests = attachment_result
        receipt_uri = archive.write_acquisition_receipt(
            selector=selector,
            thread_mode=summary["thread_mode"],
            selected_count=selected_count,
            archived=archived,
        )
        sync_state_uri = None
        if initial_history_id is not None:
            sync_state_uri = archive.write_sync_state(
                selector=selector,
                thread_mode=summary["thread_mode"],
                include_spam_trash=summary["include_spam_trash"],
                history_id=initial_history_id,
                sync_mode="initial_acquisition",
            )
        metadata = self._base_metadata(summary, network_access=True)
        metadata.update({
            "message_content_retrieved": True,
            "raw_messages_retrieved": True,
            "attachments_retrieved": bool(summary["include_attachments"]),
            "attachments_embedded_in_raw_mime": True,
            "attachments_extracted_from_raw_mime": bool(summary["include_attachments"]),
            "artifacts_written": True,
            "selected_message_count": selected_count,
            "selected_thread_count": len(selection.thread_ids),
            "list_pages": selection.list_pages,
            "selector_sources": list(selection.selector_sources),
            "archived_message_count": len(archived),
            "created_message_count": sum(1 for item in archived if item.disposition == "created"),
            "already_archived_message_count": sum(
                1 for item in archived if item.disposition == "already_archived"
            ),
            "archive_workspace": workspace,
            "archive_relative_path": relative_path,
            "acquisition_receipt_uri": receipt_uri,
            "message_manifest_uri": manifests["message_manifest_uri"],
            "thread_manifest_count": manifests["thread_manifest_count"],
            "normalized_message_count": manifests["message_count"],
            "sync_state_uri": sync_state_uri,
            "initial_history_id": initial_history_id,
        })
        if attachment_result is not None:
            metadata.update({
                "attachment_manifest_uri": attachment_result["attachment_manifest_uri"],
                "attachment_occurrence_count": attachment_result["attachment_occurrence_count"],
                "unique_attachment_count": attachment_result["unique_attachment_count"],
                "duplicate_attachment_occurrence_count": attachment_result[
                    "duplicate_attachment_occurrence_count"
                ],
            })
        return AcquisitionResult(
            "completed",
            f"Gmail acquisition archived {len(archived)} immutable raw .eml message(s) "
            f"for source set {source_set}; "
            + (
                f"extracted {attachment_result['attachment_occurrence_count']} attachment occurrence(s) "
                f"into {attachment_result['unique_attachment_count']} unique SHA-256 blob(s)."
                if attachment_result is not None
                else "separate attachment extraction was disabled."
            ),
            artifacts=[],
            metadata=metadata,
        )

    def _sync_archive_selection(
        self,
        *,
        archive: GmailMessageArchive,
        client: GmailApiClient,
        selector: dict[str, Any],
        summary: dict[str, Any],
        candidate_message_ids: set[str] | None,
    ) -> tuple[list[Any], Any]:
        selection = client.select_messages(
            selector,
            include_spam_trash=summary["include_spam_trash"],
            thread_mode=summary["thread_mode"],
        )
        selected_ids = set(selection.message_ids)
        archived_ids = archive.archived_message_ids()
        if candidate_message_ids is None:
            target_ids = [message_id for message_id in selection.message_ids if message_id not in archived_ids]
        else:
            target_set = (selected_ids - archived_ids) | (candidate_message_ids & selected_ids)
            target_ids = [message_id for message_id in selection.message_ids if message_id in target_set]
        if len(target_ids) > summary["max_messages"]:
            raise ProviderError(
                f"Gmail sync resolved to {len(target_ids)} messages requiring retrieval, exceeding "
                f"max_messages={summary['max_messages']}. Refine the selector or explicitly raise the cap."
            )
        archived = [archive.archive_raw_message(client.get_raw_message(message_id)) for message_id in target_ids]
        return archived, selection

    def sync_messages(self, request: AcquisitionRequest) -> AcquisitionResult:
        summary = self.validate_parameters(request.parameters)
        if request.dry_run:
            return AcquisitionResult(
                "awaiting_review",
                "Gmail sync definition is bounded and valid; dry-run performs no Gmail network access.",
                metadata=self._base_metadata(summary, network_access=False),
            )
        if not summary["archive_raw_message"]:
            raise ProviderError("Gmail synchronization requires archive_raw_message=true")

        source_set, workspace, relative_path, project_ids = self._archive_parameters(request.parameters)
        selector = request.parameters["selector"]
        client = self._client_factory()
        archive = self._archive_factory(
            workspace=workspace,
            relative_path=relative_path,
            source_set=source_set,
            project_ids=project_ids,
        )
        state = archive.load_sync_state()
        start_history_id: str | None = None
        end_history_id: str
        history_pages = 0
        changed_ids: set[str] = set()
        deleted_ids: list[str] = []
        sync_mode = "history_incremental"
        fallback_reason: str | None = None

        if state is not None:
            archive.validate_sync_state(
                state,
                selector=selector,
                thread_mode=summary["thread_mode"],
                include_spam_trash=summary["include_spam_trash"],
            )
            start_history_id = str(state.get("last_history_id") or "").strip() or None

        if start_history_id is None:
            sync_mode = "bounded_rescan_initialization"
            fallback_reason = "sync_state_missing"
            # Capture the cursor before the bounded rescan. Any mailbox changes
            # occurring during the rescan will be visible on the next history sync.
            end_history_id = client.get_profile_history_id()
            archived, selection = self._sync_archive_selection(
                archive=archive,
                client=client,
                selector=selector,
                summary=summary,
                candidate_message_ids=None,
            )
        else:
            try:
                delta = client.list_history(start_history_id)
            except GmailHistoryExpiredError:
                sync_mode = "bounded_rescan_history_expired"
                fallback_reason = "history_cursor_expired"
                # Capture a fresh cursor *before* rescanning so concurrent changes
                # remain observable by the next synchronization pass.
                end_history_id = client.get_profile_history_id()
                archived, selection = self._sync_archive_selection(
                    archive=archive,
                    client=client,
                    selector=selector,
                    summary=summary,
                    candidate_message_ids=None,
                )
            else:
                end_history_id = delta.end_history_id
                history_pages = delta.pages
                changed_ids = set(delta.changed_message_ids)
                deleted_ids = list(delta.deleted_message_ids)
                if changed_ids:
                    archived, selection = self._sync_archive_selection(
                        archive=archive,
                        client=client,
                        selector=selector,
                        summary=summary,
                        candidate_message_ids=changed_ids,
                    )
                else:
                    archived = []
                    selection = None

        manifests = archive.write_corpus_manifests()
        attachment_result = None
        if summary["include_attachments"] and archived:
            attachment_result = archive.extract_attachments()
            manifests = attachment_result

        state_uri = archive.write_sync_state(
            selector=selector,
            thread_mode=summary["thread_mode"],
            include_spam_trash=summary["include_spam_trash"],
            history_id=end_history_id,
            sync_mode=sync_mode,
        )
        sync_receipt_uri = archive.write_sync_receipt(
            selector=selector,
            thread_mode=summary["thread_mode"],
            sync_mode=sync_mode,
            start_history_id=start_history_id,
            end_history_id=end_history_id,
            changed_message_ids=sorted(changed_ids),
            deleted_message_ids=deleted_ids,
            selected_message_count=len(selection.message_ids) if selection is not None else 0,
            archived=archived,
            history_pages=history_pages,
        )

        metadata = self._base_metadata(summary, network_access=True)
        metadata.update({
            "message_content_retrieved": bool(archived),
            "raw_messages_retrieved": bool(archived),
            "attachments_retrieved": bool(attachment_result),
            "attachments_embedded_in_raw_mime": bool(archived),
            "attachments_extracted_from_raw_mime": bool(attachment_result),
            "artifacts_written": True,
            "sync_mode": sync_mode,
            "fallback_reason": fallback_reason,
            "start_history_id": start_history_id,
            "end_history_id": end_history_id,
            "history_pages": history_pages,
            "changed_message_count": len(changed_ids),
            "deleted_message_count": len(deleted_ids),
            "retrieved_message_count": len(archived),
            "created_message_count": sum(1 for item in archived if item.disposition == "created"),
            "already_archived_message_count": sum(
                1 for item in archived if item.disposition == "already_archived"
            ),
            "sync_state_uri": state_uri,
            "sync_receipt_uri": sync_receipt_uri,
            "message_manifest_uri": manifests["message_manifest_uri"],
            "thread_manifest_count": manifests["thread_manifest_count"],
            "normalized_message_count": manifests["message_count"],
        })
        if attachment_result is not None:
            metadata.update({
                "attachment_manifest_uri": attachment_result["attachment_manifest_uri"],
                "attachment_occurrence_count": attachment_result["attachment_occurrence_count"],
                "unique_attachment_count": attachment_result["unique_attachment_count"],
                "duplicate_attachment_occurrence_count": attachment_result[
                    "duplicate_attachment_occurrence_count"
                ],
            })

        return AcquisitionResult(
            "completed",
            f"Gmail sync completed for source set {source_set} using {sync_mode}; "
            f"retrieved {len(archived)} message(s) and advanced history cursor to {end_history_id}.",
            metadata=metadata,
        )
