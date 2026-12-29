#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ProviderError(RuntimeError):
    """Provider operation failed in a classified, user-facing way."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class ProviderSchemaError(ProviderError):
    """An upstream page or response no longer has the layout/schema a provider reads.

    Raised instead of reporting zero results: an unreadable response is not
    evidence that a search found nothing. It is never retryable, so the queue
    runner records the job as failed.
    """

    def __init__(self, message: str) -> None:
        super().__init__(f"layout/schema changed: {message}", retryable=False)


@dataclass(frozen=True)
class AcquisitionRequest:
    job_id: str
    provider: str
    operation: str
    parameters: dict[str, Any]
    archive_root: Path
    dry_run: bool = False
    aoi: dict[str, Any] | None = None


@dataclass
class AcquisitionResult:
    status: str
    message: str
    artifacts: list[Path] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    retryable: bool = False
    aois: list[dict[str, Any]] = field(default_factory=list)
    property_candidates: list[dict[str, Any]] = field(default_factory=list)
    property_ownership_histories: list[dict[str, Any]] = field(default_factory=list)
    external_artifacts: list[dict[str, Any]] = field(default_factory=list)


class AcquisitionProvider:
    name = "base"
    version = "1"
    supported_operations: tuple[str, ...] = ()

    def execute(self, request: AcquisitionRequest) -> AcquisitionResult:
        if request.operation not in self.supported_operations:
            raise ProviderError(
                f"Provider '{self.name}' does not support operation '{request.operation}'. "
                f"Supported: {', '.join(self.supported_operations) or 'none'}"
            )
        method = getattr(self, request.operation, None)
        if method is None:
            raise ProviderError(f"Provider '{self.name}' has no implementation for '{request.operation}'")
        return method(request)

    def search_owner(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def search_property_owner(self, request: AcquisitionRequest) -> AcquisitionResult:
        """Discover real-property records for a configured owner identity within a jurisdiction."""
        raise NotImplementedError

    def search_property_owner_history(self, request: AcquisitionRequest) -> AcquisitionResult:
        """Discover former ownership / transfer evidence for a configured owner."""
        raise NotImplementedError

    def search_parcel(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def search_zoning(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def search_subdivision(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def search_lot(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def search_identifier(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def search_well_permit(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def search_wdid(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def download_document(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def download_report(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def download_map(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def extract_acquisition_metadata(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def query_geometry(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def query_bbox(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def query_point(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def query_radius(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def describe_layer(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def download_features(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def download_dataset(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def download_raster(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def preview_messages(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def acquire_messages(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError

    def sync_messages(self, request: AcquisitionRequest) -> AcquisitionResult:
        raise NotImplementedError
