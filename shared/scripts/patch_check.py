#!/usr/bin/env python3
import argparse
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Check whether a patch applies cleanly.")
    parser.add_argument("patch", help="Path to patch file")
    parser.add_argument("--3way", action="store_true", help="Use git apply --3way --check")
    args = parser.parse_args()

    patch = Path(args.patch)
    if not patch.exists():
        print(f"Patch not found: {patch}", file=sys.stderr)
        return 2

    cmd = ["git", "apply", "--check"]
    if args.__dict__["3way"]:
        cmd = ["git", "apply", "--3way", "--check"]
    cmd.append(str(patch))

    result = subprocess.run(cmd)
    if result.returncode == 0:
        print(f"Patch check passed: {patch}")
    else:
        print(f"Patch check failed: {patch}", file=sys.stderr)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
