---
title: "Python Resilience Library: Retry, Circuit Breaker"
description: "pyresilience is a Python resilience library with no dependencies: retry, circuit breaker, timeout, fallback, bulkhead, rate limiter and cache in one decorator."
---

# pyresilience: Python Resilience Library

pyresilience is a Python resilience library with no runtime dependencies: retry with exponential backoff, circuit breaker, timeout, fallback, bulkhead, rate limiter and cache, configured in one `@resilient()` decorator for sync and asyncio functions.

Instead of stacking multiple decorators from different libraries, define your entire resilience policy in a single `@resilient()` call.

!!! tip "Moving from another library?"
    Read the migration guides from [tenacity](migration/from-tenacity.md), [backoff](migration/from-backoff.md) and [pybreaker](migration/from-pybreaker.md). If you know Resilience4j from Java, see [Resilience4j for Python](getting-started/resilience4j-python.md). Common questions are answered in the [FAQ](faq.md).

## Why pyresilience?

Existing Python libraries solve individual problems well:

- **tenacity** — retry only
- **pybreaker** — circuit breaker only
- **wrapt_timeout_decorator** — timeout only

Combining them means stacking decorators, each with its own config and its own hooks. **pyresilience** configures all patterns in one decorator, runs them in a fixed order and reports them through one event system. If you need only one of these patterns, the dedicated library remains a reasonable choice.

## All Seven Patterns

| Module | Config | Description |
|--------|--------|-------------|
| Circuit Breaker | `CircuitBreakerConfig` | Prevents calls to failing services |
| Retry | `RetryConfig` | Retries failed calls with backoff |
| Bulkhead | `BulkheadConfig` | Limits concurrent executions |
| Timeout | `TimeoutConfig` | Enforces per-call time limits |
| Rate Limiter | `RateLimiterConfig` | Limits call rate per time window |
| Cache | `CacheConfig` | Caches successful results |
| Fallback | `FallbackConfig` | Graceful degradation on failure |

## At a Glance

```python
import requests
from pyresilience import resilient, RetryConfig, TimeoutConfig, CircuitBreakerConfig

@resilient(
    retry=RetryConfig(max_attempts=3, delay=1.0),
    timeout=TimeoutConfig(seconds=10),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
)
def call_payment_api(amount: float) -> dict:
    return requests.post("https://payments.example.com/charge", json={"amount": amount}).json()
```

This single decorator:

1. **Retries** a failed call with exponential backoff, up to 3 attempts in total (the first call and 2 retries)
2. **Times out** each attempt after 10 seconds
3. **Opens the circuit** after 5 failed attempts in a row (retries count), blocking further calls until recovery

All patterns work together, with a unified event system for observability.

## Key Features

- **All 7 resilience patterns** in one library
- **One decorator** — `@resilient()` combines everything
- **Zero dependencies** — pure Python stdlib
- **Full async support** — auto-detects sync vs async
- **Type-safe** — strict mypy compatible, `py.typed` marker
- **Sliding window circuit breaker** — failure rate % threshold, slow call detection
- **Retry on result** — retry based on return values, not just exceptions
- **Retry budget** — a token bucket that caps retries per function or per registry name
- **Composable timeouts** — per-attempt limit, overall deadline, or both, plus a stream idle timeout
- **Rate limiting for LLM APIs** — several limits at once, weighted calls, token reconciliation, limits that follow `Retry-After` and rate-limit headers
- **Fallback alternatives with cooldown** — route a failing call to another provider and skip the one that is down
- **Shared state** — one circuit breaker, rate limit and retry budget across processes through a pluggable backend (in-memory, Redis)
- **Context propagation** — request-scoped metadata in every event via `resilience_context`
- **Opinionated presets** — `http_policy()`, `db_policy()`, `queue_policy()`, `strict_policy()`, `llm_policy()`
- **Observability** — JSON logging, metrics, OpenTelemetry span events, Prometheus counters/histograms
- **Health check** — circuit breaker state and failure count for each registry name
- **Graceful shutdown** — drain in-flight calls with configurable timeout
- **Optional performance backends** — uvloop + orjson
- **Python 3.9+** — CI tests 3.10 through 3.15 on Linux, macOS and Windows
- **Production/Stable** — 1039 tests, 98% branch coverage, about 10x lower per-call overhead than tenacity in the happy-path benchmark ([details](advanced/performance.md#vs-competitors))

## Why Not Just Tenacity + PyBreaker?

With separate libraries, you end up stacking decorators that don't share state:

```python
# Three libraries, three configs, three sets of hooks
import requests
from tenacity import retry, stop_after_attempt, wait_exponential
from pybreaker import CircuitBreaker
from wrapt_timeout_decorator import timeout

breaker = CircuitBreaker(fail_max=5)

@timeout(10)
@breaker
@retry(stop=stop_after_attempt(3), wait=wait_exponential())
def call_api():
    return requests.get("https://api.example.com/data").json()
# No rate limiting or caching. The breaker wraps the whole retry loop, so it counts
# one failure per call, not per attempt. The timeout covers the whole call, retry waits included.
```

With pyresilience, everything is coordinated through one decorator:

```python
import requests
from pyresilience import resilient, RetryConfig, TimeoutConfig, CircuitBreakerConfig
from pyresilience import FallbackConfig, RateLimiterConfig, CacheConfig

@resilient(
    retry=RetryConfig(max_attempts=3, delay=1.0),
    timeout=TimeoutConfig(seconds=10),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
    fallback=FallbackConfig(handler=lambda e: {"error": "service unavailable"}),
    rate_limiter=RateLimiterConfig(max_calls=100, period=60.0),
    cache=CacheConfig(max_size=256, ttl=300.0),
)
def call_api():
    return requests.get("https://api.example.com/data").json()
# One decorator, one config, one set of events.
```

The circuit breaker counts every failed attempt, retries included, and is checked again before each retry. A cache hit skips the entire pipeline. One event system observes everything.

## Observability at a Glance

Every resilience event — retries, circuit state changes, rate limit hits — can be observed with listeners:

```python
from pyresilience import resilient, RetryConfig, CircuitBreakerConfig
from pyresilience import JsonEventLogger, MetricsCollector, EventType

logger = JsonEventLogger()
metrics = MetricsCollector()

def alert_on_circuit_open(event):
    if event.event_type == EventType.CIRCUIT_OPEN:
        print(f"ALERT: Circuit opened for {event.function_name}")

@resilient(
    retry=RetryConfig(max_attempts=3),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
    listeners=[logger, metrics, alert_on_circuit_open],
)
def payment_service(amount: float):
    return process_payment(amount)

# After some calls, check metrics:
# metrics.summary() -> {"payment_service": {"events": {...}, "total_calls": 150, "success_rate": 0.96, ...}}
```

See [Observability](advanced/observability.md) for the full event system, JSON logging, and metrics collection.

## FastAPI Integration

Use pyresilience with FastAPI's dependency injection for per-route resilience:

```python
from fastapi import Depends, FastAPI
from pyresilience import ResilienceConfig, RetryConfig, CircuitBreakerConfig
from pyresilience.contrib.fastapi import ResilientDependency

app = FastAPI()

payment_resilience = ResilientDependency(ResilienceConfig(
    retry=RetryConfig(max_attempts=3),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
))

@app.post("/charge")
async def charge(
    amount: float,
    resilience: ResilientDependency = Depends(payment_resilience),
):
    return await resilience.call(payment_service.charge, amount)
```

Also supports [Django and Flask](advanced/frameworks.md).

## Next Steps

- [Installation](getting-started/installation.md) — pip, uv or Poetry
- [Quick Start](getting-started/quickstart.md) — Your first resilient function
- [Core Modules](core/circuitbreaker.md) — Deep dive into each pattern
- [Observability](advanced/observability.md) — Logging, metrics, and alerting
- [Framework Integrations](advanced/frameworks.md) — FastAPI, Django, Flask
- [Retry HTTP 429 with Retry-After](guides/retry-http-429.md) — requests, httpx, aiohttp and the LLM SDKs
- [OpenAI and Anthropic rate limits](guides/llm-rate-limits.md) — requests and tokens per minute
- [Python resilience libraries compared](getting-started/comparison.md) — tenacity, backoff, stamina, pybreaker
- [llms.txt](https://pyresilience.readthedocs.io/llms.txt) — an index of these docs for AI agents
