"""Tests for in-memory RuntimePolicy (timed pause and allow-once overrides)."""

from __future__ import annotations

import pytest

from ghostglass.runtime_policy import MAX_PAUSE_SECONDS, RuntimePolicy


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_default_state_enforces() -> None:
    policy = RuntimePolicy(clock=_FakeClock())
    assert policy.should_bypass() is False
    snap = policy.snapshot()
    assert snap["mode"] == "enforce"
    assert snap["pause_next_request"] is False
    assert snap["pending_count"] == 0
    assert snap["allow_once_active_count"] == 0


def test_timed_pause_auto_resumes() -> None:
    clock = _FakeClock()
    policy = RuntimePolicy(clock=clock)

    snap = policy.pause(60)
    assert snap["mode"] == "paused"
    assert snap["remaining_seconds"] == 60
    assert policy.should_bypass() is True

    clock.advance(59)
    assert policy.should_bypass() is True
    assert policy.snapshot()["remaining_seconds"] == 1

    clock.advance(2)
    assert policy.should_bypass() is False
    assert policy.snapshot()["mode"] == "enforce"


def test_pause_rejects_non_positive_and_clamps_max() -> None:
    policy = RuntimePolicy(clock=_FakeClock())
    with pytest.raises(ValueError):
        policy.pause(0)
    snap = policy.pause(MAX_PAUSE_SECONDS + 999)
    assert snap["remaining_seconds"] == int(MAX_PAUSE_SECONDS)


def test_pause_next_request_is_consumed_once() -> None:
    policy = RuntimePolicy(clock=_FakeClock())
    snap = policy.pause_next_request()
    assert snap["mode"] == "paused"
    assert snap["pause_next_request"] is True

    assert policy.should_bypass(consume=False) is True
    assert policy.should_bypass(consume=True) is True
    assert policy.should_bypass(consume=True) is False
    assert policy.snapshot()["mode"] == "enforce"


def test_resume_clears_timed_and_one_shot_pause() -> None:
    policy = RuntimePolicy(clock=_FakeClock())
    policy.pause(300)
    assert policy.resume()["mode"] == "enforce"
    assert policy.should_bypass() is False

    policy.pause_next_request()
    assert policy.resume()["mode"] == "enforce"
    assert policy.should_bypass() is False


def test_pending_and_allow_once_lifecycle() -> None:
    clock = _FakeClock()
    policy = RuntimePolicy(clock=clock)

    item = policy.record_pending(
        sha256="abcdef0123456789" * 4,
        kind="image",
        reason="redacted",
        route="/v1/messages",
        categories=["AWS_KEY", "AWS_KEY"],
    )
    # Deduplicates by (sha256, kind)
    item2 = policy.record_pending(
        sha256="abcdef0123456789" * 4,
        kind="image",
        reason="redacted",
        route="/v1/messages",
        categories=["AWS_KEY"],
    )
    assert item.id == item2.id

    pending = policy.list_pending()
    assert len(pending) == 1
    assert pending[0]["sha256_prefix"] == "abcdef012345"
    assert pending[0]["categories"] == ["AWS_KEY"]

    allowed = policy.allow_once(item.id, ttl_seconds=60)
    assert allowed is not None
    assert policy.list_pending() == []
    assert policy.snapshot()["allow_once_active_count"] == 1

    # Consumed once
    assert policy.consume_allow_once("abcdef0123456789" * 4) is True
    assert policy.consume_allow_once("abcdef0123456789" * 4) is False


def test_pending_and_allow_once_expire() -> None:
    clock = _FakeClock()
    policy = RuntimePolicy(clock=clock)

    item = policy.record_pending(sha256="a" * 64, kind="image", reason="blocked", ttl_seconds=10)
    clock.advance(11)
    assert policy.list_pending() == []
    assert policy.allow_once(item.id) is None

    item2 = policy.record_pending(sha256="b" * 64, kind="image", reason="blocked", ttl_seconds=10)
    assert policy.allow_once(item2.id, ttl_seconds=5) is not None
    clock.advance(6)
    assert policy.consume_allow_once("b" * 64) is False


def test_dismiss_pending() -> None:
    policy = RuntimePolicy(clock=_FakeClock())
    item = policy.record_pending(sha256="c" * 64, kind="image", reason="redacted")
    assert policy.dismiss_pending(item.id) is True
    assert policy.dismiss_pending(item.id) is False
    assert policy.list_pending() == []
