#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
sys.path.insert(0, str(ENGINE_ROOT / "shared"))
sys.path.insert(0, str(ENGINE_ROOT / "shared" / "scripts"))

from providers.gmail_auth import (  # noqa: E402
    GMAIL_SCOPES,
    GmailAuthError,
    authorize,
    credential_paths,
    disconnect_local,
    read_token_metadata,
    refresh,
    revoke,
    validate_private_paths,
)
from asset_workspaces import load_asset_roots  # noqa: E402


def _paths(args: argparse.Namespace):
    paths = credential_paths(client_secret=args.client_secret, token=args.token)
    roots = load_asset_roots().values()
    validate_private_paths(paths, repo_root=ROOT, asset_roots=roots)
    return paths


def _print_status(paths) -> None:
    status = read_token_metadata(paths.token)
    safe = {
        "configured": status["configured"],
        "client_secret_path": str(paths.client_secret),
        "client_secret_present": paths.client_secret.is_file(),
        "token_path": status["token_path"],
        "scope_ok": status["scope_ok"],
        "has_refresh_token": status["has_refresh_token"],
        "expiry": status["expiry"],
        "required_scopes": list(GMAIL_SCOPES),
    }
    print(json.dumps(safe, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage BookWorks Gmail read-only OAuth credentials")
    parser.add_argument("--client-secret", help="Absolute path to Google desktop-app OAuth client-secret JSON")
    parser.add_argument("--token", help="Absolute path to BookWorks Gmail authorized-user token JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Show non-secret local Gmail OAuth status")

    auth = sub.add_parser("authorize", help="Run the interactive desktop-app OAuth flow")
    auth.add_argument("--port", type=int, default=0, help="Local callback port; 0 chooses an available port")
    auth.add_argument("--no-browser", action="store_true", help="Do not ask the OAuth helper to open a browser")

    sub.add_parser("refresh", help="Refresh the stored Gmail OAuth access token")
    sub.add_parser("revoke", help="Revoke the stored Gmail OAuth grant at Google and delete the local token")
    sub.add_parser("disconnect-local", help="Delete only the local token without contacting Google")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        paths = _paths(args)
        if args.command == "status":
            _print_status(paths)
            return 0
        if args.command == "authorize":
            authorize(paths, port=args.port, open_browser=not args.no_browser)
            _print_status(paths)
            return 0
        if args.command == "refresh":
            refresh(paths)
            _print_status(paths)
            return 0
        if args.command == "revoke":
            revoke(paths)
            print("Gmail OAuth grant revoked and local token removed.")
            return 0
        if args.command == "disconnect-local":
            removed = disconnect_local(paths)
            print("Local Gmail OAuth token removed." if removed else "No local Gmail OAuth token was present.")
            return 0
        raise GmailAuthError(f"Unsupported Gmail auth command: {args.command}")
    except (GmailAuthError, ValueError) as exc:
        print(f"Gmail auth error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
