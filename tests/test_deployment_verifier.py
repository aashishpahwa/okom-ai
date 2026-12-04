"""Deployment readiness verifier tests."""

from collections.abc import Iterator

from scripts.verify_deployment import wait_for_deployment


def test_verifier_retries_transient_and_empty_health_responses() -> None:
    health_responses: Iterator[tuple[int | None, bytes]] = iter(
        [
            (502, b""),
            (200, b""),
            (200, b'{"status":"ok"}'),
        ]
    )
    site_responses: Iterator[tuple[int | None, bytes]] = iter(
        [
            (503, b""),
            (200, b"<html></html>"),
        ]
    )
    sleeps: list[float] = []
    messages: list[str] = []

    def http_get(url: str, _timeout: float) -> tuple[int | None, bytes]:
        return next(health_responses if url.endswith("/api/health") else site_responses)

    assert wait_for_deployment(
        "https://okom.example.invalid",
        timeout=30,
        interval=1,
        http_get=http_get,
        monotonic=lambda: 0,
        sleep=sleeps.append,
        emit=messages.append,
    )
    assert sleeps == [1, 1, 1]
    assert "API health ready after 3 attempt(s): HTTP 200 with status=ok" in messages
    assert "Site ready after 2 attempt(s): HTTP 200" in messages


def test_verifier_fails_when_shared_deadline_expires() -> None:
    clock = iter([0.0, 3.0])
    messages: list[str] = []

    assert not wait_for_deployment(
        "https://okom.example.invalid",
        timeout=2,
        interval=1,
        http_get=lambda _url, _timeout: (502, b""),
        monotonic=lambda: next(clock),
        sleep=lambda _seconds: None,
        emit=messages.append,
    )
    assert messages == ["API health did not become ready: HTTP 502"]
