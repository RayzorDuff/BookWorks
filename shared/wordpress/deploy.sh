#!/usr/bin/env bash
# Generic entry point of an approved release. The host supplies the program that
# talks to WordPress; the engine ships none.
set -Eeuo pipefail
MODE="${1:-check}"
RELEASE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "$MODE" in
  check|stage|promote) extra=() ;;
  rollback)
    [[ $# -eq 2 ]] || { echo "Usage: deploy.sh rollback SHA256" >&2; exit 2; }
    extra=(--to-sha "$2") ;;
  *) echo "Usage: deploy.sh check|stage|promote|rollback [SHA256]" >&2; exit 2 ;;
esac
: "${BOOKWORKS_DEPLOY_COMMAND:?Set BOOKWORKS_DEPLOY_COMMAND to the deployment program}"
exec "$BOOKWORKS_DEPLOY_COMMAND" --release "$RELEASE" --mode "$MODE" --style "__STYLE__" \
  --script "__PROTECTED__" "${extra[@]}"
