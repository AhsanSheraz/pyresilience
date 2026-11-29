"""Tests for framework integrations (contrib modules)."""

from __future__ import annotations

import threading
import types
from typing import Any, Callable, Optional

import pytest

from pyresilience._exceptions import ResilienceTimeoutError
from pyresilience._types import (
    CacheConfig,
    CircuitBreakerConfig,
    CircuitState,
    FallbackConfig,
    ResilienceConfig,
    ResilienceEvent,
    RetryConfig,
    TimeoutConfig,
)


class _FakeHttpResponse:
    """Stands in for django.http.HttpResponse and keeps what it was given."""

    def __init__(self, content: bytes = b"", status: int = 200, content_type: str = "") -> None:
        self.content = content
        self.status_code = status
        self.content_type = content_type


def _django_middleware(
    monkeypatch: pytest.MonkeyPatch,
    config: ResilienceConfig,
    get_response: Callable[[object], object],
) -> Any:
    """Build the Django middleware with *config* in place of Django settings."""
    from pyresilience.contrib.django import ResilientMiddleware

    monkeypatch.setattr(ResilientMiddleware, "_load_config", staticmethod(lambda: config))
    return ResilientMiddleware(get_response)


def _request(method: Optional[str]) -> Any:
    """A request object that only carries its HTTP method."""
    return types.SimpleNamespace(method=method)


class TestFastapiIntegration:
    def test_resilient_dependency_creation(self) -> None:
        from pyresilience.contrib.fastapi import ResilientDependency, resilient_dependency

        config = ResilienceConfig(retry=RetryConfig(max_attempts=2))
        dep = resilient_dependency(config)
        assert isinstance(dep, ResilientDependency)
        assert dep.config is config

    async def test_resilient_dependency_call_returns_self(self) -> None:
        from pyresilience.contrib.fastapi import ResilientDependency

        config = ResilienceConfig()
        dep = ResilientDependency(config)
        result = await dep()
        assert result is dep

    async def test_resilient_dependency_executes_function(self) -> None:
        from pyresilience.contrib.fastapi import ResilientDependency

        config = ResilienceConfig(retry=RetryConfig(max_attempts=1))
        dep = ResilientDependency(config)

        async def my_func(x: int) -> int:
            return x * 2

        result = await dep.call(my_func, 5)
        assert result == 10

    async def test_resilient_dependency_accepts_a_callable_without_a_name(self) -> None:
        import functools

        from pyresilience.contrib.fastapi import ResilientDependency

        events: list[Any] = []
        dep = ResilientDependency(ResilienceConfig(listeners=[events.append]))

        async def my_func(x: int) -> int:
            return x * 2

        assert await dep.call(functools.partial(my_func, 5)) == 10
        assert events[-1].function_name == "partial"
        assert await dep.call(my_func, 5) == 10
        assert events[-1].function_name == "my_func"

    async def test_resilient_dependency_caches_per_function(self) -> None:
        from pyresilience.contrib.fastapi import ResilientDependency

        dep = ResilientDependency(ResilienceConfig(cache=CacheConfig()))
        runs: list[str] = []

        async def charge(amount: int) -> str:
            runs.append("charge")
            return f"charged-{amount}"

        async def refund(amount: int) -> str:
            runs.append("refund")
            return f"refunded-{amount}"

        assert await dep.call(charge, 5) == "charged-5"
        assert await dep.call(refund, 5) == "refunded-5"  # not the cached result of charge(5)
        assert await dep.call(charge, 5) == "charged-5"
        assert runs == ["charge", "refund"]

    async def test_resilient_dependency_with_retry(self) -> None:
        from pyresilience.contrib.fastapi import ResilientDependency

        config = ResilienceConfig(retry=RetryConfig(max_attempts=3, delay=0.01))
        dep = ResilientDependency(config)
        call_count = 0

        async def flaky() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError("fail")
            return "ok"

        result = await dep.call(flaky)
        assert result == "ok"
        assert call_count == 3

    async def test_middleware_passes_non_http(self) -> None:
        from pyresilience.contrib.fastapi import ResilientMiddleware

        called = False

        async def app(scope: dict, receive: object, send: object) -> None:
            nonlocal called
            called = True

        middleware = ResilientMiddleware(app, config=ResilienceConfig())
        await middleware({"type": "websocket"}, None, None)
        assert called is True

    async def test_middleware_wraps_http(self) -> None:
        from pyresilience.contrib.fastapi import ResilientMiddleware

        called = False

        async def app(scope: dict, receive: object, send: object) -> None:
            nonlocal called
            called = True

        middleware = ResilientMiddleware(app, config=ResilienceConfig())
        await middleware({"type": "http"}, None, None)
        assert called is True

    async def test_middleware_default_config(self) -> None:
        from pyresilience.contrib.fastapi import ResilientMiddleware

        async def app(scope: dict, receive: object, send: object) -> None:
            pass

        middleware = ResilientMiddleware(app)
        assert middleware.config is not None


class TestDjangoIntegration:
    def test_resilient_view_decorator(self) -> None:
        from pyresilience.contrib.django import resilient_view

        @resilient_view(
            retry=RetryConfig(max_attempts=1),
            timeout=TimeoutConfig(seconds=30),
        )
        def my_view(request: object) -> str:
            return "ok"

        assert my_view(None) == "ok"
        assert my_view.__name__ == "my_view"

    def test_resilient_view_with_circuit_breaker(self) -> None:
        from pyresilience.contrib.django import resilient_view

        @resilient_view(circuit_breaker=CircuitBreakerConfig(failure_threshold=5))
        def my_view(request: object) -> str:
            return "ok"

        assert my_view(None) == "ok"

    def test_middleware_init(self) -> None:
        from pyresilience.contrib.django import ResilientMiddleware

        def get_response(request: object) -> str:
            return "response"

        middleware = ResilientMiddleware(get_response)
        assert middleware.get_response is get_response

    def test_middleware_call(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def get_response(request: object) -> str:
            return "response"

        middleware = _django_middleware(monkeypatch, ResilienceConfig(), get_response)
        result = middleware("fake_request")
        assert result == "response"

    def test_middleware_accepts_get_response_without_a_name(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class Handler:
            """Like the wrapper Django passes under ASGI: callable, but no ``__name__``."""

            def __call__(self, request: object) -> str:
                return "response"

        events: list[ResilienceEvent] = []
        handler = Handler()
        assert not hasattr(handler, "__name__")
        middleware = _django_middleware(
            monkeypatch, ResilienceConfig(listeners=[events.append]), handler
        )

        assert middleware(_request("GET")) == "response"
        assert [event.function_name for event in events] == ["get_response"]

    def test_middleware_load_config_no_django(self) -> None:
        from unittest import mock

        from pyresilience.contrib.django import ResilientMiddleware

        with mock.patch.dict("sys.modules", {"django": None, "django.conf": None}):
            config = ResilientMiddleware._load_config()
        assert config.retry is None
        assert config.timeout is None
        assert config.circuit_breaker is None

    def test_middleware_load_config_with_settings(self) -> None:
        from unittest import mock

        mock_load = mock.patch("pyresilience.contrib.django.ResilientMiddleware._load_config")
        with mock_load as patched:
            patched.return_value = ResilienceConfig(
                timeout=TimeoutConfig(seconds=15),
                circuit_breaker=CircuitBreakerConfig(failure_threshold=3, recovery_timeout=45),
                retry=RetryConfig(max_attempts=2, delay=0.5),
            )
            config = patched()
            assert config.timeout is not None
            assert config.timeout.seconds == 15
            assert config.circuit_breaker is not None
            assert config.retry is not None


class TestFlaskIntegration:
    def test_resilient_route_decorator(self) -> None:
        from pyresilience.contrib.flask import resilient_route

        @resilient_route(
            retry=RetryConfig(max_attempts=1),
            timeout=TimeoutConfig(seconds=30),
        )
        def my_view() -> str:
            return "ok"

        assert my_view() == "ok"
        assert my_view.__name__ == "my_view"

    def test_resilient_route_with_circuit_breaker(self) -> None:
        from pyresilience.contrib.flask import resilient_route

        @resilient_route(circuit_breaker=CircuitBreakerConfig(failure_threshold=5))
        def my_view() -> str:
            return "ok"

        assert my_view() == "ok"

    def test_resilience_extension_without_app(self) -> None:
        from pyresilience.contrib.flask import Resilience

        ext = Resilience()
        with pytest.raises(RuntimeError, match="not initialized"):
            _ = ext.executor

    def test_resilience_extension_call(self) -> None:
        from pyresilience.contrib.flask import Resilience

        mock_app = type("App", (), {"extensions": {}})()

        ext = Resilience(mock_app, config=ResilienceConfig())
        result = ext.call(lambda: "hello")
        assert result == "hello"

    def test_resilience_extension_call_accepts_a_callable_without_a_name(self) -> None:
        import functools

        from pyresilience.contrib.flask import Resilience

        events: list[Any] = []
        mock_app = type("App", (), {"extensions": {}})()
        ext = Resilience(mock_app, config=ResilienceConfig(listeners=[events.append]))

        def double(x: int) -> int:
            return x * 2

        assert ext.call(functools.partial(double, 5)) == 10
        assert events[-1].function_name == "partial"
        assert ext.call(double, 5) == 10
        assert events[-1].function_name == "double"  # the bare name, not the qualified one

    def test_resilience_extension_call_caches_per_function(self) -> None:
        from pyresilience.contrib.flask import Resilience

        mock_app = type("App", (), {"extensions": {}})()
        ext = Resilience(mock_app, config=ResilienceConfig(cache=CacheConfig()))
        runs: list[str] = []

        def first() -> str:
            runs.append("first")
            return "A"

        def second() -> str:
            runs.append("second")
            return "B"

        assert ext.call(first) == "A"
        assert ext.call(second) == "B"  # not the cached result of first()
        assert ext.call(first) == "A"
        assert runs == ["first", "second"]

    def test_resilience_extension_init_app(self) -> None:
        from pyresilience.contrib.flask import Resilience

        mock_app = type("App", (), {"extensions": {}})()

        ext = Resilience()
        ext.init_app(mock_app, config=ResilienceConfig(timeout=TimeoutConfig(seconds=10)))
        assert "pyresilience" in mock_app.extensions
        assert ext.executor is not None

    def test_resilience_extension_default_config(self) -> None:
        from pyresilience.contrib.flask import Resilience

        mock_app = type("App", (), {"extensions": {}})()

        ext = Resilience()
        ext.init_app(mock_app)  # No config — should use default
        assert ext.executor is not None

    def test_init_app_registers_no_request_hook(self) -> None:
        from pyresilience.contrib.flask import Resilience

        hooks: list[object] = []
        mock_app = type(
            "App", (), {"before_request": lambda self, f: hooks.append(f), "extensions": {}}
        )()

        ext = Resilience()
        ext.init_app(mock_app, config=ResilienceConfig(timeout=TimeoutConfig(seconds=10)))
        assert hooks == []
        assert mock_app.extensions["pyresilience"] is ext


class TestDjangoConfigNaming:
    def test_max_attempts_takes_precedence(self) -> None:
        """Verify max_attempts is the primary config key."""
        from unittest import mock

        from pyresilience.contrib.django import ResilientMiddleware

        with mock.patch.dict(
            "pyresilience.contrib.django.__builtins__",
            {},
            clear=False,
        ):
            # Simulate Django settings with max_attempts
            settings_mod = type("Settings", (), {"PYRESILIENCE_CONFIG": {"max_attempts": 5}})()
            with (
                mock.patch("pyresilience.contrib.django.settings", settings_mod, create=True),
                mock.patch(
                    "pyresilience.contrib.django.ResilientMiddleware._load_config"
                ) as mock_load,
            ):
                from pyresilience._types import ResilienceConfig, RetryConfig

                config = ResilienceConfig()
                config.retry = RetryConfig(max_attempts=5)
                mock_load.return_value = config
                mw = ResilientMiddleware(lambda r: r)
                executor = mw._get_executor()
                assert executor._max_attempts == 5


class TestDjangoLoadConfig:
    def test_load_config_with_all_settings(self) -> None:
        """Test Django _load_config with all settings keys."""
        from unittest import mock

        from pyresilience.contrib.django import ResilientMiddleware

        mock_settings = mock.MagicMock()
        mock_settings.PYRESILIENCE_CONFIG = {
            "timeout_seconds": 15,
            "circuit_failure_threshold": 5,
            "circuit_recovery_seconds": 45,
            "max_retries": 3,
            "retry_delay": 0.5,
        }

        with (
            mock.patch("pyresilience.contrib.django.settings", mock_settings, create=True),
            mock.patch.dict(
                "sys.modules",
                {"django": mock.MagicMock(), "django.conf": mock.MagicMock()},
            ),
        ):
            import sys

            sys.modules["django.conf"].settings = mock_settings
            config = ResilientMiddleware._load_config()

        assert config.timeout is not None
        assert config.timeout.seconds == 15
        assert config.circuit_breaker is not None
        assert config.circuit_breaker.failure_threshold == 5
        assert config.retry is not None
        assert config.retry.max_attempts == 3


class TestFastapiMiddleware503:
    @pytest.mark.asyncio
    async def test_middleware_circuit_open_sends_503(self) -> None:
        """Test middleware sends 503 when circuit is open."""
        from pyresilience._types import CircuitBreakerConfig, ResilienceConfig
        from pyresilience.contrib.fastapi import ResilientMiddleware

        config = ResilienceConfig(
            circuit_breaker=CircuitBreakerConfig(failure_threshold=1, recovery_timeout=60),
        )

        call_count = 0

        async def failing_app(scope: dict, receive: object, send: object) -> None:
            nonlocal call_count
            call_count += 1
            raise ValueError("fail")

        middleware = ResilientMiddleware(failing_app, config=config)

        sent_messages: list[dict] = []

        async def mock_send(msg: dict) -> None:
            sent_messages.append(msg)

        with pytest.raises(ValueError):
            await middleware({"type": "http"}, None, mock_send)

        await middleware({"type": "http"}, None, mock_send)
        assert len(sent_messages) == 2
        assert sent_messages[0]["status"] == 503

    @pytest.mark.asyncio
    async def test_middleware_non_circuit_error_reraises(self) -> None:
        """Test non-circuit RuntimeError re-raises."""
        from pyresilience.contrib.fastapi import ResilientMiddleware

        async def error_app(scope: dict, receive: object, send: object) -> None:
            raise RuntimeError("something else")

        middleware = ResilientMiddleware(error_app)

        with pytest.raises(RuntimeError, match="something else"):
            await middleware({"type": "http"}, None, None)


class TestFastapiMiddlewareRejects:
    """The middleware cannot send a stored or fallback value as a response."""

    @staticmethod
    async def _app(scope: dict, receive: object, send: object) -> None:
        pass

    def test_cache_is_rejected(self) -> None:
        from pyresilience.contrib.fastapi import ResilientMiddleware

        with pytest.raises(
            ValueError,
            match="does not support cache=: it wraps the whole ASGI call, "
            "so a stored or fallback value cannot be sent as a response",
        ):
            ResilientMiddleware(self._app, config=ResilienceConfig(cache=CacheConfig()))

    def test_fallback_is_rejected(self) -> None:
        from pyresilience.contrib.fastapi import ResilientMiddleware

        with pytest.raises(ValueError, match="does not support fallback="):
            ResilientMiddleware(
                self._app, config=ResilienceConfig(fallback=FallbackConfig(handler="x"))
            )

    def test_retry_is_accepted(self) -> None:
        from pyresilience.contrib.fastapi import ResilientMiddleware

        config = ResilienceConfig(retry=RetryConfig(max_attempts=2))
        assert ResilientMiddleware(self._app, config=config).config is config


class TestDjangoLoadConfigMaxAttempts:
    def test_load_config_with_max_attempts(self) -> None:
        """Test Django config with max_attempts (non-deprecated path)."""
        from unittest import mock

        from pyresilience.contrib.django import ResilientMiddleware

        mock_settings = mock.MagicMock()
        mock_settings.PYRESILIENCE_CONFIG = {
            "max_attempts": 4,
            "retry_delay": 0.2,
        }

        with (
            mock.patch("pyresilience.contrib.django.settings", mock_settings, create=True),
            mock.patch.dict(
                "sys.modules",
                {"django": mock.MagicMock(), "django.conf": mock.MagicMock()},
            ),
        ):
            import sys

            sys.modules["django.conf"].settings = mock_settings
            config = ResilientMiddleware._load_config()

        assert config.retry is not None
        assert config.retry.max_attempts == 4
        assert config.retry.delay == 0.2


class TestDjangoMiddlewareFailures:
    """Django never raises out of get_response: a failed view comes back as a 5xx response."""

    @staticmethod
    def _view(
        *statuses: int,
    ) -> tuple[Callable[[object], _FakeHttpResponse], list[_FakeHttpResponse]]:
        """A get_response answering with *statuses* in turn; the last one repeats."""
        sent: list[_FakeHttpResponse] = []

        def get_response(request: object) -> _FakeHttpResponse:
            status = statuses[min(len(sent), len(statuses) - 1)]
            sent.append(_FakeHttpResponse(status=status))
            return sent[-1]

        return get_response, sent

    @staticmethod
    def _fake_django_http() -> Any:
        """Make ``from django.http import HttpResponse`` give the fake response class."""
        from unittest import mock

        fake = types.ModuleType("django.http")
        fake.HttpResponse = _FakeHttpResponse  # type: ignore[attr-defined]
        return mock.patch.dict("sys.modules", {"django.http": fake})

    def test_5xx_response_is_retried_until_the_view_succeeds(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        get_response, sent = self._view(500, 500, 200)
        config = ResilienceConfig(retry=RetryConfig(max_attempts=3, delay=0))
        middleware = _django_middleware(monkeypatch, config, get_response)

        assert middleware("request").status_code == 200
        assert len(sent) == 3

    def test_last_5xx_response_is_returned_when_retries_run_out(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        get_response, sent = self._view(503)
        config = ResilienceConfig(retry=RetryConfig(max_attempts=2, delay=0))
        middleware = _django_middleware(monkeypatch, config, get_response)

        result = middleware("request")
        assert len(sent) == 2
        assert result is sent[1]

    def test_open_circuit_answers_503(self, monkeypatch: pytest.MonkeyPatch) -> None:
        get_response, sent = self._view(502)
        config = ResilienceConfig(
            circuit_breaker=CircuitBreakerConfig(failure_threshold=2, recovery_timeout=60)
        )
        middleware = _django_middleware(monkeypatch, config, get_response)

        assert [middleware("request").status_code for _ in range(2)] == [502, 502]
        with self._fake_django_http():
            rejected = middleware("request")
        assert len(sent) == 2
        assert isinstance(rejected, _FakeHttpResponse)
        assert rejected.status_code == 503
        assert rejected.content == b'{"detail":"Service temporarily unavailable"}'
        assert rejected.content_type == "application/json"

    def test_circuit_opening_between_retries_answers_503(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        get_response, sent = self._view(500)
        config = ResilienceConfig(
            retry=RetryConfig(max_attempts=3, delay=0),
            circuit_breaker=CircuitBreakerConfig(failure_threshold=2, recovery_timeout=60),
        )
        middleware = _django_middleware(monkeypatch, config, get_response)

        with self._fake_django_http():
            rejected = middleware("request")
        assert rejected.status_code == 503
        assert len(sent) == 2

    def test_response_below_500_is_not_a_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        get_response, sent = self._view(404)
        config = ResilienceConfig(
            retry=RetryConfig(max_attempts=3, delay=0),
            circuit_breaker=CircuitBreakerConfig(failure_threshold=1),
        )
        middleware = _django_middleware(monkeypatch, config, get_response)

        assert [middleware("request") for _ in range(2)] == sent
        assert [response.status_code for response in sent] == [404, 404]
        assert middleware._get_executor()._circuit_breaker.state is CircuitState.CLOSED

    def test_error_raised_by_get_response_propagates(self, monkeypatch: pytest.MonkeyPatch) -> None:
        error = ValueError("boom")
        calls = 0

        def get_response(request: object) -> object:
            nonlocal calls
            calls += 1
            raise error

        config = ResilienceConfig(circuit_breaker=CircuitBreakerConfig(failure_threshold=5))
        middleware = _django_middleware(monkeypatch, config, get_response)

        with pytest.raises(ValueError, match="boom") as caught:
            middleware("request")
        assert caught.value is error
        assert calls == 1

    def test_timeout_on_every_attempt_propagates(self, monkeypatch: pytest.MonkeyPatch) -> None:
        release = threading.Event()
        calls: list[object] = []

        def get_response(request: object) -> _FakeHttpResponse:
            calls.append(request)
            release.wait(10)
            return _FakeHttpResponse()

        config = ResilienceConfig(
            retry=RetryConfig(max_attempts=2, delay=0),
            timeout=TimeoutConfig(seconds=0.2),
        )
        middleware = _django_middleware(monkeypatch, config, get_response)

        try:
            with pytest.raises(ResilienceTimeoutError):
                middleware(_request("GET"))
        finally:
            release.set()
        assert len(calls) == 2


class TestDjangoMiddlewareMethods:
    """Only GET, HEAD and OPTIONS are retried; every method shares one circuit breaker."""

    @pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "get", "Options", None])
    def test_safe_method_is_retried_until_the_view_succeeds(
        self, monkeypatch: pytest.MonkeyPatch, method: Optional[str]
    ) -> None:
        get_response, sent = TestDjangoMiddlewareFailures._view(500, 500, 200)
        config = ResilienceConfig(retry=RetryConfig(max_attempts=3, delay=0))
        middleware = _django_middleware(monkeypatch, config, get_response)

        assert middleware(_request(method)).status_code == 200
        assert len(sent) == 3

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "post"])
    def test_other_method_runs_the_view_once_and_returns_its_5xx_response(
        self, monkeypatch: pytest.MonkeyPatch, method: str
    ) -> None:
        get_response, sent = TestDjangoMiddlewareFailures._view(500, 200)
        config = ResilienceConfig(retry=RetryConfig(max_attempts=3, delay=0))
        middleware = _django_middleware(monkeypatch, config, get_response)

        result = middleware(_request(method))
        assert len(sent) == 1
        assert result is sent[0]
        assert result.status_code == 500

    def test_other_method_is_not_retried_after_a_timeout(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        release = threading.Event()
        calls: list[object] = []

        def get_response(request: object) -> _FakeHttpResponse:
            calls.append(request)
            release.wait(10)
            return _FakeHttpResponse()

        config = ResilienceConfig(
            retry=RetryConfig(max_attempts=3, delay=0),
            timeout=TimeoutConfig(seconds=0.2),
        )
        middleware = _django_middleware(monkeypatch, config, get_response)

        try:
            with pytest.raises(ResilienceTimeoutError):
                middleware(_request("POST"))
        finally:
            release.set()
        assert len(calls) == 1

    def test_other_method_is_not_retried_after_an_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = 0

        def get_response(request: object) -> object:
            nonlocal calls
            calls += 1
            raise ValueError("boom")

        config = ResilienceConfig(retry=RetryConfig(max_attempts=3, delay=0))
        middleware = _django_middleware(monkeypatch, config, get_response)

        with pytest.raises(ValueError, match="boom"):
            middleware(_request("POST"))
        assert calls == 1

    def test_failures_of_other_methods_open_the_circuit_for_every_method(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        get_response, sent = TestDjangoMiddlewareFailures._view(500)
        config = ResilienceConfig(
            retry=RetryConfig(max_attempts=3, delay=0),
            circuit_breaker=CircuitBreakerConfig(failure_threshold=2, recovery_timeout=60),
        )
        middleware = _django_middleware(monkeypatch, config, get_response)

        assert [middleware(_request("POST")).status_code for _ in range(2)] == [500, 500]
        assert len(sent) == 2
        with TestDjangoMiddlewareFailures._fake_django_http():
            rejected = [middleware(_request(method)) for method in ("GET", "POST")]
        assert [response.status_code for response in rejected] == [503, 503]
        assert len(sent) == 2

    def test_without_retries_one_executor_serves_every_method(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = ResilienceConfig(timeout=TimeoutConfig(seconds=5))
        middleware = _django_middleware(monkeypatch, config, lambda request: request)

        assert middleware._get_executor(retry=False) is middleware._get_executor()

    def test_executors_built_by_another_thread_are_used(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pyresilience._executor import _SyncExecutor

        loads = 0

        def load_config() -> ResilienceConfig:
            nonlocal loads
            loads += 1
            return ResilienceConfig()

        middleware = _django_middleware(monkeypatch, ResilienceConfig(), lambda request: request)
        monkeypatch.setattr(type(middleware), "_load_config", staticmethod(load_config))
        built = _SyncExecutor(ResilienceConfig())

        class LateLock:
            """A lock that was held by a thread that built the executors meanwhile."""

            def __enter__(self) -> None:
                middleware._executors = (built, built)

            def __exit__(self, *exc_info: object) -> None:
                return None

        middleware._lock = LateLock()

        assert middleware._get_executor() is built
        assert loads == 0
