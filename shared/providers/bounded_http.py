"""An HTTP opener whose limits hold while bytes are still arriving.

`urlopen(timeout=...)` limits one socket operation, not a request: a server that
sends a byte every few seconds never trips it, and `response.read()` accepts any
amount. `BoundedTransport.open` is a drop-in for the `opener` argument the
provider clients already take. Every byte received, including headers, redirect
bodies and error bodies, is counted before it reaches the provider.

Once a limit is hit the transport stays closed, so a provider that catches the
error and retries cannot spend more. Redirects are checked like first requests.
Proxy settings in the environment are ignored, and no cookies or credentials are
sent. This module enforces limits; it does not enable live reconstruction.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import http.client
import io
import ipaddress
import queue
import selectors
import socket
import ssl
import threading
import time
from typing import Any, Callable
import urllib.request
from urllib.parse import parse_qsl, urlsplit

from .base import ProviderError

# How often a blocked wait notices cancellation or the overall deadline.
POLL_SECONDS = 0.1
CREDENTIAL_HEADERS = {"authorization", "proxy-authorization", "cookie", "x-api-key", "api-key", "x-auth-token"}
CREDENTIAL_MARKERS = ("token", "secret", "password", "passwd", "api_key", "apikey", "api-key", "signature", "credential")


class TransportLimitError(ProviderError):
    """A configured limit or safety rule stopped the transfer. Retrying cannot help."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message, retryable=False)
        self.reason = reason


@dataclass(frozen=True)
class TransportLimits:
    """Ceilings shared by every request made through one transport."""

    allowed_hosts: frozenset[str]
    max_requests: int = 10
    max_bytes: int = 25 * 1024 * 1024
    max_seconds: float = 120.0
    request_timeout: float = 30.0  # longest silence tolerated while connecting or reading
    min_interval_seconds: float = 0.5
    max_redirects: int = 3

    def __post_init__(self) -> None:
        if not self.allowed_hosts or any(not host or host != host.lower() or "*" in host or "/" in host
                                         for host in self.allowed_hosts):
            raise ValueError("allowed_hosts must name exact lowercase hosts")
        if min(self.max_requests, self.max_bytes) < 1 or min(self.max_seconds, self.request_timeout) <= 0:
            raise ValueError("request, byte and time limits must be positive")
        if self.min_interval_seconds < 0 or self.max_redirects < 0:
            raise ValueError("min_interval_seconds and max_redirects must not be negative")


class BoundedTransport:
    """One budget for one provider call. Not for concurrent use."""

    def __init__(self, limits: TransportLimits, *, cancel: threading.Event | None = None,
                 loopback_fixture: bool = False, monotonic: Callable[[], float] = time.monotonic) -> None:
        self.limits = limits
        self.cancel = cancel or threading.Event()
        # Synthetic test servers only: permits plain HTTP, and only to loopback addresses.
        self._loopback = loopback_fixture
        self._monotonic = monotonic
        self._deadline = monotonic() + limits.max_seconds
        self._started = monotonic()
        self._last_request: float | None = None
        self.requests = self.redirects = self.bytes_received = 0
        self.hosts: set[str] = set()
        self.violation: TransportLimitError | None = None
        self._context = ssl.create_default_context()
        self._director = urllib.request.OpenerDirector()
        for handler in (_Handler(self), _Redirects(self), urllib.request.HTTPDefaultErrorHandler(),
                        urllib.request.HTTPErrorProcessor(), urllib.request.UnknownHandler()):
            self._director.add_handler(handler)

    def open(self, request: urllib.request.Request | str, timeout: float | None = None) -> Any:
        """Same call as urllib.request.urlopen; a longer timeout than the limit is shortened."""
        self.check()
        if isinstance(request, str):
            request = urllib.request.Request(request)
        silence = self.limits.request_timeout if timeout is None else min(timeout, self.limits.request_timeout)
        return self._director.open(request, timeout=silence)

    def usage(self) -> dict[str, Any]:
        """What was spent, for a receipt. Host names only, never URLs or headers."""
        limits = asdict(self.limits)
        limits["allowed_hosts"] = sorted(self.limits.allowed_hosts)
        return {"requests": self.requests, "redirects": self.redirects, "bytes_received": self.bytes_received,
                "elapsed_seconds": round(self._monotonic() - self._started, 6), "hosts": sorted(self.hosts),
                "stopped_by": self.violation.reason if self.violation else None, "limits": limits}

    @property
    def loopback_only(self) -> bool:
        """True for a test fixture transport, which cannot reach another machine."""
        return self._loopback

    # ------------------------------------------------------------ enforcement

    def stop(self, reason: str, message: str) -> None:
        if self.violation is None:
            self.violation = TransportLimitError(reason, message)
        raise self.violation

    def check(self) -> float:
        """Seconds left, or raise because the transport is or must be closed."""
        if self.violation is not None:
            raise self.violation
        if self.cancel.is_set():
            self.stop("cancelled", "acquisition cancelled")
        left = self._deadline - self._monotonic()
        if left <= 0:
            self.stop("time", f"time limit reached (max_seconds={self.limits.max_seconds})")
        return left

    def _admit(self, request: urllib.request.Request) -> None:
        """Every request passes here, a redirect included, before any connection."""
        self.check()
        parts = urlsplit(request.full_url)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" and not (self._loopback and parts.scheme == "http"):
            self.stop("scheme", f"refused a {parts.scheme or 'relative'} request; only https is allowed")
        if host not in self.limits.allowed_hosts:
            self.stop("host", f"refused host {host!r}: not in the allowed hosts")
        if parts.username or parts.password:
            self.stop("credentials", "refused a URL containing credentials")
        names = {name.lower() for name, _ in request.header_items()} & CREDENTIAL_HEADERS
        names |= {name for name, _ in parse_qsl(parts.query, keep_blank_values=True)
                  if any(marker in name.lower() for marker in CREDENTIAL_MARKERS)}
        if names:
            self.stop("credentials", f"refused a request carrying credentials ({', '.join(sorted(names))})")
        if self.requests >= self.limits.max_requests:
            self.stop("requests", f"request limit reached (max_requests={self.limits.max_requests})")
        if self._last_request is not None:
            ready = self._last_request + self.limits.min_interval_seconds
            while (pause := ready - self._monotonic()) > 0:
                self.cancel.wait(min(pause, self.check(), POLL_SECONDS))
            self.check()
        self._last_request = self._monotonic()
        self.requests += 1
        self.hosts.add(host)

    def _received(self, count: int) -> None:
        self.bytes_received += count
        if self.bytes_received > self.limits.max_bytes:
            self.stop("bytes", f"byte limit reached (max_bytes={self.limits.max_bytes})")

    def _addresses(self, host: str, port: int, silence: float) -> list[tuple[Any, ...]]:
        """Resolve without letting a slow resolver outlast the limits, and refuse internal addresses."""
        answer: queue.Queue[Any] = queue.Queue(1)

        def resolve() -> None:
            try:
                answer.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
            except OSError as exc:
                answer.put(exc)

        threading.Thread(target=resolve, daemon=True).start()
        expires = self._monotonic() + silence
        while True:
            left = self.check()
            try:
                found = answer.get(timeout=min(POLL_SECONDS, left))
                break
            except queue.Empty:
                if self._monotonic() >= expires:
                    raise TimeoutError(f"timed out resolving {host}") from None
        if isinstance(found, OSError):
            raise found
        for entry in found:
            address = ipaddress.ip_address(entry[4][0].split("%", 1)[0])
            if not (address.is_loopback if self._loopback else address.is_global and not address.is_multicast):
                self.stop("address", f"refused {host!r}: it resolves to a non-public address")
        return found

    def connect(self, host: str, port: int, silence: float) -> socket.socket:
        """Connect to an address that was checked, so a second lookup cannot change it."""
        failure: OSError = OSError(f"no address for {host}")
        for family, kind, protocol, _, address in self._addresses(host, port, silence):
            connection = socket.socket(family, kind, protocol)
            connection.settimeout(min(silence, self.check()))
            try:
                connection.connect(address)
                return connection
            except OSError as exc:
                connection.close()
                failure = exc
        self.check()
        raise failure


class _Metered(io.RawIOBase):
    """The raw receive side of one socket: each read is timed, cancellable and counted."""

    def __init__(self, connection: socket.socket, transport: BoundedTransport, silence: float) -> None:
        super().__init__()
        self._connection = connection
        self._raw = connection.makefile("rb", buffering=0)
        self._transport = transport
        self._silence = silence

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int | None:
        transport = self._transport
        expires = transport._monotonic() + self._silence
        pending = getattr(self._connection, "pending", lambda: 0)
        with selectors.DefaultSelector() as selector:
            selector.register(self._raw.fileno(), selectors.EVENT_READ)
            while not pending():
                left = transport.check()
                if selector.select(min(POLL_SECONDS, left)):
                    break
                if transport._monotonic() >= expires:
                    raise TimeoutError("timed out waiting for the server")
        self._connection.settimeout(min(self._silence, transport.check()))
        # Never take more than one byte past the limit, whatever the caller asked for.
        room = transport.limits.max_bytes - transport.bytes_received + 1
        try:
            count = self._raw.readinto(memoryview(buffer)[:room])
        except TimeoutError:
            transport.check()
            raise
        transport._received(count or 0)
        return count

    def close(self) -> None:
        if not self.closed:
            self._raw.close()
        super().close()


class _Response(http.client.HTTPResponse):
    def __init__(self, connection: socket.socket, *args: Any, transport: BoundedTransport, silence: float,
                 **options: Any) -> None:
        super().__init__(connection, *args, **options)
        unmetered, self._transport = self.fp, transport
        self.fp = io.BufferedReader(_Metered(connection, transport, silence))
        unmetered.close()

    def begin(self) -> None:
        try:
            super().begin()
        except BaseException:
            self.close()
            raise
        if self.length and self.length > self._transport.limits.max_bytes - self._transport.bytes_received:
            self.close()
            self._transport.stop(
                "bytes", f"server announced {self.length} bytes, over the limit "
                         f"(max_bytes={self._transport.limits.max_bytes})")

    def read(self, amt: int | None = None) -> bytes:
        try:
            data = super().read(amt)
        except http.client.IncompleteRead as exc:
            raise ProviderError("response ended before its announced length", retryable=True) from exc
        # http.client returns a short body as if it were complete when read in parts.
        if amt and not data and self.length:
            raise ProviderError("response ended before its announced length", retryable=True)
        return data


def _connection_class(base: type, transport: BoundedTransport) -> type:
    class Connection(base):
        def connect(self) -> None:
            silence = self.timeout
            self.sock = transport.connect(self.host, self.port, silence)
            if issubclass(base, http.client.HTTPSConnection):
                self.sock.settimeout(min(silence, transport.check()))
                self.sock = transport._context.wrap_socket(self.sock, server_hostname=self.host)
            self.sock.settimeout(min(silence, transport.check()))

        def response_class(self, connection: socket.socket, *args: Any, **options: Any) -> _Response:
            return _Response(connection, *args, transport=transport, silence=self.timeout, **options)

    return Connection


class _Handler(urllib.request.AbstractHTTPHandler):
    def __init__(self, transport: BoundedTransport) -> None:
        super().__init__()
        self._transport = transport
        self._plain = _connection_class(http.client.HTTPConnection, transport)
        self._secure = _connection_class(http.client.HTTPSConnection, transport)

    http_request = https_request = urllib.request.AbstractHTTPHandler.do_request_

    def http_open(self, request: urllib.request.Request) -> Any:
        self._transport._admit(request)
        return self.do_open(self._plain, request)

    def https_open(self, request: urllib.request.Request) -> Any:
        self._transport._admit(request)
        return self.do_open(self._secure, request)


class _Redirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, transport: BoundedTransport) -> None:
        self._transport = transport

    def redirect_request(self, request, fp, code, message, headers, new_url):
        transport = self._transport
        if transport.redirects >= transport.limits.max_redirects:
            transport.stop("redirects", f"redirect limit reached (max_redirects={transport.limits.max_redirects})")
        transport.redirects += 1
        if urlsplit(new_url).scheme not in ("http", "https"):
            transport.stop("scheme", "refused a redirect to another scheme")
        return super().redirect_request(request, fp, code, message, headers, new_url)
