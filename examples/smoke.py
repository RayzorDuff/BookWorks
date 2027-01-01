#!/usr/bin/env python3
"""Bounded live checks against public providers. Never run by offline CI.

Two small requests (layer description and one elevation point at a public
landmark), one attempt, nothing retained. Time, bytes, requests, redirects and
hosts are limited during the transfer by BoundedTransport. An unavailable
upstream is reported separately from a broken adapter.
"""
from __future__ import annotations

import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "shared")]

from providers import AcquisitionRequest, ProviderError  # noqa: E402
from providers.bounded import bounded_hosts, bounded_provider  # noqa: E402
from providers.bounded_http import BoundedTransport, TransportLimits  # noqa: E402

CHECKS = [
    ("fema-nfhl", "describe_layer", {}),
    # Colorado State Capitol, a public landmark.
    ("usgs-3dep", "query_point", {"point": [-104.9849, 39.7392]}),
]
TIME_LIMIT_SECONDS = 90
MAX_BYTES = 5 * 1024 * 1024


def main() -> int:
    failures = 0
    for name, operation, parameters in CHECKS:
        with tempfile.TemporaryDirectory() as directory:
            request = AcquisitionRequest(f"smoke-{name}", name, operation, parameters,
                                         pathlib.Path(directory))
            transport = BoundedTransport(TransportLimits(
                allowed_hosts=bounded_hosts(name), max_requests=4, max_bytes=MAX_BYTES,
                max_seconds=TIME_LIMIT_SECONDS))
            try:
                result = bounded_provider(name, transport).execute(request)
                print(f"OK {name}.{operation}: {result.status}, {transport.bytes_received} bytes, "
                      f"{transport.requests} request(s)")
            except (ProviderError, TimeoutError, OSError) as exc:
                print(f"UPSTREAM {name}.{operation}: {exc}")
            except Exception as exc:  # an adapter defect, not an outage
                failures += 1
                print(f"BROKEN {name}.{operation}: {type(exc).__name__}: {exc}")
        time.sleep(2)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
