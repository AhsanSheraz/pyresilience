"""Tests for the result cache while the primary function is cooling down."""

from __future__ import annotations

from typing import Any

from pyresilience import (
    CacheConfig,
    EventType,
    FallbackConfig,
    ResilienceConfig,
    ResilienceEvent,
    ResilienceRegistry,
    resilient,
)

COOLDOWN = {"cooldown": 30.0, "cooldown_threshold": 1}


class Backup:
    """An alternative that counts its calls."""

    __name__ = "backup"

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, prompt: str) -> str:
        self.calls += 1
        return f"backup: {prompt}"


class Flaky:
    """An alternative that answers until the test switches it off."""

    __name__ = "flaky"

    def __init__(self) -> None:
        self.down = False

    def __call__(self, prompt: str) -> str:
        if self.down:
            raise ConnectionError("backup is down")
        return f"backup: {prompt}"


def _types(events: list[ResilienceEvent]) -> list[EventType]:
    return [event.event_type for event in events]


class TestCacheDuringCooldownSync:
    def test_cached_result_is_served_while_the_primary_cools_down(self) -> None:
        backup = Backup()
        events: list[ResilienceEvent] = []

        @resilient(
            cache=CacheConfig(),
            fallback=FallbackConfig(alternatives=[backup], **COOLDOWN),
            listeners=[events.append],
        )
        def primary(prompt: str) -> str:
            if prompt == "bad":
                raise ConnectionError("primary is down")
            return f"primary: {prompt}"

        assert primary("good") == "primary: good"
        assert primary("bad") == "backup: bad"  # the cooldown starts here
        events.clear()

        assert primary("good") == "primary: good"
        assert backup.calls == 1
        assert _types(events) == [EventType.CACHE_HIT]

    def test_uncached_call_goes_to_the_alternative(self) -> None:
        backup = Backup()
        events: list[ResilienceEvent] = []

        @resilient(
            cache=CacheConfig(),
            fallback=FallbackConfig(alternatives=[backup], **COOLDOWN),
            listeners=[events.append],
        )
        def primary(prompt: str) -> str:
            if prompt == "bad":
                raise ConnectionError("primary is down")
            return f"primary: {prompt}"

        assert primary("bad") == "backup: bad"
        events.clear()

        assert primary("new") == "backup: new"
        assert _types(events) == [EventType.CACHE_MISS, EventType.FALLBACK_USED]

    def test_works_without_listeners(self) -> None:
        backup = Backup()

        @resilient(cache=CacheConfig(), fallback=FallbackConfig(alternatives=[backup], **COOLDOWN))
        def primary(prompt: str) -> str:
            if prompt == "bad":
                raise ConnectionError("primary is down")
            return f"primary: {prompt}"

        assert primary("good") == "primary: good"
        assert primary("bad") == "backup: bad"
        assert primary("good") == "primary: good"
        assert primary("new") == "backup: new"
        assert backup.calls == 2

    def test_cache_is_checked_once_while_the_primary_is_healthy(self) -> None:
        events: list[ResilienceEvent] = []

        @resilient(
            cache=CacheConfig(),
            fallback=FallbackConfig(alternatives=[Backup()], **COOLDOWN),
            listeners=[events.append],
        )
        def primary(prompt: str) -> str:
            return f"primary: {prompt}"

        assert primary("good") == "primary: good"
        assert _types(events).count(EventType.CACHE_MISS) == 1

    def test_one_miss_is_reported_when_the_primary_is_called_after_all(self) -> None:
        backup = Flaky()
        events: list[ResilienceEvent] = []

        @resilient(
            cache=CacheConfig(),
            fallback=FallbackConfig(alternatives=[backup], **COOLDOWN),
            listeners=[events.append],
        )
        def primary(prompt: str) -> str:
            if prompt == "bad":
                raise ConnectionError("primary is down")
            return f"primary: {prompt}"

        assert primary("bad") == "backup: bad"  # the cooldown starts here
        backup.down = True
        events.clear()

        # The backup fails too, so the cooling primary is called after all
        assert primary("new") == "primary: new"
        assert _types(events).count(EventType.CACHE_MISS) == 1

    def test_uncached_call_goes_to_the_handler(self) -> None:
        events: list[ResilienceEvent] = []

        @resilient(
            cache=CacheConfig(),
            fallback=FallbackConfig(handler=lambda exc: "handled", **COOLDOWN),
            listeners=[events.append],
        )
        def primary(prompt: str) -> str:
            if prompt == "bad":
                raise ConnectionError("primary is down")
            return f"primary: {prompt}"

        assert primary("bad") == "handled"
        events.clear()

        assert primary("new") == "handled"
        assert _types(events) == [EventType.CACHE_MISS, EventType.FALLBACK_USED]


class TestCacheDuringCooldownAsync:
    async def test_cached_result_is_served_while_the_primary_cools_down(self) -> None:
        backup = Backup()
        events: list[ResilienceEvent] = []

        @resilient(
            cache=CacheConfig(),
            fallback=FallbackConfig(alternatives=[backup], **COOLDOWN),
            listeners=[events.append],
        )
        async def primary(prompt: str) -> str:
            if prompt == "bad":
                raise ConnectionError("primary is down")
            return f"primary: {prompt}"

        assert await primary("good") == "primary: good"
        assert await primary("bad") == "backup: bad"
        events.clear()

        assert await primary("good") == "primary: good"
        assert backup.calls == 1
        assert _types(events) == [EventType.CACHE_HIT]

    async def test_uncached_call_goes_to_the_alternative(self) -> None:
        backup = Backup()
        events: list[ResilienceEvent] = []

        @resilient(
            cache=CacheConfig(),
            fallback=FallbackConfig(alternatives=[backup], **COOLDOWN),
            listeners=[events.append],
        )
        async def primary(prompt: str) -> str:
            if prompt == "bad":
                raise ConnectionError("primary is down")
            return f"primary: {prompt}"

        assert await primary("bad") == "backup: bad"
        events.clear()

        assert await primary("new") == "backup: new"
        assert _types(events) == [EventType.CACHE_MISS, EventType.FALLBACK_USED]

    async def test_works_without_listeners(self) -> None:
        backup = Backup()

        @resilient(cache=CacheConfig(), fallback=FallbackConfig(alternatives=[backup], **COOLDOWN))
        async def primary(prompt: str) -> str:
            if prompt == "bad":
                raise ConnectionError("primary is down")
            return f"primary: {prompt}"

        assert await primary("good") == "primary: good"
        assert await primary("bad") == "backup: bad"
        assert await primary("good") == "primary: good"
        assert await primary("new") == "backup: new"
        assert backup.calls == 2

    async def test_cache_is_checked_once_while_the_primary_is_healthy(self) -> None:
        events: list[ResilienceEvent] = []

        @resilient(
            cache=CacheConfig(),
            fallback=FallbackConfig(alternatives=[Backup()], **COOLDOWN),
            listeners=[events.append],
        )
        async def primary(prompt: str) -> Any:
            return f"primary: {prompt}"

        assert await primary("good") == "primary: good"
        assert _types(events).count(EventType.CACHE_MISS) == 1

    async def test_one_miss_is_reported_when_the_primary_is_called_after_all(self) -> None:
        backup = Flaky()
        events: list[ResilienceEvent] = []

        @resilient(
            cache=CacheConfig(),
            fallback=FallbackConfig(alternatives=[backup], **COOLDOWN),
            listeners=[events.append],
        )
        async def primary(prompt: str) -> str:
            if prompt == "bad":
                raise ConnectionError("primary is down")
            return f"primary: {prompt}"

        assert await primary("bad") == "backup: bad"
        backup.down = True
        events.clear()

        assert await primary("new") == "primary: new"
        assert _types(events).count(EventType.CACHE_MISS) == 1

    async def test_uncached_call_goes_to_the_handler(self) -> None:
        events: list[ResilienceEvent] = []

        @resilient(
            cache=CacheConfig(),
            fallback=FallbackConfig(handler=lambda exc: "handled", **COOLDOWN),
            listeners=[events.append],
        )
        async def primary(prompt: str) -> str:
            if prompt == "bad":
                raise ConnectionError("primary is down")
            return f"primary: {prompt}"

        assert await primary("bad") == "handled"
        events.clear()

        assert await primary("new") == "handled"
        assert _types(events) == [EventType.CACHE_MISS, EventType.FALLBACK_USED]


def _shared_registry(backup: Backup) -> ResilienceRegistry:
    """A registry whose name "llm" has a cache and a fallback with a cooldown."""
    registry = ResilienceRegistry()
    registry.register(
        "llm",
        ResilienceConfig(
            cache=CacheConfig(),
            fallback=FallbackConfig(alternatives=[backup], **COOLDOWN),
        ),
    )
    return registry


class TestCacheDuringCooldownPerFunctionSync:
    def test_cooldown_does_not_serve_the_cached_result_of_another_function(self) -> None:
        backup = Backup()
        registry = _shared_registry(backup)

        @registry.decorator("llm")
        def primary(prompt: str) -> str:
            if prompt == "bad":
                raise ConnectionError("primary is down")
            return f"primary: {prompt}"

        @registry.decorator("llm")
        def other(prompt: str) -> str:
            return f"other: {prompt}"

        assert primary("good") == "primary: good"
        assert primary("bad") == "backup: bad"  # the cooldown starts here
        assert other("good") == "backup: good"  # not what primary("good") cached
        assert primary("good") == "primary: good"  # its own entry is still served
        assert backup.calls == 2


class TestCacheDuringCooldownPerFunctionAsync:
    async def test_cooldown_does_not_serve_the_cached_result_of_another_function(self) -> None:
        backup = Backup()
        registry = _shared_registry(backup)

        @registry.decorator("llm")
        async def primary(prompt: str) -> str:
            if prompt == "bad":
                raise ConnectionError("primary is down")
            return f"primary: {prompt}"

        @registry.decorator("llm")
        async def other(prompt: str) -> str:
            return f"other: {prompt}"

        assert await primary("good") == "primary: good"
        assert await primary("bad") == "backup: bad"  # the cooldown starts here
        assert await other("good") == "backup: good"  # not what primary("good") cached
        assert await primary("good") == "primary: good"  # its own entry is still served
        assert backup.calls == 2
