#!/usr/bin/env python3
"""Bounded live checks against public providers. Never run by offline CI.

Two small requests (layer description and one elevation point at a public
landmark), strict time limit, one attempt, nothing retained. An unavailable
upstream is reported separately from a broken adapter.
"""
from __future__ import annotations

import pathlib
import signal
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "shared")]

from providers import AcquisitionRequest, ProviderError, get_provider  # noqa: E402

CHECKS = [
    ("fema-nfhl", "describe_layer", {}),
    # Colorado State Capitol, a public landmark.
    ("usgs-3dep", "query_point", {"point": [-104.9849, 39.7392]}),
]
TIME_LIMIT_SECONDS = 90
MAX_BYTES = 5 * 1024 * 1024


def expired(*_):
    raise TimeoutError("time limit reached")


def main() -> int:
    signal.signal(signal.SIGALRM, expired)
    failures = 0
    for name, operation, parameters in CHECKS:
        with tempfile.TemporaryDirectory() as directory:
            request = AcquisitionRequest(f"smoke-{name}", name, operation, parameters,
                                         pathlib.Path(directory))
            signal.alarm(TIME_LIMIT_SECONDS)
            try:
                result = get_provider(name).execute(request)
                size = sum(p.stat().st_size for p in pathlib.Path(directory).rglob("*") if p.is_file())
                if size > MAX_BYTES:
                    raise AssertionError(f"response exceeded {MAX_BYTES} bytes")
                print(f"OK {name}.{operation}: {result.status}, {size} bytes")
            except (ProviderError, TimeoutError, OSError) as exc:
                print(f"UPSTREAM {name}.{operation}: {exc}")
            except Exception as exc:  # an adapter defect, not an outage
                failures += 1
                print(f"BROKEN {name}.{operation}: {type(exc).__name__}: {exc}")
            finally:
                signal.alarm(0)
        time.sleep(2)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
