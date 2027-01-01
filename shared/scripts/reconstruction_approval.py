#!/usr/bin/env python3
"""Approval of one exact reconstruction request (#7).

A request lists every provider call a run may make, with its parameters, hosts,
expected outputs and limits. A person fills in who approved it and until when.
Any difference between the approved request and the run refuses the run.

This is a record of a decision, not authentication: whoever can edit the file
can fill it in. It never enables live acquisition, which has no mode to approve.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
import yaml

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "reconstruction-approval.schema.json"
MODE = "bounded_fixture"
MAX_VALIDITY = timedelta(days=7)


class ApprovalError(RuntimeError):
    """The approval is missing, incomplete, expired, or for a different request."""


def _plain(value: Any) -> Any:
    """Parameters as plain data, with the dates YAML parses written as text."""
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value.isoformat() if isinstance(value, (date, datetime)) else value


def request_digest(request: dict[str, Any]) -> str:
    text = json.dumps(_plain(request), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def approval_request(targets: list[dict[str, Any]], limits: dict[str, Any]) -> dict[str, Any]:
    """An unapproved record for a person to read and complete."""
    request = _plain({"mode": MODE, "limits": limits, "targets": targets})
    return {"record_type": "reconstruction_approval", "approval_version": "1", "request": request,
            "request_sha256": request_digest(request), "approved_by": None, "approved_at": None, "expires_at": None}


def _moment(record: dict[str, Any], name: str) -> datetime:
    try:
        value = datetime.fromisoformat(str(record[name]))
    except ValueError:
        raise ApprovalError(f"approval {name} is not an ISO date and time") from None
    if value.tzinfo is None:
        raise ApprovalError(f"approval {name} needs a time zone, for example +00:00")
    return value


def verify_approval(record: Any, expected: dict[str, Any], now: datetime) -> str:
    """Return the approved request's digest, or refuse."""
    record = _plain(record)
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    errors = sorted(Draft202012Validator(schema).iter_errors(record), key=lambda error: list(error.absolute_path))
    if errors:
        where = ".".join(str(part) for part in errors[0].absolute_path) or "<record>"
        raise ApprovalError(f"approval is not valid: {where}: {errors[0].message}")
    digest = request_digest(expected["request"])
    if request_digest(record["request"]) != record["request_sha256"]:
        raise ApprovalError("approval was edited after it was requested: its digest does not match")
    if record["request_sha256"] != digest:
        raise ApprovalError("approval is for a different request; write a new request and have it approved")
    if not str(record["approved_by"] or "").strip() or not record["approved_at"] or not record["expires_at"]:
        raise ApprovalError("request has not been approved: approved_by, approved_at and expires_at are required")
    approved, expires = _moment(record, "approved_at"), _moment(record, "expires_at")
    if approved > now:
        raise ApprovalError("approval is dated in the future")
    if expires <= now:
        raise ApprovalError("approval has expired")
    if expires - approved > MAX_VALIDITY:
        raise ApprovalError(f"approval lasts longer than {MAX_VALIDITY.days} days")
    return digest


def load_approval(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ApprovalError(f"cannot read approval {path}: {exc}") from exc
