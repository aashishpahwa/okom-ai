#!/usr/bin/env python3
"""Wait for the pilot's public endpoints to become ready after deployment."""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.error import HTTPError
from urllib.request import Request, urlopen

HttpGetter = Callable[[str, float], tuple[int | None, bytes]]


@dataclass(frozen=True)
class ProbeResult:
    ready: bool
    detail: str


def _http_get(url: str, timeout: float) -> tuple[int | None, bytes]:
    request = Request(url, headers={"User-Agent": "okom-deploy-verifier"})
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310
            return response.status, response.read()
    except HTTPError as exc:
        return exc.code, b""
    except OSError:
        return None, b""


def _health_probe(http_get: HttpGetter, url: str, request_timeout: float) -> ProbeResult:
    status, body = http_get(url, request_timeout)
    if status != 200:
        return ProbeResult(False, f"HTTP {status}" if status is not None else "transport error")
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return ProbeResult(False, "HTTP 200 with a non-JSON body")
    if payload != {"status": "ok"}:
        return ProbeResult(False, "HTTP 200 with an unexpected health payload")
    return ProbeResult(True, "HTTP 200 with status=ok")


def _site_probe(http_get: HttpGetter, url: str, request_timeout: float) -> ProbeResult:
    status, _body = http_get(url, request_timeout)
    if status != 200:
        return ProbeResult(False, f"HTTP {status}" if status is not None else "transport error")
    return ProbeResult(True, "HTTP 200")


def _wait_for_probe(
    name: str,
    probe: Callable[[], ProbeResult],
    *,
    deadline: float,
    interval: float,
    monotonic: Callable[[], float],
    sleep: Callable[[float], None],
    emit: Callable[[str], None],
) -> bool:
    attempts = 0
    while True:
        attempts += 1
        result = probe()
        if result.ready:
            emit(f"{name} ready after {attempts} attempt(s): {result.detail}")
            return True

        remaining = deadline - monotonic()
        if remaining <= 0:
            emit(f"{name} did not become ready: {result.detail}")
            return False

        emit(f"{name} not ready: {result.detail}; retrying")
        sleep(min(interval, remaining))


def wait_for_deployment(
    base_url: str,
    *,
    timeout: float = 120,
    interval: float = 2,
    request_timeout: float = 10,
    http_get: HttpGetter = _http_get,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    emit: Callable[[str], None] = print,
) -> bool:
    """Wait for the exact API health response and then the public site."""
    if timeout <= 0 or interval <= 0 or request_timeout <= 0:
        raise ValueError("timeouts and interval must be positive")

    root_url = base_url.rstrip("/")
    deadline = monotonic() + timeout
    health_url = f"{root_url}/api/health"
    site_url = f"{root_url}/"

    health_ready = _wait_for_probe(
        "API health",
        lambda: _health_probe(http_get, health_url, request_timeout),
        deadline=deadline,
        interval=interval,
        monotonic=monotonic,
        sleep=sleep,
        emit=emit,
    )
    if not health_ready:
        return False

    return _wait_for_probe(
        "Site",
        lambda: _site_probe(http_get, site_url, request_timeout),
        deadline=deadline,
        interval=interval,
        monotonic=monotonic,
        sleep=sleep,
        emit=emit,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--interval", type=float, default=2)
    parser.add_argument("--request-timeout", type=float, default=10)
    args = parser.parse_args()

    ready = wait_for_deployment(
        args.base_url,
        timeout=args.timeout,
        interval=args.interval,
        request_timeout=args.request_timeout,
    )
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
