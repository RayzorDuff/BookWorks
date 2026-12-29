#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Callable, Iterable
from urllib.parse import urlencode
from urllib.request import Request as URLRequest, urlopen


GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_SCOPES = (GMAIL_READONLY_SCOPE,)
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"


class GmailAuthError(RuntimeError):
    """Gmail OAuth configuration or credential operation failed."""


@dataclass(frozen=True)
class GmailCredentialPaths:
    config_home: Path
    client_secret: Path
    token: Path


def default_config_home() -> Path:
    override = os.environ.get("BOOKWORKS_GMAIL_CONFIG_HOME")
    if override:
        path = Path(override).expanduser()
        if not path.is_absolute():
            raise GmailAuthError("BOOKWORKS_GMAIL_CONFIG_HOME must be an absolute path")
        return path.resolve(strict=False)
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        root = Path(xdg).expanduser()
        if not root.is_absolute():
            raise GmailAuthError("XDG_CONFIG_HOME must be an absolute path")
        return (root / "bookworks" / "gmail").resolve(strict=False)
    return (Path.home() / ".config" / "bookworks" / "gmail").resolve(strict=False)


def credential_paths(
    *, client_secret: str | Path | None = None, token: str | Path | None = None
) -> GmailCredentialPaths:
    home = default_config_home()
    client_path = Path(client_secret).expanduser() if client_secret else home / "client_secret.json"
    token_path = Path(token).expanduser() if token else home / "token.json"
    if not client_path.is_absolute() or not token_path.is_absolute():
        raise GmailAuthError("Gmail credential paths must be absolute")
    return GmailCredentialPaths(
        config_home=home,
        client_secret=client_path.resolve(strict=False),
        token=token_path.resolve(strict=False),
    )


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except ValueError:
        return False


def validate_private_paths(
    paths: GmailCredentialPaths,
    *, repo_root: Path,
    asset_roots: Iterable[Path] = (),
) -> None:
    forbidden = [("BookWorks repository", repo_root)]
    forbidden.extend(("BookWorks external asset workspace", root) for root in asset_roots)
    for kind, path in (("OAuth client secret", paths.client_secret), ("OAuth token", paths.token)):
        for label, root in forbidden:
            if _is_within(path, root):
                raise GmailAuthError(f"{kind} must not be stored inside the {label}: {path}")
    if paths.client_secret == paths.token:
        raise GmailAuthError("OAuth client-secret and token paths must be different files")


def read_token_metadata(token_path: Path) -> dict[str, Any]:
    if not token_path.exists():
        return {
            "configured": False,
            "token_path": str(token_path),
            "scope_ok": False,
            "has_refresh_token": False,
            "expiry": None,
        }
    try:
        data = json.loads(token_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GmailAuthError(f"Unable to read Gmail OAuth token metadata: {exc}") from exc
    if not isinstance(data, dict):
        raise GmailAuthError("Gmail OAuth token file must contain a JSON object")
    scopes_raw = data.get("scopes") or []
    if isinstance(scopes_raw, str):
        scopes = scopes_raw.split()
    elif isinstance(scopes_raw, list):
        scopes = [str(item) for item in scopes_raw]
    else:
        scopes = []
    return {
        "configured": True,
        "token_path": str(token_path),
        "scope_ok": set(scopes) == set(GMAIL_SCOPES),
        "scopes": scopes,
        "has_refresh_token": bool(data.get("refresh_token")),
        "expiry": data.get("expiry"),
    }


def _google_imports():
    try:
        from google.auth.transport.requests import Request as GoogleRequest
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:
        raise GmailAuthError(
            "Gmail OAuth dependencies are not installed. Run 'make update-deps' and retry."
        ) from exc
    return GoogleRequest, Credentials, InstalledAppFlow


def _write_private_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent), text=True)
    temp_path = Path(temp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            if not text.endswith("\n"):
                handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        try:
            path.chmod(0o600)
        except OSError:
            pass
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def authorize(paths: GmailCredentialPaths, *, port: int = 0, open_browser: bool = True) -> dict[str, Any]:
    if not paths.client_secret.is_file():
        raise GmailAuthError(
            "OAuth client-secret file not found: "
            f"{paths.client_secret}. Create a Google OAuth client of type 'Desktop app', "
            "download its JSON, save it at this path (or pass GMAIL_CLIENT_SECRET), "
            "then run 'make gmail-auth'. The authorization command will open the Google "
            "consent page in your browser and create token.json after approval."
        )
    _, _, InstalledAppFlow = _google_imports()
    try:
        flow = InstalledAppFlow.from_client_secrets_file(str(paths.client_secret), list(GMAIL_SCOPES))
        credentials = flow.run_local_server(port=port, open_browser=open_browser)
    except Exception as exc:
        raise GmailAuthError(f"Gmail OAuth authorization failed: {exc}") from exc
    _write_private_text(paths.token, credentials.to_json())
    return read_token_metadata(paths.token)


def load_credentials(paths: GmailCredentialPaths):
    if not paths.token.is_file():
        raise GmailAuthError(f"Gmail OAuth token not found: {paths.token}. Run Gmail authorization first.")
    _, Credentials, _ = _google_imports()
    try:
        credentials = Credentials.from_authorized_user_file(str(paths.token), list(GMAIL_SCOPES))
    except Exception as exc:
        raise GmailAuthError(f"Unable to load Gmail OAuth credentials: {exc}") from exc
    granted = set(getattr(credentials, "scopes", None) or [])
    if granted and granted != set(GMAIL_SCOPES):
        raise GmailAuthError(
            "Stored Gmail OAuth token does not match BookWorks' read-only Gmail scope; revoke it and authorize again."
        )
    return credentials


def refresh(paths: GmailCredentialPaths) -> dict[str, Any]:
    GoogleRequest, _, _ = _google_imports()
    credentials = load_credentials(paths)
    if not getattr(credentials, "refresh_token", None):
        raise GmailAuthError("Stored Gmail OAuth credentials do not contain a refresh token")
    try:
        credentials.refresh(GoogleRequest())
    except Exception as exc:
        raise GmailAuthError(f"Gmail OAuth token refresh failed: {exc}") from exc
    _write_private_text(paths.token, credentials.to_json())
    return read_token_metadata(paths.token)


def revoke(
    paths: GmailCredentialPaths,
    *, opener: Callable[..., Any] = urlopen,
    timeout: float = 15.0,
) -> bool:
    """Revoke the stored grant at Google, then remove the local token on success."""
    credentials = load_credentials(paths)
    revocation_token = getattr(credentials, "refresh_token", None) or getattr(credentials, "token", None)
    if not revocation_token:
        raise GmailAuthError("Stored Gmail OAuth credentials contain no token that can be revoked")
    body = urlencode({"token": revocation_token}).encode("ascii")
    request = URLRequest(
        GOOGLE_REVOKE_URL,
        data=body,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with opener(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            if status < 200 or status >= 300:
                raise GmailAuthError(f"Google OAuth revocation returned HTTP {status}")
    except GmailAuthError:
        raise
    except Exception as exc:
        raise GmailAuthError(f"Google OAuth revocation failed: {exc}") from exc
    paths.token.unlink(missing_ok=True)
    return True


def disconnect_local(paths: GmailCredentialPaths) -> bool:
    existed = paths.token.exists()
    paths.token.unlink(missing_ok=True)
    return existed
