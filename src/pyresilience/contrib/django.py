"""Django integration for pyresilience.

Provides middleware and a decorator for Django views. ``ResilientMiddleware``
describes how it treats responses, retries, request methods and ASGI.

Usage::

    # settings.py
    MIDDLEWARE = [
        ...
        'pyresilience.contrib.django.ResilientMiddleware',
    ]
    PYRESILIENCE_CONFIG = {
        'timeout_seconds': 30,
        'circuit_failure_threshold': 10,
        'circuit_recovery_seconds': 60,
    }

    # views.py
    from pyresilience.contrib.django import resilient_view
    from pyresilience import RetryConfig, TimeoutConfig

    @resilient_view(retry=RetryConfig(max_attempts=3), timeout=TimeoutConfig(seconds=10))
    def my_view(request):
        return JsonResponse(external_api.get_data())
"""

from __future__ import annotations

import dataclasses
import functools
import threading
from typing import Any, Callable, Optional, TypeVar

from pyresilience._exceptions import CircuitOpenError
from pyresilience._executor import _SyncExecutor
from pyresilience._parts import _build_parts
from pyresilience._types import (
    CircuitBreakerConfig,
    ResilienceConfig,
    RetryConfig,
    TimeoutConfig,
)

F = TypeVar("F", bound=Callable[..., Any])

# Methods a client may repeat without side effects; only these are retried
_RETRIED_METHODS = frozenset(("GET", "HEAD", "OPTIONS"))


class _ServerErrorResponse(Exception):  # noqa: N818
    """Carries a view response with status 500 or above through the executor as a failure."""

    def __init__(self, response: Any) -> None:
        super().__init__(f"view returned status {response.status_code}")
        self.response = response


class ResilientMiddleware:
    """Django middleware that wraps view execution with resilience patterns.

    A response with status 500 or above counts as a failure: the circuit breaker
    records it and it is retried, and the last one is returned once the retries run
    out. An open circuit is answered with a 503 response; any other error propagates
    and Django answers 500. Each retry runs the whole view again, so Django's error
    logging and error-reporting hooks fire once per attempt.

    Only GET, HEAD and OPTIONS requests are retried. Every other method runs the
    view once, whatever the failure (5xx response, timeout or any other error): a
    second run would repeat its side effects and would read an empty request body,
    because the first run has already consumed the body stream. The timeout and the
    circuit breaker apply to every method, and one circuit breaker per middleware
    instance counts the failures of all of them.

    Under ASGI the middleware runs in sync mode: Django calls it in a thread. With
    ``timeout_seconds`` set, the view then runs on a thread of the timeout pool, and
    an async view gets an event loop of its own for that request. Objects that
    belong to the server's event loop and are shared between requests (an
    ``httpx.AsyncClient``, an ``asyncio.Lock``, an async connection pool) fail
    there or wait until the timeout. ``timeout_seconds`` applies to every view: to
    use such objects, remove it from ``PYRESILIENCE_CONFIG`` and put the timeout on
    the views themselves, for example with ``@resilient(timeout=...)``.

    Configure via Django settings::

        PYRESILIENCE_CONFIG = {
            'timeout_seconds': 30,
            'circuit_failure_threshold': 10,
            'circuit_recovery_seconds': 60,
        }
    """

    def __init__(self, get_response: Callable[..., Any]) -> None:
        self.get_response = get_response
        self._lock = threading.Lock()
        # (executor with retries, executor without), built on the first request
        self._executors: Optional[tuple[_SyncExecutor, _SyncExecutor]] = None

    def _get_executor(self, retry: bool = True) -> _SyncExecutor:
        executors = self._executors
        if executors is None:
            with self._lock:
                executors = self._executors
                if executors is None:
                    config = self._load_config()
                    # Both executors get the same parts, so they share the circuit breaker
                    parts = _build_parts(config)
                    retrying = _SyncExecutor(config, shared=parts)
                    single = retrying
                    if config.retry is not None:
                        single = _SyncExecutor(
                            dataclasses.replace(config, retry=None), shared=parts
                        )
                    executors = self._executors = (retrying, single)
        return executors[0] if retry else executors[1]

    @staticmethod
    def _load_config() -> ResilienceConfig:
        try:
            from django.conf import settings  # type: ignore[import-not-found]

            user_config = getattr(settings, "PYRESILIENCE_CONFIG", {})
        except ImportError:
            user_config = {}

        config = ResilienceConfig()
        if "timeout_seconds" in user_config:
            config.timeout = TimeoutConfig(seconds=user_config["timeout_seconds"])
        if "circuit_failure_threshold" in user_config:
            config.circuit_breaker = CircuitBreakerConfig(
                failure_threshold=user_config["circuit_failure_threshold"],
                recovery_timeout=user_config.get("circuit_recovery_seconds", 30.0),
            )
        if "max_attempts" in user_config:
            config.retry = RetryConfig(
                max_attempts=user_config["max_attempts"],
                delay=user_config.get("retry_delay", 1.0),
            )
        elif "max_retries" in user_config:
            import warnings

            warnings.warn(
                "PYRESILIENCE_CONFIG key 'max_retries' is deprecated, use 'max_attempts' instead",
                DeprecationWarning,
                stacklevel=2,
            )
            config.retry = RetryConfig(
                max_attempts=user_config["max_retries"],
                delay=user_config.get("retry_delay", 1.0),
            )
        return config

    def __call__(self, request: Any) -> Any:
        # A request object without a method counts as GET
        method = str(getattr(request, "method", None) or "GET").upper()
        executor = self._get_executor(retry=method in _RETRIED_METHODS)
        # Under ASGI get_response is a wrapper object that has no __name__
        name = getattr(self.get_response, "__name__", "get_response")

        def view(req: Any) -> Any:
            response = self.get_response(req)
            # Django has already turned a view exception into a 5xx response here
            if getattr(response, "status_code", 0) >= 500:
                raise _ServerErrorResponse(response)
            return response

        # shortcut: sync-only middleware, so under ASGI a timeout moves an async view to
        # its own event loop; upgrade to an async-capable middleware when that hurts
        try:
            return executor.execute(view, name, request)
        except _ServerErrorResponse as exc:
            return exc.response
        except CircuitOpenError:
            return self._service_unavailable()

    @staticmethod
    def _service_unavailable() -> Any:
        """Build the 503 response for an open circuit."""
        from django.http import HttpResponse  # type: ignore[import-not-found]

        return HttpResponse(
            b'{"detail":"Service temporarily unavailable"}',
            status=503,
            content_type="application/json",
        )


def resilient_view(
    *,
    retry: Optional[RetryConfig] = None,
    timeout: Optional[TimeoutConfig] = None,
    circuit_breaker: Optional[CircuitBreakerConfig] = None,
) -> Callable[[F], F]:
    """Decorator to apply resilience patterns to a Django view.

    Usage::

        @resilient_view(retry=RetryConfig(max_attempts=3), timeout=TimeoutConfig(seconds=10))
        def my_view(request):
            data = external_api.get_data()
            return JsonResponse(data)
    """
    config = ResilienceConfig(
        retry=retry,
        timeout=timeout,
        circuit_breaker=circuit_breaker,
    )
    executor = _SyncExecutor(config)

    def decorator(view_func: F) -> F:
        @functools.wraps(view_func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            return executor.execute(view_func, view_func.__name__, *args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorator
