---
title: "pybreaker alternative: async Python circuit breaker"
description: "A pybreaker alternative for sync and asyncio code: map pybreaker and circuitbreaker options to pyresilience, share breaker state in Redis, and add fallbacks."
---

# pybreaker alternative: migrate from pybreaker and circuitbreaker

pyresilience is a pybreaker alternative for sync and `async def` code: one `@resilient` decorator gives you the same consecutive-failure circuit breaker, plus failure-rate windows, slow-call detection, fallbacks and circuit state shared through Redis. This guide maps the options of pybreaker and of circuitbreaker (fabfuel) to pyresilience, with before and after code that was run against the real libraries. It also lists the behavior changes to check before you switch, and the cases where the library you have is the better choice.

!!! note "Versions"
    Written for pyresilience 0.5.1, pybreaker 1.4.1 and circuitbreaker 2.2.0, the latest releases on PyPI on 2026-12-12. `ignore_on` needs pyresilience 0.4.0 or later. `SharedStateConfig`, `RedisBackend` and fallback `alternatives` need 0.5.0 or later.

## Which Python circuit breaker library should you use?

All three implement the classic closed, open and half-open circuit breaker, and none of them has runtime dependencies. They differ in async support, in what counts as a failure, and in what else they do:

| | pybreaker 1.4.1 | circuitbreaker 2.2.0 | pyresilience 0.5.1 |
|---|---|---|---|
| `async def` functions | No: the decorator misses their failures (Tornado coroutines only) | Yes | Yes |
| Generator functions | Sync generators only | Sync and async generators | No: errors raised during iteration are not counted |
| Opens after | `fail_max` consecutive failures | `failure_threshold` consecutive failures | `failure_threshold` consecutive failures, or a failure rate or slow-call rate over the last N calls |
| Half-open closes after | `success_threshold` successes (default 1) | 1 success | `success_threshold` successes (default 2) |
| Concurrent calls through one breaker | One at a time with the decorator or `call()`: the breaker's lock is held while the function runs | In parallel; state is updated without a lock | In parallel; state updates are locked |
| Raised while open | `CircuitBreakerError` | `CircuitBreakerError` | `CircuitOpenError` |
| Raised by the call that opens the circuit | `CircuitBreakerError` (default) | The original exception | The original exception |
| Errors that do not count | `exclude`: types or predicates. They count as successes | Errors outside `expected_exception` (types or a predicate). They count as successes | `ignore_on`, or outside `error_types`: types only. They are not recorded |
| Fallback | No | `fallback_function`, only while open | `FallbackConfig`: a value, a handler or alternative functions, while open and on the errors you choose |
| State shared across processes | `CircuitRedisStorage`: Redis commands inside every call | No | `SharedStateConfig` with `RedisBackend`: synced in the background |
| Event hooks | `CircuitBreakerListener` | No (`CircuitBreakerMonitor` lists breakers) | `listeners=[...]`, shared with retry, timeout and the other patterns |
| Python | 3.9+ | 3.10+ | 3.9+ |

pyresilience also puts retry, timeout, rate limiting, a bulkhead, caching and fallbacks in the same decorator, in a [fixed order](../advanced/combining.md#execution-order). If you only need a breaker and your current one works, see [when to keep it](#when-should-you-keep-pybreaker-or-circuitbreaker).

## Does pybreaker support asyncio?

Not for `async def` functions. pybreaker 1.4.1 supports Tornado coroutines through `call_async()` and `@breaker(__pybreaker_call_async=True)`, and contains no asyncio code. When you decorate an `async def` function with a pybreaker breaker, the breaker calls the function, gets a coroutine object back and records a success before the coroutine has run. The exception is raised later, at `await`, outside the breaker:

```python
import asyncio

import pybreaker

breaker = pybreaker.CircuitBreaker(fail_max=3, reset_timeout=60)


@breaker
async def fetch_profile(user_id: int) -> dict:
    raise ConnectionError("profile service is down")


async def main() -> None:
    for _ in range(10):
        try:
            await fetch_profile(42)
        except ConnectionError:
            pass
    print(breaker.current_state, breaker.fail_counter)


asyncio.run(main())
```

This prints `closed 0`: ten failures, and the breaker never opened. pyresilience detects `async def` functions and awaits them inside the breaker:

```python
import asyncio

from pyresilience import CircuitBreakerConfig, CircuitOpenError, resilient


@resilient(circuit_breaker=CircuitBreakerConfig(failure_threshold=3, recovery_timeout=60.0))
async def fetch_profile(user_id: int) -> dict:
    raise ConnectionError("profile service is down")


async def main() -> None:
    for call in range(1, 6):
        try:
            await fetch_profile(42)
        except ConnectionError:
            print(call, "ConnectionError")
        except CircuitOpenError:
            print(call, "CircuitOpenError: rejected without calling the service")


asyncio.run(main())
```

```text
1 ConnectionError
2 ConnectionError
3 ConnectionError
4 CircuitOpenError: rejected without calling the service
5 CircuitOpenError: rejected without calling the service
```

circuitbreaker handles `async def` and async generator functions on its own, so async support alone is no reason to move off it.

!!! tip "Staying on pybreaker in async code"
    pybreaker does count failures of awaited code that runs inside `with breaker.calling():`, its context manager, instead of under the decorator. Tested with pybreaker 1.4.1, the circuit opened after `fail_max` failures and rejected the following calls:

    ```python
    import asyncio

    import pybreaker

    breaker = pybreaker.CircuitBreaker(fail_max=3, reset_timeout=60)


    async def fetch_profile(user_id: int) -> dict:
        with breaker.calling():
            await asyncio.sleep(0.1)  # the awaited call to the service
            raise ConnectionError("profile service is down")
    ```

## How do pybreaker options map to pyresilience?

| pybreaker 1.4.1 | pyresilience | Notes |
|---|---|---|
| `CircuitBreaker(fail_max=5)` | `CircuitBreakerConfig(failure_threshold=5)` | Consecutive failures. Both default to 5 |
| `reset_timeout=60` | `recovery_timeout=60.0` | Seconds before half-open. pyresilience defaults to 30.0 |
| `success_threshold=1` | `success_threshold=1` | pyresilience defaults to 2 |
| `exclude=[SomeError]` | `ignore_on=(SomeError,)` | Types only. Ignored errors do not count as successes |
| `exclude=[lambda exc: ...]` | No equivalent | Raise a dedicated exception type, see [exception predicates](#exception-predicates) |
| Every exception counts | `error_types=(ConnectionError, ...)` | Only these types count as failures |
| `listeners=[MyListener()]` | `listeners=[on_event]` | A function that receives a `ResilienceEvent`, see [listeners and events](#listeners-and-events) |
| `state_storage=CircuitRedisStorage(...)` | `shared_state=SharedStateConfig(backend=RedisBackend(client), key=...)` | See [Redis](#how-do-i-share-circuit-breaker-state-in-redis) |
| `namespace=` of `CircuitRedisStorage` | `SharedStateConfig.key` | One key per dependency |
| `fallback_circuit_state=` of `CircuitRedisStorage` | No equivalent needed | While Redis is unreachable, each process keeps its own breaker state |
| `name="payments"` | `event.function_name`, or a registry name | Events carry the decorated function's name |
| `throw_new_error_on_trip=False` | The default, no option | The call that opens the circuit raises the original exception |
| One breaker decorating several functions | One `ResilienceRegistry` name | See [one breaker for several functions](#one-breaker-for-several-functions) |
| `breaker.call(func, *args)` | Wrap `func` once: `resilient(...)(func)` | Wrap at import time, not per call: every new wrapper gets a new breaker |
| `with breaker.calling():` | `CircuitBreaker` used directly | `allow_request()`, `record_success()`, `record_failure()`, see [direct usage](../core/circuitbreaker.md#direct-usage) |
| `breaker.current_state`, `breaker.fail_counter` | `health_check(registry)` | For functions decorated through a registry |
| `breaker.open()`, `breaker.close()` | `force_open()`, `force_close()`, `reset()` | On a `CircuitBreaker` you created yourself |
| `pybreaker.CircuitBreakerError` | `pyresilience.CircuitOpenError` | Subclass of `ResilienceError` |

### Example: a sync client

The same payment client before and after. The breaker opens after five failures, waits 60 seconds, needs two successes to close, ignores validation errors and logs its state changes:

=== "pybreaker"

    ```python
    import logging

    import pybreaker
    import requests

    logger = logging.getLogger(__name__)


    class ValidationError(Exception):
        """Bad input: the payment service itself is fine."""


    class LogStateChange(pybreaker.CircuitBreakerListener):
        def state_change(self, cb, old_state, new_state):
            logger.warning("circuit %s: %s -> %s", cb.name, old_state.name, new_state.name)


    payments_breaker = pybreaker.CircuitBreaker(
        fail_max=5,
        reset_timeout=60,
        success_threshold=2,
        exclude=[ValidationError],
        listeners=[LogStateChange()],
        name="payments",
    )


    @payments_breaker
    def charge(amount: int) -> dict:
        if amount <= 0:
            raise ValidationError("amount must be positive")
        response = requests.post(
            "https://payments.example.com/charge", json={"amount": amount}, timeout=5
        )
        response.raise_for_status()
        return response.json()


    def checkout(amount: int) -> dict:
        try:
            return charge(amount)
        except pybreaker.CircuitBreakerError:
            return {"status": "payments unavailable, try again later"}
    ```

=== "pyresilience"

    ```python
    import logging

    import requests
    from pyresilience import (
        CircuitBreakerConfig,
        CircuitOpenError,
        EventType,
        ResilienceEvent,
        resilient,
    )

    logger = logging.getLogger(__name__)


    class ValidationError(Exception):
        """Bad input: the payment service itself is fine."""


    def log_state_change(event: ResilienceEvent) -> None:
        if event.event_type is EventType.CIRCUIT_OPEN and event.error is not None:
            logger.warning("circuit %s: opened by %r", event.function_name, event.error)
        elif event.event_type is EventType.CIRCUIT_CLOSED:
            logger.warning("circuit %s: closed", event.function_name)


    @resilient(
        circuit_breaker=CircuitBreakerConfig(
            failure_threshold=5,
            recovery_timeout=60.0,
            success_threshold=2,
            ignore_on=(ValidationError,),
        ),
        listeners=[log_state_change],
    )
    def charge(amount: int) -> dict:
        if amount <= 0:
            raise ValidationError("amount must be positive")
        response = requests.post(
            "https://payments.example.com/charge", json={"amount": amount}, timeout=5
        )
        response.raise_for_status()
        return response.json()


    def checkout(amount: int) -> dict:
        try:
            return charge(amount)
        except CircuitOpenError:
            return {"status": "payments unavailable, try again later"}
    ```

With the payment service down, the first four calls raise `requests.ConnectionError` in both versions. The pybreaker version answers "unavailable" from the fifth call on, because the call that opens the circuit raises `CircuitBreakerError`. The pyresilience version raises `requests.ConnectionError` from the fifth call too, and answers "unavailable" from the sixth.

### What behaves differently from pybreaker?

- **The call that opens the circuit raises the original exception.** pybreaker raises `CircuitBreakerError("Failures threshold reached, circuit breaker opened")` from that call unless you set `throw_new_error_on_trip=False`. pyresilience raises the original exception from that call, and `CircuitOpenError("Circuit breaker is open")` from the next call on. If your code catches `CircuitBreakerError` to notice the moment the circuit opens, move that logic into a listener for `EventType.CIRCUIT_OPEN`.
- **Ignored errors are not successes.** pybreaker counts an excluded exception as a success: it resets the failure count, and in the half-open state it can close the circuit. The pyresilience breaker records nothing for an exception in `ignore_on` or outside `error_types`, so the failure streak goes on: `ConnectionError`, `ValidationError`, `ConnectionError` is a streak of 2 in pyresilience and of 1 in pybreaker.
- **Calls are not serialized.** pybreaker holds the breaker's lock while the decorated function (or `breaker.call()`) runs, so threads that share a breaker run the function one at a time. Four threads calling a 0.3-second function through one breaker took 1.2 seconds with pybreaker 1.4.1 and 0.3 seconds with pyresilience. To limit concurrency on purpose, add `bulkhead=BulkheadConfig(max_concurrent=...)`.
- **Half-open lets every call through.** pyresilience does not limit trial calls in the half-open state: all calls go through, the circuit closes after `success_threshold` consecutive successes and opens again on the first counted failure. With pybreaker, the lock makes trial calls run one at a time.
- **Retries count per attempt.** With `retry=` in the same decorator, every failed attempt counts toward `failure_threshold`, and an attempt that opens the circuit ends the call with `CircuitOpenError` if attempts remain. See [failure rates, slow calls and retries](#failure-rates-slow-calls-and-retries).

### Listeners and events

A pybreaker listener is a class with four callbacks. A pyresilience listener is a function that receives every `ResilienceEvent` of the decorated function, including retry, timeout and fallback events. The circuit events map like this:

| pybreaker `CircuitBreakerListener` | pyresilience `event.event_type` |
|---|---|
| `state_change()` to open | `CIRCUIT_OPEN`, with `event.error` set to the failure that opened the circuit |
| No callback when a call is rejected | `CIRCUIT_OPEN`, with `event.error` set to `None` |
| `state_change()` to closed | `CIRCUIT_CLOSED` |
| `state_change()` to half-open | No event |
| `failure(cb, exc)` | `FAILURE`: the call ended with an exception from the function, also one the breaker ignores |
| `success(cb)` | `SUCCESS`, with `event.duration` |
| `before_call(cb, func, ...)` | No event |

Ready-made listeners for logging, metrics, Prometheus and OpenTelemetry are described in [Observability](../advanced/observability.md).

### Exception predicates

pybreaker's `exclude` and circuitbreaker's `expected_exception` accept functions that inspect the exception. pyresilience matches exception types only. Raise a dedicated type for the cases that must not count, then list it in `ignore_on`. For example, HTTP 4xx responses say that the request was wrong, not that the service is down:

```python
import requests
from pyresilience import CircuitBreakerConfig, resilient


class ClientError(Exception):
    """HTTP 4xx: the request was wrong, the service is up."""


@resilient(circuit_breaker=CircuitBreakerConfig(failure_threshold=5, ignore_on=(ClientError,)))
def get_order(order_id: str) -> dict:
    response = requests.get(f"https://orders.example.com/orders/{order_id}", timeout=5)
    if 400 <= response.status_code < 500:
        raise ClientError(f"HTTP {response.status_code}")
    response.raise_for_status()
    return response.json()
```

A run of 404 responses leaves the circuit closed. Five 503 responses in a row open it.

### One breaker for several functions

A pybreaker breaker that decorates several functions keeps one state for all of them. In pyresilience, each `@resilient` function has its own breaker, even when the functions share one `CircuitBreakerConfig` object. To share the state, register the config under a name in a `ResilienceRegistry`. The registry also replaces `breaker.current_state` and circuitbreaker's `CircuitBreakerMonitor` for health endpoints:

```python
import requests
from pyresilience import (
    CircuitBreakerConfig,
    ResilienceConfig,
    ResilienceRegistry,
    health_check,
)

registry = ResilienceRegistry()
registry.register(
    "inventory",
    ResilienceConfig(
        circuit_breaker=CircuitBreakerConfig(failure_threshold=5, recovery_timeout=60.0)
    ),
)


@registry.decorator("inventory")
def get_stock(sku: str) -> dict:
    response = requests.get(f"https://inventory.example.com/stock/{sku}", timeout=5)
    response.raise_for_status()
    return response.json()


@registry.decorator("inventory")
def reserve(sku: str, quantity: int) -> dict:
    response = requests.post(
        "https://inventory.example.com/reservations",
        json={"sku": sku, "quantity": quantity},
        timeout=5,
    )
    response.raise_for_status()
    return response.json()


print(health_check(registry))
# {'inventory': {'circuit_breaker': {'state': 'closed', 'failure_count': 0}}}
```

After five failures of `get_stock`, `reserve` is rejected with `CircuitOpenError` too. Since pyresilience 0.5.0, sync and async functions under one name share the breaker. See [Registry](../advanced/registry.md).

## How do I share circuit breaker state in Redis?

Both pybreaker and pyresilience can keep one circuit for all processes of a service in Redis. They make opposite trade-offs:

- **pybreaker `CircuitRedisStorage`** reads and writes Redis inside every call: 2 Redis commands for a successful call and 3 for a failed one, counted with redis-py 8.2 and fakeredis. Every process sees an open circuit on its next call, and Redis latency and outages are on the call path. Creating the storage writes to Redis and raises if Redis is unreachable at that moment. When Redis fails later, pybreaker logs the error and treats the circuit as `fallback_circuit_state` (closed by default). Its README says not to create the client with `decode_responses=True`; such a client fails with `AttributeError`.
- **pyresilience `SharedStateConfig` with `RedisBackend`** sends no Redis commands from the call path for the circuit breaker. Each process decides locally, and a background thread exchanges the open state and the failure count every `sync_interval` seconds (default 1.0). Another process adopts an open circuit within two passes and recovers at the same moment. In consecutive-count mode the failures of all processes add up, so `failure_threshold=5` means five consecutive failures across the fleet. Decorating a function does not contact Redis, and while Redis is down every breaker keeps working on local state. `RedisBackend` accepts clients with or without `decode_responses`.

=== "pybreaker"

    ```python
    import pybreaker
    import redis
    import requests

    client = redis.Redis(host="localhost", port=6379)  # decode_responses must stay False

    payments_breaker = pybreaker.CircuitBreaker(
        fail_max=5,
        reset_timeout=60,
        state_storage=pybreaker.CircuitRedisStorage(
            pybreaker.STATE_CLOSED, client, namespace="payments"
        ),
    )


    @payments_breaker
    def charge(amount: int) -> dict:
        response = requests.post(
            "https://payments.example.com/charge", json={"amount": amount}, timeout=5
        )
        response.raise_for_status()
        return response.json()
    ```

=== "pyresilience"

    ```python
    import redis
    import requests
    from pyresilience import CircuitBreakerConfig, SharedStateConfig, resilient
    from pyresilience.contrib.redis import RedisBackend

    client = redis.Redis(host="localhost", port=6379)
    shared = SharedStateConfig(backend=RedisBackend(client), key="payments")


    @resilient(
        circuit_breaker=CircuitBreakerConfig(
            failure_threshold=5, recovery_timeout=60.0, success_threshold=1
        ),
        shared_state=shared,
    )
    def charge(amount: int) -> dict:
        response = requests.post(
            "https://payments.example.com/charge", json={"amount": amount}, timeout=5
        )
        response.raise_for_status()
        return response.json()
    ```

pyresilience does not depend on a Redis library: `RedisBackend` wraps the client you pass in. The same `shared_state` also shares rate limits and the retry budget when you configure them. [Shared State](../advanced/shared-state.md) covers what is shared, clock skew, forked workers and Redis outages.

!!! note "Shared state means shared fate"
    With a shared key, a circuit that opens in one process opens in all of them. One process with a network problem of its own can open the circuit for the whole fleet, and so can a burst of errors that are the caller's fault. Put errors that say nothing about the dependency's health, such as validation errors, in `ignore_on`.

## How do circuitbreaker options map to pyresilience?

| circuitbreaker 2.2.0 | pyresilience | Notes |
|---|---|---|
| `@circuit` | `@resilient(circuit_breaker=CircuitBreakerConfig())` | A bare `@resilient` enables no pattern |
| `failure_threshold=5` | `failure_threshold=5` | Same default |
| `recovery_timeout=30` | `recovery_timeout=30.0` | Same default |
| Closes after one successful call | `success_threshold=1` | pyresilience defaults to 2 |
| `expected_exception=RequestException`, or a tuple of types | `error_types=(RequestException,)` | |
| `expected_exception=predicate` | No equivalent | Raise a dedicated exception type, see [exception predicates](#exception-predicates) |
| `fallback_function=fn` | `fallback=FallbackConfig(alternatives=[fn], fallback_on=(CircuitOpenError,))` | `fn` receives the same arguments, as in circuitbreaker |
| `name="quotes"` | `event.function_name`, or a registry name | |
| `cls=MyBreaker`, a subclass that sets `FAILURE_THRESHOLD`, `RECOVERY_TIMEOUT` or `EXPECTED_EXCEPTION` | One `CircuitBreakerConfig` object, reused | Each decorated function still gets its own breaker |
| One `CircuitBreaker` instance decorating several functions | One `ResilienceRegistry` name | See [one breaker for several functions](#one-breaker-for-several-functions) |
| `CircuitBreakerMonitor.get_open()`, `all_closed()` | `health_check(registry)` | |
| `circuitbreaker.CircuitBreakerError` | `pyresilience.CircuitOpenError` | Subclass of `ResilienceError` |

### Example: an async client with a fallback

=== "circuitbreaker"

    ```python
    import httpx
    from circuitbreaker import circuit


    async def stale_quote(symbol: str) -> dict:
        return {"symbol": symbol, "price": None, "stale": True}


    @circuit(
        failure_threshold=3,
        recovery_timeout=30,
        expected_exception=httpx.TransportError,
        fallback_function=stale_quote,
    )
    async def get_quote(symbol: str) -> dict:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"https://quotes.example.com/v1/{symbol}")
            response.raise_for_status()
            return response.json()
    ```

=== "pyresilience"

    ```python
    import httpx
    from pyresilience import CircuitBreakerConfig, CircuitOpenError, FallbackConfig, resilient


    async def stale_quote(symbol: str) -> dict:
        return {"symbol": symbol, "price": None, "stale": True}


    @resilient(
        circuit_breaker=CircuitBreakerConfig(
            failure_threshold=3,
            recovery_timeout=30.0,
            success_threshold=1,
            error_types=(httpx.TransportError,),
        ),
        fallback=FallbackConfig(alternatives=[stale_quote], fallback_on=(CircuitOpenError,)),
    )
    async def get_quote(symbol: str) -> dict:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"https://quotes.example.com/v1/{symbol}")
            response.raise_for_status()
            return response.json()
    ```

In both versions the first three connection errors reach the caller, and `stale_quote` answers while the circuit is open. `fallback_on=(CircuitOpenError,)` keeps circuitbreaker's rule that the fallback runs only while the circuit is open. Leave `fallback_on` at its default to let `stale_quote` also answer the calls that fail; failures that match `error_types` still count toward opening the circuit. [Fallback](../core/fallback.md) covers handlers, several alternatives and cooldowns.

### What behaves differently from circuitbreaker?

- **Errors outside `error_types` leave the count alone.** circuitbreaker treats an exception that does not match `expected_exception` like a success: it resets the failure count and closes the circuit. pyresilience does not record it, so `ConnectionError`, `ValueError`, `ConnectionError` is a streak of 2 in pyresilience and of 1 in circuitbreaker.
- **Closing needs two successes by default.** circuitbreaker closes on the first successful call after the recovery timeout. Set `success_threshold=1` to keep that.
- **`CircuitOpenError` carries no breaker details.** The message of circuitbreaker's `CircuitBreakerError` includes the remaining open time and the last failure. `CircuitOpenError` says `Circuit breaker is open`; the failure that opened the circuit arrives as `event.error` of the `CIRCUIT_OPEN` event.
- **Generators are not protected.** circuitbreaker counts errors raised while a generator or async generator is consumed. pyresilience's breaker only sees the call that creates the generator.

## Failure rates, slow calls and retries

A consecutive count opens on five failures in a row, but not on a service that fails every other call or answers every call slowly. pyresilience can evaluate the last N calls instead, and can add retries that the breaker sees:

```python
import requests
from pyresilience import CircuitBreakerConfig, RetryConfig, resilient


@resilient(
    retry=RetryConfig(max_attempts=3, delay=0.5),
    circuit_breaker=CircuitBreakerConfig(
        sliding_window_size=50,
        minimum_calls=20,
        failure_rate_threshold=0.5,
        slow_call_duration=2.0,
        slow_call_rate_threshold=0.8,
        recovery_timeout=60.0,
    ),
)
def search(query: str) -> dict:
    response = requests.get("https://search.example.com/v1/search", params={"q": query}, timeout=5)
    response.raise_for_status()
    return response.json()
```

- The breaker looks at the last 50 recorded calls, once at least 20 are recorded, and opens when at least half of them failed or at least 80% of them took 2 seconds or longer. Slow-call detection needs a sliding window (`sliding_window_size` above 0); in consecutive-count mode slow calls only emit `SLOW_CALL` events.
- When a slow call that succeeded is the one that opens the circuit, pyresilience 0.5.1 emits no `CIRCUIT_OPEN` event for it. The calls rejected after it emit `CIRCUIT_OPEN` with `event.error` set to `None`, so a listener that only reports `CIRCUIT_OPEN` events with an error misses this opening.
- With `retry=`, every failed attempt is recorded, and the circuit is checked again before each retry. When an attempt opens the circuit and attempts remain, the call stops retrying and raises `CircuitOpenError` instead of the original exception.
- A pybreaker breaker on top of a tenacity `@retry` counts one failure per call, however many attempts the call made. If you merge such a stack into one `@resilient` decorator with a consecutive count, multiply `failure_threshold` by `max_attempts`. Otherwise the circuit opens after fewer failed calls than before. [Migrate from tenacity](from-tenacity.md) maps the retry options.

Sliding windows and slow-call detection are available since pyresilience 0.2.0. Every parameter is listed under [`CircuitBreakerConfig`](../api.md#circuitbreakerconfig).

## When should you keep pybreaker or circuitbreaker?

Keep the library you have when:

- **The code is sync, there is one breaker per dependency, and it works.** pybreaker is small and stable, and on a single thread it is faster: in the project's benchmark (macOS on Apple Silicon, 100,000 calls of a no-op function), a function decorated with pybreaker took 0.64μs per call and a function with only a pyresilience circuit breaker took 1.03μs ([Performance](../advanced/performance.md)). Next to a network call, neither number matters.
- **You protect generator functions.** pybreaker (sync generators) and circuitbreaker (sync and async generators) count errors raised while the generator is consumed. pyresilience does not.
- **You use Tornado coroutines** with pybreaker's `call_async()`.
- **Your exclusion rules are predicates** that you cannot turn into exception types.
- **Every process must see an open circuit on its very next call.** pybreaker's Redis storage gives you that, at the cost of Redis commands inside every call. pyresilience's shared state arrives within two sync passes, up to about two seconds with the default `sync_interval=1.0`.
- **You change a live breaker at runtime.** pybreaker has setters for `fail_max`, `reset_timeout` and `success_threshold`, and `open()`, `close()` and `half_open()` on the breaker. pyresilience has `force_open()`, `force_close()` and `reset()` on a `CircuitBreaker` you create yourself, but no public handle on the breaker of a decorated function.

Switch when an `async def` function sits behind pybreaker (that breaker never opens), when you want retries, timeouts and fallbacks coordinated with the breaker in one place, when failures should add up across processes, or when a failure rate or slow calls should open the circuit.

## Migration checklist

1. Start with `async def` functions decorated with a pybreaker breaker: those breakers have never opened.
2. Set `success_threshold` explicitly. pybreaker (by default) and circuitbreaker close after one success; pyresilience defaults to 2.
3. Catch `CircuitOpenError` instead of `CircuitBreakerError`. `except ResilienceError` catches every pyresilience error: open circuit, rate limit, full bulkhead and timeout.
4. Expect the original exception from the call that opens the circuit, and move "the circuit just opened" logic into a `CIRCUIT_OPEN` listener.
5. Turn `exclude` and `expected_exception` into `ignore_on` and `error_types`, and predicates into dedicated exception types.
6. Replace a breaker instance shared by several functions with one `ResilienceRegistry` name.
7. If you add `retry=`, raise `failure_threshold` or switch to a sliding window: every failed attempt counts.
8. Replace `CircuitRedisStorage(..., namespace=...)` with `SharedStateConfig(backend=RedisBackend(client), key=...)`, one key per dependency.

## See also

- [CircuitBreaker](../core/circuitbreaker.md): states, every parameter, manual control and direct usage
- [Fallback](../core/fallback.md): static values, handlers, alternatives and cooldowns
- [Shared State](../advanced/shared-state.md): sharing breakers, rate limits and retry budgets between processes
- [Combining Patterns](../advanced/combining.md): the order in which cache, breaker, rate limiter, bulkhead, retry, timeout and fallback run
- [Comparison with Other Libraries](../getting-started/comparison.md)
