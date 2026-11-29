# Observability

pyresilience provides a unified event system for monitoring all resilience patterns. Every retry, timeout, circuit state change, and rejection emits an event that you can observe, log, and measure.

## Event System

Every resilience action emits a `ResilienceEvent`:

```python
from pyresilience import ResilienceEvent, EventType

@dataclass(frozen=True)
class ResilienceEvent:
    event_type: EventType        # What happened
    function_name: str           # Which function
    attempt: int = 0             # Current attempt number
    error: BaseException = None  # The exception, if any
    detail: str = ""             # Additional context
    context: Optional[dict] = None  # Request-scoped metadata (from resilience_context)
    duration: Optional[float] = None  # Duration of the successful attempt in seconds (set on SUCCESS events)
```

### Event Types

| Event | When Emitted |
|-------|-------------|
| `RETRY` | A retry attempt is about to be made |
| `RETRY_EXHAUSTED` | All retry attempts have been used |
| `TIMEOUT` | A call exceeded its time limit |
| `CIRCUIT_OPEN` | Circuit breaker opened or rejected a call |
| `CIRCUIT_HALF_OPEN` | Circuit breaker entered half-open state |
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
@resilient(
    retry=RetryConfig(max_attempts=3),
    listeners=[logger, metrics, alerter],
)
def critical_function():
    ...
```

!!! note
    Listener exceptions are logged as warnings (via `logging.warning()`) to prevent broken observability from being silently swallowed, while still protecting the application from listener failures.

## JsonEventLogger

Structured JSON logging out of the box:

```python
from pyresilience import resilient, RetryConfig, JsonEventLogger

logger = JsonEventLogger()  # Uses Python's logging module

@resilient(retry=RetryConfig(max_attempts=3), listeners=[logger])
def my_function():
    return do_work()
```

Output:

```json
{"event_type": "retry", "function_name": "my_function", "attempt": 1, "detail": "retrying in 1.00s", "error_type": "ConnectionError", "error_message": "Connection refused"}
{"event_type": "success", "function_name": "my_function", "attempt": 2}
```

### Custom Logger

```python
import logging

my_logger = logging.getLogger("resilience")
json_logger = JsonEventLogger(logger=my_logger, level=logging.WARNING)
```

### Performance

`JsonEventLogger` automatically uses `orjson` if installed for ~10x faster JSON serialization:

```bash
pip install pyresilience[fast]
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

Export metrics to Prometheus, Datadog, etc.:

```python
from pyresilience import MetricsCollector

metrics = MetricsCollector()

# In your health check / metrics endpoint:
@app.get("/metrics")
def get_metrics():
    return metrics.summary()
```

## Alerting Example

```python
from pyresilience import EventType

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

`OpenTelemetryListener` emits spans and attributes for each resilience event, integrating with the OpenTelemetry SDK.

```python
from pyresilience import resilient, RetryConfig
from pyresilience.contrib.otel import OpenTelemetryListener

otel = OpenTelemetryListener()

@resilient(retry=RetryConfig(max_attempts=3), listeners=[otel])
def call_api():
    return requests.get("https://api.example.com").json()
```

Each event creates a span with attributes like `resilience.event_type`, `resilience.function_name`, `resilience.attempt`, and `resilience.context.*` (from `resilience_context`).

!!! note
    Requires the `opentelemetry-api` package. Install with `pip install opentelemetry-api opentelemetry-sdk`.

## Prometheus

`PrometheusListener` exports counters and histograms to Prometheus via the official client library.

```python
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
| `myapp_call_duration_seconds` | Histogram | `function_name` | Call duration on SUCCESS events |

The histogram is only observed when `event.duration` is set (i.e., on SUCCESS events), so it accurately tracks successful call latencies without polluting data with non-call events like retries or circuit opens.

!!! note
    Requires the `prometheus-client` package. Install with `pip install prometheus-client`.

## Health Check

`health_check()` returns a summary of resilience state for all registered functions in a registry:

```python
from pyresilience import ResilienceRegistry, health_check

registry = ResilienceRegistry()
# ... register configs and decorate functions ...

status = health_check(registry)
```

Returns a dict like:

```python
{
    "payment-api": {
        "circuit_breaker": "closed",
        "in_flight": 3,
        "rate_limiter_available": True,
    },
    "inventory-service": {
        "circuit_breaker": "open",
        "in_flight": 0,
        "rate_limiter_available": True,
    },
}
```

Expose it from your health endpoint:

```python
@app.get("/health/resilience")
def resilience_health():
    return health_check(registry)
```
