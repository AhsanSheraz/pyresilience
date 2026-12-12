"""Registry — centralized management of named resilience instances."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Callable, Optional, TypeVar

if TYPE_CHECKING:
    from pyresilience._parts import _Parts
    from pyresilience._types import ResilienceConfig

F = TypeVar("F", bound=Callable[..., Any])


class ResilienceRegistry:
    """Centralized registry for named resilience configurations.

    Allows sharing circuit breaker state, rate limiters, and other
    resilience components across multiple decorated functions. Sync and async
    functions registered under one name share the same circuit breaker, rate
    limits, retry budget and fallback cooldown state. Bulkhead slots and cached
    results stay separate per call style.

    Usage::

        registry = ResilienceRegistry()
        registry.register("payment-api", ResilienceConfig(
            retry=RetryConfig(max_attempts=3),
            circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
        ))

        @registry.decorator("payment-api")
        async def charge_card(amount: float) -> dict: ...

        @registry.decorator("payment-api")
        async def refund_card(amount: float) -> dict: ...

        # Both functions share the same circuit breaker state
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._configs: dict[str, ResilienceConfig] = {}
        self._executors: dict[str, Any] = {}
        # Stateful parts per name, shared by the sync and the async executor
        self._parts: dict[str, _Parts] = {}
        self._default_config: Optional[ResilienceConfig] = None

    def set_default(self, config: ResilienceConfig) -> None:
        """Set the default for future decorations of unregistered names."""
        with self._lock:
            if self._default_config is config:
                return
            self._default_config = config
            for name in tuple(self._parts):
                if name not in self._configs:
                    self._drop(name)

    def register(self, name: str, config: ResilienceConfig) -> None:
        """Register a named resilience configuration."""
        with self._lock:
            self._configs[name] = config
            # Drop cached executors and state so they are rebuilt with the new config
            self._drop(name)

    def get(self, name: str) -> Optional[ResilienceConfig]:
        """Get a registered config by name. Returns None if not found."""
        with self._lock:
            return self._configs.get(name)

    def get_or_default(self, name: str) -> ResilienceConfig:
        """Get a registered config, falling back to default."""
        with self._lock:
            config = self._configs.get(name)
            if config is not None:
                return config
            if self._default_config is not None:
                return self._default_config
            raise KeyError(f"No config registered for '{name}' and no default set")

    def _drop(self, name: str) -> None:
        """Forget the executors and shared state of a name. Caller holds the lock."""
        self._executors.pop(f"{name}:async", None)
        self._executors.pop(f"{name}:sync", None)
        self._parts.pop(name, None)

    def _get_executor(self, name: str, is_async: bool) -> Any:
        """Get or create a cached executor for a named config."""
        key = f"{name}:{'async' if is_async else 'sync'}"
        with self._lock:
            if key in self._executors:
                return self._executors[key]

            config = self._configs.get(name)
            if config is None:
                config = self._default_config
            if config is None:
                raise KeyError(f"No config registered for '{name}' and no default set")

            parts = self._parts.get(name)
            if parts is None:
                from pyresilience._parts import _build_parts

                parts = _build_parts(config, name)
                self._parts[name] = parts

            if is_async:
                from pyresilience._executor import _AsyncExecutor

                result: Any = _AsyncExecutor(config, shared=parts)
            else:
                from pyresilience._executor import _SyncExecutor

                result = _SyncExecutor(config, shared=parts)

            self._executors[key] = result
            return result

    def decorator(self, name: str) -> Callable[[F], F]:
        """Create a decorator that applies the named resilience config.

        Multiple functions decorated with the same name share the same
        circuit breaker, rate limiter, and other stateful components.
        """
        import functools
        import inspect

        def wrapper(func: F) -> F:
            if inspect.iscoroutinefunction(func):
                executor = self._get_executor(name, is_async=True)

                fn_name = func.__name__

                @functools.wraps(func)
                async def async_wrapped(*args: Any, **kwargs: Any) -> Any:
                    return await executor.execute(func, fn_name, *args, **kwargs)

                async_wrapped._executor = executor  # type: ignore[attr-defined]
                return async_wrapped  # type: ignore[return-value]
            else:
                executor = self._get_executor(name, is_async=False)
                fn_name = func.__name__

                @functools.wraps(func)
                def sync_wrapped(*args: Any, **kwargs: Any) -> Any:
                    return executor.execute(func, fn_name, *args, **kwargs)

                sync_wrapped._executor = executor  # type: ignore[attr-defined]
                return sync_wrapped  # type: ignore[return-value]

        return wrapper

    def get_executor(self, name: str) -> Any:
        """Get a cached executor for a named config, if one exists.

        Checks both sync and async executors. Returns None if no executor
        has been created yet for this name.
        """
        with self._lock:
            return self._executors.get(f"{name}:sync") or self._executors.get(f"{name}:async")

    @property
    def names(self) -> list[str]:
        """List all registered config names."""
        with self._lock:
            return list(self._configs.keys())

    def unregister(self, name: str) -> bool:
        """Remove a named config. Returns True if it existed."""
        with self._lock:
            existed = name in self._configs
            self._configs.pop(name, None)
            self._drop(name)
            return existed

    def clear(self) -> None:
        """Remove all registered configs and cached executors."""
        with self._lock:
            self._configs.clear()
            self._executors.clear()
            self._parts.clear()
            self._default_config = None
