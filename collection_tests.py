#!/usr/bin/env python3
"""Run a collection's tests against the external engine.

Collection tests address engine scripts and schemas relative to their
repository root. This copies the engine, overlays the collection (collection
files win) in a temporary directory and runs the collection's tests there.
Builds and validation, not this view, demonstrate engine/collection isolation.
"""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ENGINE = pathlib.Path(__file__).resolve().parent
SKIP = shutil.ignore_patterns(".git", ".venv", "build", "output", "examples", "__pycache__",
                              ".bookworks.local.yml")


def main() -> int:
    collection = pathlib.Path.cwd()
    names = sorted(p.name for p in (collection / "shared" / "tests").glob("test_*.py"))
    if not names:
        print("No collection tests.")
        return 0
    with tempfile.TemporaryDirectory(prefix="bookworks-tests-") as directory:
        view = pathlib.Path(directory)
        shutil.copytree(ENGINE, view, ignore=SKIP, dirs_exist_ok=True)
        shutil.rmtree(view / "shared" / "tests", ignore_errors=True)
        shutil.copytree(collection, view, ignore=SKIP, dirs_exist_ok=True)
        if (collection / ".git").is_dir():  # some tests read the collection revision
            shutil.copytree(collection / ".git", view / ".git")
        env = dict(os.environ, BOOKWORKS_COLLECTION_ROOT=str(view), PYTHONDONTWRITEBYTECODE="1",
                   PYTHONPATH=os.pathsep.join(str(view / p) for p in
                                              ("shared/scripts", "shared/extensions", "shared", ".")))
        return subprocess.call([sys.executable, "-m", "unittest", "discover", "-s", "shared/tests"],
                               cwd=view, env=env)


if __name__ == "__main__":
    raise SystemExit(main())
