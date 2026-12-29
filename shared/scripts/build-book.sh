#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"
if [ -x ".venv/bin/python" ]; then
  .venv/bin/python shared/scripts/build_book.py "$@"
else
  python3 shared/scripts/build_book.py "$@"
fi
