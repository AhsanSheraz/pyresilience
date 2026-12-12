---
title: "Circuit Breaker in Python (sync and asyncio)"
description: "A Python circuit breaker decorator for sync and asyncio code: open on consecutive failures or a failure rate, detect slow calls and recover through half-open."
---

# Circuit Breaker in Python { #circuit-breaker }

pyresilience provides a Python circuit breaker decorator for sync and asyncio functions: `@resilient(circuit_breaker=CircuitBreakerConfig(...))`. The circuit breaker pattern prevents an application from repeatedly trying to execute an operation that is likely to fail. It allows the system to recover by temporarily blocking calls to a failing service.

## Concepts

The circuit breaker has three states:

```
CLOSED ──(failures >= threshold)──> OPEN
  ^                                    |
  |                            (recovery_timeout)
  |                                    |
  └──(successes >= threshold)── HALF_OPEN
```

| State | Behavior |
|-------|----------|
| **CLOSED** | Normal operation. Calls pass through. Failures are counted. |
| **OPEN** | All calls are immediately rejected with `CircuitOpenError`. No calls reach the protected function. |
| **HALF_OPEN** | Calls go through again to test whether the service has recovered. pyresilience does not limit how many calls run in this state. |

### State Transitions

- **CLOSED -> OPEN**: When consecutive failures reach `failure_threshold`, or, in sliding-window mode, when the failure rate (or the slow-call rate) in the window reaches its threshold
- **OPEN -> HALF_OPEN**: After `recovery_timeout` seconds have elapsed
- **HALF_OPEN -> CLOSED**: When `success_threshold` consecutive successes occur
- **HALF_OPEN -> OPEN**: On any failure during the half-open period

## Configuration

### Basic (consecutive count)

```python
from pyresilience import CircuitBreakerConfig

config = CircuitBreakerConfig(
    failure_threshold=5,      # Open after 5 consecutive failures
    recovery_timeout=30.0,    # Wait 30s before trying again
    success_threshold=2,      # Need 2 successes in half-open to close
    error_types=(Exception,), # Which exceptions count as failures
)
```

### Sliding Window (failure rate %)

```python
from pyresilience import CircuitBreakerConfig

config = CircuitBreakerConfig(
    sliding_window_size=100,        # Track last 100 calls
    failure_rate_threshold=0.5,     # Open at 50% failure rate
    minimum_calls=10,               # Need at least 10 calls before evaluating
    recovery_timeout=30.0,
)
```

### Slow Call Detection

```python
from pyresilience import CircuitBreakerConfig

config = CircuitBreakerConfig(
    sliding_window_size=100,
    failure_rate_threshold=0.5,
    slow_call_duration=2.0,         # Calls taking 2s or more are "slow"
    slow_call_rate_threshold=0.8,   # Open if at least 80% of calls are slow
)
```

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `failure_threshold` | `int` | `5` | Consecutive failures before the circuit opens (used when `sliding_window_size=0`) |
| `recovery_timeout` | `float` | `30.0` | Seconds to wait in OPEN before transitioning to HALF_OPEN |
| `success_threshold` | `int` | `2` | Consecutive successes in HALF_OPEN needed to close the circuit |
| `error_types` | `Sequence[Type]` | `(Exception,)` | Exception types that count as failures |
| `sliding_window_size` | `int` | `0` | Size of sliding window (0 = use consecutive count mode) |
| `failure_rate_threshold` | `float` | `0.5` | Failure rate (0.0–1.0) to trip the circuit in sliding window mode |
| `minimum_calls` | `int` | `0` | Minimum calls in window before evaluating thresholds (`0` = wait for a full window of `sliding_window_size` calls) |
| `slow_call_duration` | `float` | `0.0` | Duration in seconds at or above which a call counts as "slow" (0 = disabled). The slow-call rate is only evaluated in sliding window mode |
| `slow_call_rate_threshold` | `float` | `1.0` | Slow call rate (0.0–1.0) to trip the circuit |
| `ignore_on` | `Sequence[Type]` | `()` | Exception types that never count as failures; takes precedence over `error_types` |

## Usage

### Basic Usage

```python
import requests
from pyresilience import resilient, CircuitBreakerConfig

@resilient(circuit_breaker=CircuitBreakerConfig(
    failure_threshold=5,
    recovery_timeout=30.0,
))
def call_payment_service(amount: float) -> dict:
    return requests.post("https://payments.example.com/charge", json={"amount": amount}).json()
```

### With Specific Error Types

Only count certain exceptions as failures:

```python
import requests
from pyresilience import resilient, CircuitBreakerConfig

@resilient(circuit_breaker=CircuitBreakerConfig(
    failure_threshold=3,
    error_types=(requests.ConnectionError, requests.Timeout),
))
def call_api() -> dict:
    return requests.get("https://api.example.com").json()
```

`ValueError` or `json.JSONDecodeError` won't trip the circuit — only connection and timeout errors will.

### Ignoring Exceptions (`ignore_on`)

The inverse of `error_types`: list exceptions that must **never** count as circuit failures, even
when they match `error_types`. Useful for client-side errors (bad input, auth failures, quota
exhaustion) that say nothing about the downstream service's health:

```python
from pyresilience import resilient, CircuitBreakerConfig

# AuthError and ValidationError stand for your client's exception types
@resilient(circuit_breaker=CircuitBreakerConfig(
    failure_threshold=5,
    error_types=(Exception,),                 # count everything...
    ignore_on=(AuthError, ValidationError),   # ...except terminal client errors
))
def call_api() -> dict:
    return client.fetch()
```

Ignored exceptions still propagate to the caller — they just don't move the circuit toward OPEN.
Pair with `RetryConfig.ignore_on` (see [Retry](retry.md)) to also skip retries for the same types.

### With Fallback

Provide a fallback when the circuit is open:

```python
import requests
from pyresilience import resilient, CircuitBreakerConfig, FallbackConfig

@resilient(
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
    fallback=FallbackConfig(handler=lambda e: {"status": "degraded"}),
)
def get_status() -> dict:
    return requests.get("https://api.example.com/status").json()
```

When the circuit is open, instead of raising `CircuitOpenError`, the fallback value is returned.

### Async Usage

```python
import aiohttp
from pyresilience import resilient, CircuitBreakerConfig

@resilient(circuit_breaker=CircuitBreakerConfig(failure_threshold=5))
async def async_call() -> dict:
    async with aiohttp.ClientSession() as session:
        async with session.get("https://api.example.com") as resp:
            return await resp.json()
```

## Metrics

Access real-time circuit breaker metrics via the `.metrics` property:

```python
from pyresilience import CircuitBreaker, CircuitBreakerConfig

cb = CircuitBreaker(CircuitBreakerConfig(
    sliding_window_size=100,
    failure_rate_threshold=0.5,
))

# After some calls...
print(cb.metrics)
# {"failure_rate": 0.15, "slow_call_rate": 0.0, "total_calls": 47, "state": "closed"}
```

The rates and `total_calls` describe the sliding window. In consecutive-count mode (`sliding_window_size=0`) they stay at zero.

## Events

The circuit breaker emits these events:

| Event | When |
|-------|------|
| `EventType.CIRCUIT_OPEN` | Circuit transitions to OPEN (or a call is rejected while OPEN) |
| `EventType.CIRCUIT_CLOSED` | Circuit transitions back to CLOSED |
| `EventType.SLOW_CALL` | A successful call took `slow_call_duration` or longer |

`EventType.CIRCUIT_HALF_OPEN` exists, but pyresilience 0.5.1 does not emit it: the move to HALF_OPEN happens inside the breaker when a call or a state check finds `recovery_timeout` elapsed.

```python
from pyresilience import resilient, CircuitBreakerConfig, EventType

def on_event(event):
    if event.event_type == EventType.CIRCUIT_OPEN:
        alert_ops_team(f"Circuit opened for {event.function_name}")

@resilient(
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
    listeners=[on_event],
)
def critical_service():
    ...
```

## Manual Control

For operational needs (maintenance windows, graceful degradation, testing), you can manually control the state of a `CircuitBreaker` object you create. `@resilient` builds its breaker internally and has no public accessor for it.

```python
from pyresilience import CircuitBreaker, CircuitBreakerConfig

cb = CircuitBreaker(CircuitBreakerConfig(failure_threshold=5))

# Force the circuit open (reject calls until recovery_timeout has passed)
cb.force_open()

# Force the circuit closed (allow all calls, reset counters)
cb.force_close()

# Reset to initial state (CLOSED with zeroed counters)
cb.reset()
```

| Method | Effect |
|--------|--------|
| `reset()` | Returns to CLOSED state, resets all failure/success counters |
| `force_open()` | Immediately transitions to OPEN. As after any opening, the circuit turns HALF_OPEN once `recovery_timeout` has passed |
| `force_close()` | Immediately transitions to CLOSED, resetting counters |

These methods are thread-safe and can be called from any thread.

## Direct Usage

You can also use `CircuitBreaker` directly without the decorator:

```python
from pyresilience import CircuitBreaker, CircuitBreakerConfig

cb = CircuitBreaker(CircuitBreakerConfig(failure_threshold=3))

if cb.allow_request():
    try:
        result = do_something()
        cb.record_success()
    except Exception:
        cb.record_failure()
        raise

# Check state
print(cb.state)  # CircuitState.CLOSED
```

## Related pages

- [Migrate from pybreaker or circuitbreaker](../migration/from-pybreaker.md)
- [pybreaker vs circuitbreaker: which Python circuit breaker?](../getting-started/comparison.md#pybreaker-vs-circuitbreaker-which-python-circuit-breaker)
- [Should I use pybreaker or pyresilience?](../faq.md#should-i-use-pybreaker-or-pyresilience)
- [Add a circuit breaker to tenacity retries](../migration/from-tenacity.md#does-tenacity-have-a-circuit-breaker)
- [Resilience4j CircuitBreaker properties in pyresilience](../getting-started/resilience4j-python.md#circuitbreaker-properties)
