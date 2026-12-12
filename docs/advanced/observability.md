---
title: "Log and Monitor Retries and Circuit Breakers in Python"
description: "Log and measure every retry, timeout and circuit breaker change in Python: JSON logs, metrics, OpenTelemetry span events, Prometheus and health checks."
---

# Observability: Logs, Metrics and Tracing

pyresilience provides a unified event system for monitoring all resilience patterns in Python. Every retry, timeout, circuit state change, and rejection emits an event that you can log as JSON, count as metrics, export to Prometheus or attach to OpenTelemetry spans as span events.

## Event System

Every resilience action emits a `ResilienceEvent`:

```python
# How pyresilience defines it (for reference: import it, do not redefine it)
from dataclasses import dataclass
from typing import Any, Optional

from pyresilience import EventType

@dataclass(frozen=True)
class ResilienceEvent:
    event_type: EventType                     # What happened
    function_name: str                        # Which function
    attempt: int = 0                          # Attempt number, 0 when not tied to an attempt
    error: Optional[BaseException] = None     # The exception, if any
    detail: str = ""                          # Additional context
    context: Optional[dict[str, Any]] = None  # Request-scoped metadata (from resilience_context)
    duration: Optional[float] = None          # Seconds of the successful attempt (SUCCESS events)
```

### Event Types

| Event | When Emitted |
|-------|-------------|
| `RETRY` | A retry attempt is about to be made |
| `RETRY_EXHAUSTED` | All retry attempts have been used |
| `TIMEOUT` | A call exceeded its time limit |
| `CIRCUIT_OPEN` | Circuit breaker opened or rejected a call |
| `CIRCUIT_HALF_OPEN` | Defined, but not emitted by pyresilience 0.5.1 |
| `CIRCUIT_CLOSED` | Circuit breaker closed (recovered) |
| `FALLBACK_USED` | A fallback value was returned |
| `COOLDOWN` | A fallback target entered cooldown after repeated failures |
| `BULKHEAD_REJECTED` | A call was rejected by the bulkhead |
| `RATE_LIMITED` | A call was rejected by the rate limiter |
| `CACHE_HIT` | A cached result was returned |
| `CACHE_MISS` | No cache entry found |
| `SUCCESS` | The call succeeded |
| `FAILURE` | The call failed (non-retryable or exhausted) |
| `SLOW_CALL` | A call exceeded the slow call duration threshold |

## Context Propagation

Use `resilience_context` to attach request-scoped metadata to every event. This is useful for correlating resilience events with traces, users, or requests.

```python
from pyresilience import resilience_context

# Set context for the current async task / thread
resilience_context.set({"trace_id": "abc-123", "user_id": "u-456"})

# All events emitted during this context will include:
# event.context == {"trace_id": "abc-123", "user_id": "u-456"}
```

In a web framework, set the context in middleware:

```python
from fastapi import FastAPI
from pyresilience import resilience_context

app = FastAPI()

@app.middleware("http")
async def add_resilience_context(request, call_next):
    resilience_context.set({
        "trace_id": request.headers.get("x-trace-id"),
        "path": request.url.path,
    })
    return await call_next(request)
```

## Custom Listeners

A listener is any callable that accepts a `ResilienceEvent`:

```python
from pyresilience import resilient, RetryConfig, ResilienceEvent

def my_listener(event: ResilienceEvent) -> None:
    print(f"[{event.event_type.value}] {event.function_name} "
          f"attempt={event.attempt} {event.detail}")

@resilient(
    retry=RetryConfig(max_attempts=3),
    listeners=[my_listener],
)
def my_function():
    return do_work()
```

You can attach multiple listeners:

```python
from pyresilience import JsonEventLogger, MetricsCollector, RetryConfig, resilient

def alert(event):
    ...  # notify someone

@resilient(
    retry=RetryConfig(max_attempts=3),
    listeners=[JsonEventLogger(), MetricsCollector(), alert],
)
def critical_function():
    ...
```

!!! note
    An exception raised by a listener does not reach the caller. It is logged as a warning, with its traceback, on the `pyresilience` logger.

## JsonEventLogger

Structured JSON logging out of the box:

```python
from pyresilience import resilient, RetryConfig, JsonEventLogger

logger = JsonEventLogger()  # Uses Python's logging module

@resilient(retry=RetryConfig(max_attempts=3), listeners=[logger])
def my_function():
    return do_work()
```

Output, one line per event:

```json
{"event": "retry", "function": "my_function", "timestamp": 1765432100.12, "attempt": 1, "error_type": "ConnectionError", "error_message": "Connection refused", "detail": "retrying in 0.73s"}
{"event": "success", "function": "my_function", "timestamp": 1765432100.86, "attempt": 2}
```

`attempt`, `error_type`, `error_message` and `detail` appear when they are set, and `context` when `resilience_context` is set. The lines go to the `pyresilience` logger at level `INFO`, so configure logging to see them, for example with `logging.basicConfig(level=logging.INFO)`.

### Custom Logger

```python
import logging
from pyresilience import JsonEventLogger

json_logger = JsonEventLogger(logger_name="resilience", level=logging.WARNING)
```

The parameters are `logger_name` (default `"pyresilience"`), `level` (default `logging.INFO`) and `include_timestamp` (default `True`).

### Performance

`JsonEventLogger` uses `orjson` for serialization when it is installed. The orjson project describes its `dumps()` as about 10x as fast as the standard `json` module:

```bash
pip install "pyresilience[fast]"
```

## MetricsCollector

In-memory metrics collection for dashboards and health checks:

```python
from pyresilience import resilient, RetryConfig, MetricsCollector

metrics = MetricsCollector()

@resilient(retry=RetryConfig(max_attempts=3), listeners=[metrics])
def my_function():
    return do_work()

# After some calls:
summary = metrics.summary()
```

### Summary Output

`summary()` returns one entry per function:

```python
{
    "my_function": {
        "events": {"success": 120, "retry": 25, "failure": 5},
        "total_calls": 125,       # calls that ended in success or failure
        "success_rate": 0.96,     # success / total_calls
        "avg_latency_ms": 182.4,
        "p99_latency_ms": 1231.07,
    }
}
```

`avg_latency_ms` and `p99_latency_ms` appear once the function has at least one latency sample.

Latency is measured for every call that ends with a `SUCCESS` or `FAILURE` event, first-try successes included, from the start of the call to that event (retries and waits included). A call that ends without either event adds no sample: a cache hit, a call rejected by the circuit breaker, rate limiter or bulkhead, a result that `retry_on_result` never accepts, and a failed call answered by a fallback handler (with alternatives or a cooldown, the failed call emits `FAILURE` first and is measured).

### Per-Function Metrics

```python
from pyresilience import MetricsCollector

metrics = MetricsCollector()
# ... after some calls of my_function:

# Event counts for one function
counts = metrics.get_counts("my_function")
# {"my_function": {"success": 120, "retry": 25, "failure": 5}}

# Latency samples in seconds for one function (the last 10,000 are kept)
latencies = metrics.get_latencies("my_function")
# {"my_function": [0.152, 0.148, 1.231, ...]}

# Without a name, both return every function
all_counts = metrics.get_counts()
all_latencies = metrics.get_latencies()

# Reset all metrics
metrics.reset()
```

### Integration with Monitoring Systems

Serve the summary from an endpoint of your app (for the Prometheus format, see [Prometheus](#prometheus)):

```python
from fastapi import FastAPI
from pyresilience import MetricsCollector

app = FastAPI()
metrics = MetricsCollector()

# In your health check / metrics endpoint:
@app.get("/metrics")
def get_metrics():
    return metrics.summary()
```

## Alerting Example

```python
from pyresilience import (
    resilient, CircuitBreakerConfig, EventType, JsonEventLogger, MetricsCollector,
)

json_logger = JsonEventLogger()
metrics = MetricsCollector()

def alert_on_circuit_open(event):
    if event.event_type == EventType.CIRCUIT_OPEN:
        send_slack_alert(
            f"Circuit breaker opened for {event.function_name}: {event.error}"
        )
    elif event.event_type == EventType.CIRCUIT_CLOSED:
        send_slack_alert(
            f"Circuit breaker recovered for {event.function_name}"
        )

@resilient(
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
    listeners=[json_logger, metrics, alert_on_circuit_open],
)
def payment_service():
    ...
```

## OpenTelemetry

`OpenTelemetryListener` adds each resilience event as a span event to the span that is current when the event fires, for example the span of an instrumented web request. It does not create spans: with no recording span, the event is dropped.

```python
import requests
from pyresilience import resilient, RetryConfig
from pyresilience.contrib.otel import OpenTelemetryListener

otel = OpenTelemetryListener()

@resilient(retry=RetryConfig(max_attempts=3), listeners=[otel])
def call_api():
    return requests.get("https://api.example.com").json()
```

Each span event is named `pyresilience.<event>`, for example `pyresilience.retry`. Its attributes are `pyresilience.event` and `pyresilience.function`, plus `pyresilience.attempt`, `pyresilience.error_type`, `pyresilience.error_message` and `pyresilience.detail` when they are set. Values from `resilience_context` are not exported.

!!! note
    Requires the `opentelemetry-api` package. Install with `pip install opentelemetry-api opentelemetry-sdk`.

## Prometheus

`PrometheusListener` records a counter and a histogram with the official `prometheus-client` library.

```python
import requests
from pyresilience import resilient, RetryConfig
from pyresilience.contrib.prometheus import PrometheusListener

prom = PrometheusListener(namespace="myapp")

@resilient(retry=RetryConfig(max_attempts=3), listeners=[prom])
def call_api():
    return requests.get("https://api.example.com").json()
```

Exported metrics:

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `myapp_events_total` | Counter | `event_type`, `function_name` | Total events by type and function |
| `myapp_call_duration_seconds` | Histogram | `function_name` | Duration of the successful attempt (SUCCESS events) |

The histogram measures only the attempt that succeeded, not failed attempts and retry waits before it. For the time of the whole call, retries included, use the `MetricsCollector` latencies.

The metrics are registered in the default `prometheus-client` registry, so create one `PrometheusListener` per namespace and share it. A second one with the same namespace raises `ValueError` (duplicated timeseries).

!!! note
    Requires the `prometheus-client` package. Install with `pip install prometheus-client`.

## Health Check

`health_check()` returns the circuit breaker state and failure count for each name in a registry:

```python
from pyresilience import CircuitBreakerConfig, ResilienceConfig, ResilienceRegistry, health_check

registry = ResilienceRegistry()
registry.register("payment-api", ResilienceConfig(circuit_breaker=CircuitBreakerConfig()))

@registry.decorator("payment-api")
def charge(amount: float) -> dict:
    ...

status = health_check(registry)
# {"payment-api": {"circuit_breaker": {"state": "closed", "failure_count": 0}}}
```

A name appears only when its config has a circuit breaker and a function has been decorated with it. Rate limiters, bulkheads and in-flight calls are not reported; `get_in_flight_count()` counts in-flight calls for all functions once `enable_in_flight_tracking()` has been called.

Expose it from your health endpoint:

```python
from fastapi import FastAPI
from pyresilience import ResilienceRegistry, health_check

app = FastAPI()
registry = ResilienceRegistry()  # the registry your services use

@app.get("/health/resilience")
def resilience_health():
    return health_check(registry)
```

## Related pages

- [Replacing backoff's `on_backoff` and `on_giveup` handlers](../migration/from-backoff.md#handlers-and-logging-on_backoff-on_giveup)
- [Micrometer vs Prometheus and OpenTelemetry listeners](../getting-started/resilience4j-python.md#micrometer-vs-prometheus-and-opentelemetry-listeners)
