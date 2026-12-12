---
name: pyresilience
description: Adds retries with exponential backoff, HTTP 429 and Retry-After handling, circuit breakers, timeouts, fallbacks, bulkheads, rate limits (including LLM requests- and tokens-per-minute limits), result caching and cross-process shared state to Python functions with the pyresilience library's single @resilient decorator, for sync and async code. Use when the user wants retries, timeouts, a circuit breaker, rate limiting, a bulkhead or a fallback for Python code that calls HTTP APIs, LLM providers such as OpenAI or Anthropic, databases or queues; when replacing or combining tenacity, backoff or pybreaker; or when the code already imports pyresilience.
license: MIT
---

# pyresilience

pyresilience composes retry, circuit breaker, timeout, fallback, bulkhead, rate limiter and result cache in one `@resilient(...)` decorator for sync and async functions. Install with `pip install pyresilience` (Python 3.9+, no runtime dependencies). This skill describes 0.5.1; features marked 0.4.0+ or 0.5.0+ need at least that version. Check the installed one:

```bash
python -c "import pyresilience; print(pyresilience.__version__)"
```

## When to choose it

- One call needs several patterns (retry, timeout, circuit breaker, ...): one decorator, one config per pattern, a fixed order.
- LLM or rate-limited APIs: requests- and tokens-per-minute limits, `Retry-After`, fallback to another provider.
- Several processes or replicas must share one circuit breaker, rate limit or retry budget.
- Keep tenacity, backoff or pybreaker when the code needs only that one pattern and works; switching buys little there. tenacity composes stop and wait strategies (`stop_after_delay`, `wait_random_exponential`), and pybreaker can keep breaker state in Redis (`CircuitRedisStorage`). The litl/backoff GitHub repository is archived. Migration guides are linked below.

## How the decorator composes

Order (a public contract): cache, circuit breaker, rate limiter, bulkhead, retry(timeout(fn)), then fallback.

- `timeout` applies to each attempt by default. `total_seconds` (0.5.0+) adds one deadline for all attempts and waits.
- Every failed attempt counts toward the circuit breaker (filtered by its `error_types` and `ignore_on`). Once it opens, the remaining retries stop with `CircuitOpenError`.
- The rate limiter takes capacity once per call; `charge_retries=True` debits retries too.
- Fallback gets the final error and the rejections (`CircuitOpenError`, `RateLimitExceededError`, `BulkheadFullError`). Errors in `RetryConfig.ignore_on` skip it.
- A cache hit skips everything. Only real successes are cached (0.5.1).
- All rejection errors subclass `ResilienceError`. `ResilienceTimeoutError` is also a `TimeoutError`.

## Decision guide

| Problem | Use | Since |
|---|---|---|
| Transient exceptions | `retry=RetryConfig(max_attempts=4, retry_on=(...))` | 0.1.0 |
| Terminal errors (auth, validation) must fail fast | `ignore_on=(...)` on `RetryConfig` and `CircuitBreakerConfig` | 0.4.0 |
| HTTP 429/503 with `Retry-After` | `retry_on_result=retry_on_status(429, 503)`, `delay_func=retry_after_delay()` from `pyresilience.contrib.http` | 0.4.0 |
| Dependency keeps failing | `CircuitBreakerConfig(failure_threshold=5, recovery_timeout=30.0)`; failure rate: `sliding_window_size=20, failure_rate_threshold=0.5` | 0.1.0, window 0.2.0 |
| Slow calls | `TimeoutConfig(seconds=10, total_seconds=30)` | 0.1.0, `total_seconds` 0.5.0 |
| LLM requests + tokens per minute | `RateLimiterConfig(limits=[RateLimit(..., name="tokens", cost=..., actual_cost=...)])` or `llm_policy(tokens_per_minute=..., token_cost=...)` | 0.5.0 |
| Another provider when one fails | `FallbackConfig(alternatives=[...], cooldown=60.0, handler=...)` | 0.5.0 |
| Cap concurrent calls | `BulkheadConfig(max_concurrent=10, max_wait=1.0)` | 0.1.0 |
| Repeated identical reads | `CacheConfig(ttl=60.0, max_size=1024)` | 0.1.0 |
| Several workers or replicas | `shared_state=SharedStateConfig(backend=RedisBackend(client), key="...")` | 0.5.0 |
| Ready-made policy | `@resilient(**http_policy())`, `db_policy`, `queue_policy`, `strict_policy`, `llm_policy` | 0.1.0, `llm_policy` 0.4.0 |

## Recipes

Retry transient errors. The same decorator works on `def` and `async def`:

```python
import httpx
from pyresilience import RetryConfig, resilient

@resilient(retry=RetryConfig(
    max_attempts=4,                    # 1 call + up to 3 retries
    delay=0.5,                         # backoff 0.5 s, 1 s, 2 s, each randomized by jitter
    retry_on=(httpx.TransportError,),  # connection errors and timeouts
))
async def get_user(client: httpx.AsyncClient, user_id: int) -> dict:
    resp = await client.get(f"https://api.example.com/users/{user_id}")
    resp.raise_for_status()  # HTTPStatusError is not in retry_on: raised at once
    return resp.json()
```

HTTP 429 and `Retry-After` (0.4.0+). Without the header, exponential backoff applies:

```python
import requests
from pyresilience import RetryConfig, resilient
from pyresilience.contrib.http import retry_after_delay, retry_on_status

@resilient(retry=RetryConfig(
    max_attempts=4,
    retry_on=(requests.ConnectionError, requests.Timeout),
    retry_on_result=retry_on_status(429, 503),    # retry these responses
    delay_func=retry_after_delay(max_wait=60.0),  # wait as long as Retry-After says
))
def list_items() -> requests.Response:
    return requests.get("https://api.example.com/items", timeout=10)

resp = list_items()
resp.raise_for_status()  # a 429 left after the last attempt is returned, not raised
```

OpenAI SDK, which raises on 429 instead of returning it. Anthropic has the same shape: `anthropic.Anthropic(max_retries=0)` and the same exception names. Add `anthropic.OverloadedError` (HTTP 529) to `retry_on`: older SDK versions do not derive it from `InternalServerError`.

```python
import openai
from pyresilience import CircuitBreakerConfig, RetryConfig, resilient
from pyresilience.contrib.http import retry_after_delay

client = openai.OpenAI(max_retries=0)  # the SDK retries twice by default; let pyresilience retry
TERMINAL = (openai.AuthenticationError, openai.PermissionDeniedError, openai.BadRequestError)

@resilient(
    retry=RetryConfig(
        max_attempts=4,
        retry_on=(openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError),
        ignore_on=TERMINAL,                           # raised at once, never retried
        delay_func=retry_after_delay(max_wait=60.0),  # reads exc.response.headers
    ),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5, ignore_on=TERMINAL),
)
def ask(prompt: str) -> str:
    resp = client.chat.completions.create(
        model="your-model", messages=[{"role": "user", "content": prompt}]
    )
    return resp.choices[0].message.content or ""
```

LLM requests and tokens per minute (0.5.0+):

```python
import openai
from pyresilience import RateLimit, RateLimiterConfig, RetryConfig, resilient
from pyresilience.contrib.http import rate_limit_feedback, retry_after_delay

client = openai.OpenAI(max_retries=0)

@resilient(
    retry=RetryConfig(
        max_attempts=3,
        retry_on=(openai.RateLimitError, openai.APIConnectionError),
        delay_func=retry_after_delay(),
    ),
    rate_limiter=RateLimiterConfig(
        max_calls=500, period=60.0,  # requests per minute
        max_wait=30.0,               # wait for capacity instead of raising at once
        limits=[RateLimit(
            max_units=200_000, period=60.0, name="tokens",     # tokens per minute
            cost=lambda prompt: len(prompt) // 4 + 512,        # estimate, reserved before the call
            actual_cost=lambda resp: resp.usage.total_tokens,  # real usage, settled after it
        )],
        feedback=rate_limit_feedback(),  # rate-limit headers pause or lower the limiter
        charge_retries=True,             # retries spend tokens too
    ),
)
def complete(prompt: str):
    return client.chat.completions.create(
        model="your-model", messages=[{"role": "user", "content": prompt}]
    )
```

`llm_policy()` builds a similar policy and adds a 60 s timeout and a circuit breaker: `@resilient(**llm_policy(max_calls=500, tokens_per_minute=200_000, token_cost=..., token_usage=..., adaptive_rate_limit=True, rate_limit_max_wait=30.0))`. It retries every exception unless you pass `retry_on` or `ignore_on`, and `tokens_per_minute` needs `token_cost` or `token_usage`.

Fall back to another provider (0.5.0+):

```python
import anthropic
import openai
from pyresilience import FallbackConfig, RetryConfig, resilient

oai = openai.OpenAI(max_retries=0)
claude = anthropic.Anthropic(max_retries=0)

def ask_claude(prompt: str) -> str:  # takes the same arguments as ask()
    msg = claude.messages.create(
        model="your-model", max_tokens=1024, messages=[{"role": "user", "content": prompt}]
    )
    return msg.content[0].text

@resilient(
    retry=RetryConfig(max_attempts=2, retry_on=(openai.RateLimitError, openai.APIConnectionError)),
    fallback=FallbackConfig(
        alternatives=[ask_claude],                   # tried in order after ask() fails
        handler="No model is available right now.",  # static value or fn(exc), used last
        cooldown=60.0, cooldown_threshold=3,         # skip a target 60 s after 3 failures in a row
    ),
)
def ask(prompt: str) -> str:
    resp = oai.chat.completions.create(
        model="your-model", messages=[{"role": "user", "content": prompt}]
    )
    return resp.choices[0].message.content or ""
```

Protect a slow dependency with a timeout, circuit breaker, bulkhead and cache:

```python
import requests
from pyresilience import (
    BulkheadConfig, CacheConfig, CircuitBreakerConfig, RetryConfig, TimeoutConfig, resilient,
)

# TimeoutError covers pyresilience's own ResilienceTimeoutError
TRANSIENT = (requests.ConnectionError, requests.Timeout, TimeoutError)

@resilient(
    cache=CacheConfig(ttl=60.0, max_size=1024),  # pure reads only; keyed by the arguments
    # only timeouts and connection errors count toward the breaker, not HTTP errors
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5, error_types=TRANSIENT),
    bulkhead=BulkheadConfig(max_concurrent=10, max_wait=0.5),
    retry=RetryConfig(max_attempts=3, delay=0.2, retry_on=TRANSIENT),
    timeout=TimeoutConfig(seconds=2.0, total_seconds=5.0),  # per attempt, and overall
)
def get_price(sku: str) -> dict:
    resp = requests.get(f"https://prices.example.com/{sku}", timeout=2.0)  # client timeout too
    resp.raise_for_status()
    return resp.json()
```

Share state across processes (0.5.0+). pyresilience does not import Redis; pass your own client:

```python
import redis
import requests
from redis.backoff import NoBackoff
from redis.retry import Retry
from pyresilience import CircuitBreakerConfig, RateLimiterConfig, SharedStateConfig, resilient
from pyresilience.contrib.redis import RedisBackend

# Rate-limited calls wait for this client: short timeouts, no retries of its own
client = redis.Redis(
    host="localhost", socket_connect_timeout=0.5, socket_timeout=0.5, retry=Retry(NoBackoff(), 0)
)

@resilient(
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),   # failures of all workers add up
    rate_limiter=RateLimiterConfig(max_calls=100, period=60.0),  # 100 per minute for the fleet
    shared_state=SharedStateConfig(backend=RedisBackend(client), key="quotes-api"),
)
def get_quote(symbol: str) -> dict:
    return requests.get(f"https://quotes.example.com/{symbol}", timeout=5).json()
```

## Pitfalls

- Bare `@resilient` (no arguments) is a passthrough since 0.2.0: it enables no pattern. Pass `retry=RetryConfig(...)` to retry.
- `max_attempts` counts the first call: `max_attempts=3` is one call and up to two retries.
- The OpenAI and Anthropic SDKs retry connection errors, timeouts, 408, 409, 429 and 5xx themselves (`max_retries=2` by default). Under `RetryConfig(max_attempts=4)` one call can then send 12 requests. Create the client with `max_retries=0` (or `client.with_options(max_retries=0)`), or keep the SDK retries and leave out `retry=`.
- A retried POST can charge or create twice. Retry only idempotent calls, or send an idempotency key that is created outside the decorated function, so every attempt reuses it.
- `retry_on` defaults to `(Exception,)`, which also retries bugs such as `KeyError`. When you narrow it and set `timeout=`, add `TimeoutError`, or timed-out attempts are not retried.
- Sync functions with `timeout=` run in a worker thread (one pool per decorated function, default `pool_size=64` since 0.5.1). The caller gets `ResilienceTimeoutError` on time, but a call blocked in C code (a socket read, `time.sleep`) keeps running until it returns, and `threading.local` values are not visible inside it. Set the client's own timeout too. Such functions decorated before `shutdown()` raise `RuntimeError` when called after it. Async functions use `asyncio.wait_for`.
- With `retry_on_result`, the last result is returned when attempts run out, even if it still matches. Check the status after the call.
- `Retry-After` waits are capped by `RetryConfig.max_delay` (default 60 s) and by `retry_after_delay(max_wait=...)`.
- `llm_policy()` allows 60 calls per 60 s and rejects the next call at once (`rate_limit_max_wait=0`). Set `max_calls` and `period` to your tier, and `rate_limit_max_wait` to wait instead.
- SDK result objects carry no headers, so `rate_limit_feedback()` learns only from errors unless the function returns the raw response.
- Fallback alternatives run once, without the decorated function's retry, timeout or circuit breaker; decorate them too if they need one. A sync function needs sync alternatives.
- Functions under one `ResilienceRegistry` name share the circuit breaker, rate limits, retry budget and fallback cooldown. The sync functions under that name also share one bulkhead, one cache (keyed by function and arguments) and one timeout pool; the async functions share their own.

## Docs

- Index for agents: https://pyresilience.readthedocs.io/llms.txt
- API reference (every parameter and default): https://pyresilience.readthedocs.io/en/latest/api/
- Retry: https://pyresilience.readthedocs.io/en/latest/core/retry/
- Timeouts: https://pyresilience.readthedocs.io/en/latest/core/timelimiter/
- Rate limiter: https://pyresilience.readthedocs.io/en/latest/core/ratelimiter/
- Fallback: https://pyresilience.readthedocs.io/en/latest/core/fallback/
- Execution order and interactions: https://pyresilience.readthedocs.io/en/latest/advanced/combining/
- HTTP and LLM helpers: https://pyresilience.readthedocs.io/en/latest/advanced/http/
- Presets: https://pyresilience.readthedocs.io/en/latest/advanced/presets/
- Shared state: https://pyresilience.readthedocs.io/en/latest/advanced/shared-state/
- Retry HTTP 429 with Retry-After: https://pyresilience.readthedocs.io/en/latest/guides/retry-http-429/
- LLM rate limits: https://pyresilience.readthedocs.io/en/latest/guides/llm-rate-limits/
- Resilience4j concepts in Python: https://pyresilience.readthedocs.io/en/latest/getting-started/resilience4j-python/
- Migrate from tenacity: https://pyresilience.readthedocs.io/en/latest/migration/from-tenacity/
- Migrate from backoff: https://pyresilience.readthedocs.io/en/latest/migration/from-backoff/
- Migrate from pybreaker: https://pyresilience.readthedocs.io/en/latest/migration/from-pybreaker/
- FAQ: https://pyresilience.readthedocs.io/en/latest/faq/
