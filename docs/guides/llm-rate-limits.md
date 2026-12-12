---
title: OpenAI and Anthropic rate limits in Python (RPM, TPM)
description: Rate limit OpenAI and Anthropic API calls in Python by requests and tokens per minute, follow Retry-After headers, and fall back to another LLM provider.
---

# OpenAI and Anthropic rate limits in Python: requests and tokens per minute

To stay under OpenAI and Anthropic rate limits in Python, count requests per minute (RPM) and tokens per minute (TPM) on the client before each call, and let the provider's 429 responses and rate-limit headers correct that count. pyresilience rate limits LLM API calls with one decorator: `RateLimiterConfig` limits requests, and a `RateLimit` named `"tokens"` reserves an estimated token count before the call and settles the real usage from the response afterwards. The same decorator can follow `Retry-After`, share the limits across workers through Redis, and fall back to another provider.

!!! note "Versions"
    Token limits, server feedback, `charge_retries`, fallback `alternatives` and `cooldown`, `SharedStateConfig`, and `TimeoutConfig(total_seconds=..., stream_idle_seconds=...)` were added in pyresilience 0.5.0. Use 0.5.1 or later: it raised the default thread pool of a sync function with a timeout from 4 to 64 threads, which matters when many slow LLM calls run at once. `llm_policy()` exists since 0.4.0; its token and feedback options since 0.5.0.

    ```bash
    pip install "pyresilience>=0.5.1" openai anthropic
    ```

    The examples were tested with openai 3.68 and anthropic 2.20, and on Python 3.9 with openai 2.48 and anthropic 0.125, the newest releases that install there. Replace the model names with ones your account can use.

## How do I limit requests and tokens per minute for the OpenAI API?

Use two limits: `max_calls` counts requests per minute, and a `RateLimit` named `"tokens"` counts tokens per minute (a TPM rate limiter). Set both a little below your account's limits; the provider's dashboard and its rate-limit headers show the real values.

```python
from openai import OpenAI
from pyresilience import RateLimit, RateLimiterConfig, resilient

client = OpenAI(max_retries=0)  # retries are discussed below


def estimate_tokens(prompt: str, max_output: int = 500) -> int:
    # Rough on purpose: actual_cost replaces it with the real usage after the call
    return len(prompt) // 4 + max_output


@resilient(
    rate_limiter=RateLimiterConfig(
        max_calls=500,  # requests per minute
        period=60.0,
        max_wait=30.0,  # wait at most 30 s for capacity, else raise RateLimitExceededError
        limits=[
            RateLimit(
                max_units=200_000,  # tokens per minute
                period=60.0,
                name="tokens",
                cost=estimate_tokens,  # called with the same arguments as ask()
                actual_cost=lambda completion: completion.usage.total_tokens,
            )
        ],
    )
)
def ask(prompt: str, max_output: int = 500):
    return client.chat.completions.create(
        model="gpt-5.4-mini",
        messages=[{"role": "user", "content": prompt}],
        max_completion_tokens=max_output,
    )


print(ask("Name three uses of a token bucket.").choices[0].message.content)
```

What happens on each call:

| Moment | What the limiter does |
|---|---|
| Before the call | `estimate_tokens(prompt, max_output)` runs with the call's arguments. The call takes 1 from `"calls"` and the estimate from `"tokens"`: from both limits or from neither. |
| No capacity | If capacity frees up within `max_wait` seconds, the call waits for it (`time.sleep`, or `asyncio.sleep` in an `async def` function). Otherwise it raises `RateLimitExceededError` at once, naming the limit, for example `Rate limit exceeded (tokens)`. |
| After a successful call | `actual_cost(completion)` returns the real usage. Unused tokens go back; extra tokens are charged, which can delay the next calls. |
| After a failed call | The estimate stays charged. |

- Each limit is a token bucket that starts full and refills continuously at `max_units / period` per second. `max_calls=500, period=60.0` therefore allows a burst of 500 requests at once. Anthropic's rate-limit documentation notes that a per-minute limit may be enforced over shorter intervals (60 RPM as 1 request per second). To smooth bursts, state the request limit per second instead: `max_calls=8, period=1.0`.
- A call whose estimate is larger than `max_units` can never pass and is rejected at once, whatever `max_wait` says. Cap the estimate or split the input.
- The same configuration works on an `async def` function that uses `AsyncOpenAI`; waiting for capacity then does not block the event loop.
- Set a timeout. Both SDKs default to a 600-second read timeout: pass `timeout=` to the client, or add a [`TimeoutConfig`](../core/timelimiter.md) (`llm_policy()` adds one).
- The buckets live in the process. For several workers, see [sharing one limit](#how-do-i-share-one-rate-limit-across-workers).

## How do I estimate the token cost before the call?

`cost` only has to be close and on the safe side, because `actual_cost` corrects the count after the call. What the providers count differs:

- OpenAI's rate-limit guide counts a request as the larger of its `max_tokens` and an estimate from the request's character count, and recommends setting `max_tokens` close to the reply size you expect. That is why the examples add the output cap to the prompt estimate.
- Anthropic limits input tokens per minute (ITPM) and output tokens per minute (OTPM) separately. Its documentation says `max_tokens` does not count toward OTPM, and tokens read from the prompt cache do not count toward ITPM.
- For an exact prompt count, the Anthropic SDK has `client.messages.count_tokens(...)`, which is one more API request, and [tiktoken](https://pypi.org/project/tiktoken/) counts tokens for OpenAI models without an API call.

An estimate that is too high costs throughput until the call settles. One that is too low lets more calls through than the provider allows, and the extra tokens are charged afterwards.

## How do I follow Retry-After and x-ratelimit headers?

Turn off the SDK's own retries, let `RetryConfig` sleep for as long as `Retry-After` asks, and give the limiter a `feedback` function. A 429 with `Retry-After` then holds back every call that goes through this limiter, not only the one that received it.

```python
import openai
from openai import OpenAI
from pyresilience import RateLimit, RateLimiterConfig, RetryConfig, resilient
from pyresilience.contrib.http import rate_limit_feedback, retry_after_delay

client = OpenAI(max_retries=0)


def estimate_tokens(prompt: str, max_output: int = 500) -> int:
    return len(prompt) // 4 + max_output


@resilient(
    retry=RetryConfig(
        max_attempts=4,
        retry_on=(openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError),
        delay_func=retry_after_delay(max_wait=60.0),  # sleep as long as Retry-After says
    ),
    rate_limiter=RateLimiterConfig(
        max_calls=500,
        period=60.0,
        max_wait=30.0,
        limits=[
            RateLimit(
                max_units=200_000,
                period=60.0,
                name="tokens",  # rate_limit_feedback() reports token headers under this name
                cost=estimate_tokens,
                actual_cost=lambda raw: raw.parse().usage.total_tokens,
            )
        ],
        feedback=rate_limit_feedback(),  # reads Retry-After and x-ratelimit-* headers
    ),
)
def ask(prompt: str, max_output: int = 500):
    # with_raw_response keeps the HTTP headers; .parse() returns the usual ChatCompletion
    return client.chat.completions.with_raw_response.create(
        model="gpt-5.4-mini",
        messages=[{"role": "user", "content": prompt}],
        max_completion_tokens=max_output,
    )


completion = ask("Explain Retry-After in one sentence.").parse()
print(completion.choices[0].message.content)
```

- A 429 raises `openai.RateLimitError` with the HTTP response attached as `exc.response`. OpenAI's guide says `Retry-After` may be present on 429 and 503 responses. When it is, `retry_after_delay()` uses it for the retry sleep and `rate_limit_feedback()` pauses the limiter for the same time, so new calls wait (up to `max_wait`) or are rejected instead of adding more 429s. Without it, the retry uses exponential backoff.
- On success, the SDK's parsed `ChatCompletion` has no headers. `with_raw_response` returns the response with its `.headers`, and `.parse()` gives the usual object. The SDK caches the parsed result, so `actual_cost` and the caller can both call `.parse()`.
- `rate_limit_feedback()` maps `x-ratelimit-remaining-requests` to the `"calls"` limit and `x-ratelimit-remaining-tokens` to the limit named `"tokens"`. It only lowers a level, never raises it. When a remaining value is 0, it pauses until the matching reset (`x-ratelimit-reset-tokens: 6m0s` is understood). Pauses are capped at `max_pause`, 60 seconds by default. See [HTTP & LLM Helpers](../advanced/http.md#rate_limit_feedback) for every header it reads.
- `max_retries=0` matters. Both SDKs retry 408, 409, 429 and 5xx responses twice by default, inside `create()`, where neither the limiter nor your retry policy sees them, and the attempts multiply with yours.

## How do I rate limit the Anthropic API in Python?

Anthropic limits requests, input tokens and output tokens per minute separately, and reports each in `anthropic-ratelimit-*` response headers. Give each one its own limit. For tokens, `rate_limit_feedback()` reads only the combined `anthropic-ratelimit-tokens-remaining` header (into a limit named `"tokens"`), so a short feedback function reads the input and output headers:

```python
from typing import Optional

import anthropic
from pyresilience import RateLimit, RateLimitFeedback, RateLimiterConfig, RetryConfig, resilient
from pyresilience.contrib.http import retry_after_delay

client = anthropic.Anthropic(max_retries=0)

HEADER_TO_LIMIT = {
    "requests": "calls",
    "input-tokens": "input_tokens",
    "output-tokens": "output_tokens",
}


def anthropic_feedback(outcome) -> Optional[RateLimitFeedback]:
    """Read the anthropic-ratelimit-* headers into the three limits below."""
    response = getattr(outcome, "response", outcome)  # a raised APIStatusError carries it
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    remaining = {}
    for header, limit in HEADER_TO_LIMIT.items():
        value = headers.get(f"anthropic-ratelimit-{header}-remaining")
        if value is not None:
            remaining[limit] = float(value)
    retry_after = headers.get("retry-after")
    return RateLimitFeedback(
        retry_after=float(retry_after) if retry_after else None,
        remaining=remaining or None,
    )


def input_tokens_used(raw) -> int:
    usage = raw.parse().usage
    # Tokens written to the prompt cache count toward ITPM; tokens read from it do not
    return usage.input_tokens + (usage.cache_creation_input_tokens or 0)


@resilient(
    retry=RetryConfig(
        max_attempts=4,
        retry_on=(
            anthropic.RateLimitError,
            anthropic.APIConnectionError,
            anthropic.InternalServerError,
            anthropic.OverloadedError,
        ),
        delay_func=retry_after_delay(max_wait=60.0),
    ),
    rate_limiter=RateLimiterConfig(
        max_calls=66,  # about 4,000 requests per minute, spread over the minute
        period=1.0,
        max_wait=30.0,
        limits=[
            RateLimit(
                max_units=2_000_000,  # input tokens per minute
                period=60.0,
                name="input_tokens",
                cost=lambda prompt, max_tokens=1024: len(prompt) // 4,
                actual_cost=input_tokens_used,
            ),
            RateLimit(
                max_units=400_000,  # output tokens per minute
                period=60.0,
                name="output_tokens",
                cost=lambda prompt, max_tokens=1024: max_tokens,  # a reply never exceeds max_tokens
                actual_cost=lambda raw: raw.parse().usage.output_tokens,
            ),
        ],
        feedback=anthropic_feedback,
    ),
)
def ask_claude(prompt: str, max_tokens: int = 1024):
    return client.messages.with_raw_response.create(
        model="claude-haiku-5-5",
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}],
    )


message = ask_claude("What does ITPM stand for?").parse()
print(message.content[0].text)
```

- Take the three numbers from the Rate limits page of the Claude Console; they depend on your usage tier and the model.
- `OverloadedError` (HTTP 529) is listed on its own because older versions of the SDK do not derive it from `InternalServerError`.
- An exception raised inside a feedback function is logged on the `pyresilience` logger and ignored, so a malformed header never fails the call.
- Anthropic's documentation also describes ramp limits: after a sharp increase in usage, a request can get a 429 while you are still under your rate limits. The retry with `Retry-After` covers those; the client-side buckets cannot predict them.

## What does llm_policy() set up?

`llm_policy()` returns the keyword arguments for `@resilient`, with retry, timeout, circuit breaker and rate limiter set for LLM calls:

```python
import openai
from openai import OpenAI
from pyresilience import llm_policy, resilient

client = OpenAI(max_retries=0)


@resilient(
    **llm_policy(
        max_calls=500,  # requests per minute
        tokens_per_minute=200_000,
        token_cost=lambda prompt, max_output=500: len(prompt) // 4 + max_output,
        token_usage=lambda completion: completion.usage.total_tokens,
        adaptive_rate_limit=True,  # follow Retry-After and rate-limit headers
        rate_limit_max_wait=30.0,
        retry_on=(openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError),
        ignore_on=(
            openai.AuthenticationError,
            openai.PermissionDeniedError,
            openai.BadRequestError,
        ),
    )
)
def ask(prompt: str, max_output: int = 500):
    return client.chat.completions.create(
        model="gpt-5.4-mini",
        messages=[{"role": "user", "content": prompt}],
        max_completion_tokens=max_output,
    )


print(ask("What is a circuit breaker?").choices[0].message.content)
```

| Pattern | What `llm_policy()` configures, with its defaults |
|---|---|
| Retry | `max_attempts=4`; exponential backoff from `retry_delay=1.0` s; `Retry-After` honored up to `retry_after_max_wait=60` s; `retry_on` defaults to `(Exception,)`; `ignore_on` errors are raised at once |
| Retry on status | `retry_on_status_codes=(429, 500, 502, 503, 504)`, checked against a response object the function returns |
| Timeout | `timeout_seconds=60` per attempt |
| Circuit breaker | Opens after `circuit_failure_threshold=5` consecutive failures, for `circuit_recovery_seconds=30`; `ignore_on` errors do not count |
| Rate limiter | `max_calls=60` per `period=60` s. `tokens_per_minute` adds a limit named `"tokens"` with a 60 s period and debits every retry against the limits. `adaptive_rate_limit=True` adds `rate_limit_feedback()`. `rate_limit_max_wait=0` rejects at once |
| Bulkhead, fallback, listeners | Only when you pass `max_concurrent`, `fallback` or `listeners` |

- `retry_on_status_codes` only matches a response object that the function returns, such as one from requests or httpx. The SDKs raise exceptions instead, so set `retry_on` to their retryable errors. Otherwise every exception is retried, including a `TypeError` from your own code.
- 429 errors count as circuit breaker failures, so sustained rate limiting opens the circuit for 30 seconds: calls then raise `CircuitOpenError`, or go to the fallback. `llm_policy()` returns a plain `dict`; replace its `"circuit_breaker"` entry with your own `CircuitBreakerConfig(ignore_on=(openai.RateLimitError, ...))` if the breaker should count outages only.
- With a parsed `ChatCompletion`, the feedback only learns from errors. To read headers on every response, return `with_raw_response.create(...)` as shown [above](#how-do-i-follow-retry-after-and-x-ratelimit-headers) and use `token_usage=lambda raw: raw.parse().usage.total_tokens`.
- `llm_policy()` has no `retry_budget` or `shared_state` parameter. Pass them next to it: `@resilient(**llm_policy(...), retry_budget=RetryBudgetConfig(...))`.

See [Presets](../advanced/presets.md#llm_policy) for every parameter.

## Why does a 429 keep failing after every retry?

Not every 429 is a rate limit. OpenAI's rate-limit guide says billing problems also return 429, and that `error.code` tells them apart: `credit_balance_exhausted`, `project_spend_limit_exceeded` and `organization_spend_limit_exceeded`, with the error type `insufficient_quota`. Anthropic returns a 429 without a `retry-after` header when the monthly spend cap is reached, with `error.details.error_code` set to `enforced_spend_limit_reached`. Retrying these only spends attempts. Turn them into an exception that is listed in `ignore_on`:

```python
import openai
from openai import OpenAI
from pyresilience import llm_policy, resilient

client = OpenAI(max_retries=0)

BILLING_ERRORS = {
    "insufficient_quota",
    "credit_balance_exhausted",
    "project_spend_limit_exceeded",
    "organization_spend_limit_exceeded",
}


class OutOfQuota(Exception):
    """A 429 that no retry can fix."""


@resilient(**llm_policy(ignore_on=(OutOfQuota, openai.AuthenticationError)))
def ask(prompt: str):
    try:
        return client.chat.completions.create(
            model="gpt-5.4-mini",
            messages=[{"role": "user", "content": prompt}],
        )
    except openai.RateLimitError as exc:
        if exc.code in BILLING_ERRORS or exc.type in BILLING_ERRORS:
            raise OutOfQuota(exc.message) from exc
        raise


print(ask("Hello").choices[0].message.content)
```

`OutOfQuota` is raised on the first attempt: it is not retried, does not count as a circuit breaker failure, and does not start a fallback.

## How do I share one rate limit across workers?

Each process has its own buckets, so four Gunicorn workers with `max_calls=500` can send 2,000 requests per minute. `SharedStateConfig` counts every call in a shared backend, so the limit holds for all of them together. `RedisBackend` wraps a redis-py client that you create (`pip install redis`); pyresilience itself does not depend on Redis:

```python
import redis
from openai import OpenAI
from redis.backoff import NoBackoff
from redis.retry import Retry
from pyresilience import RateLimit, RateLimiterConfig, SharedStateConfig, resilient
from pyresilience.contrib.redis import RedisBackend

client = OpenAI(max_retries=0)

# Rate-limited calls wait for this client: keep its timeouts short and turn off its retries
redis_client = redis.Redis(
    host="localhost",
    port=6379,
    socket_connect_timeout=0.5,
    socket_timeout=0.5,
    retry=Retry(NoBackoff(), 0),
)


def estimate_tokens(prompt: str, max_output: int = 500) -> int:
    return len(prompt) // 4 + max_output


@resilient(
    rate_limiter=RateLimiterConfig(
        max_calls=500,
        period=60.0,
        max_wait=30.0,
        limits=[
            RateLimit(
                max_units=200_000,
                period=60.0,
                name="tokens",
                cost=estimate_tokens,
                actual_cost=lambda completion: completion.usage.total_tokens,
            )
        ],
    ),
    shared_state=SharedStateConfig(backend=RedisBackend(redis_client), key="openai-prod"),
)
def ask(prompt: str, max_output: int = 500):
    return client.chat.completions.create(
        model="gpt-5.4-mini",
        messages=[{"role": "user", "content": prompt}],
        max_completion_tokens=max_output,
    )


print(ask("Hello from one of many workers").choices[0].message.content)
```

- Every process that uses the same Redis and the same `key` shares the limits. Use one key per quota you share, for example one per API key or project.
- Redis holds fixed windows of one `period`, aligned to the wall clock; each process's own bucket still applies first. Fixed windows can admit up to twice the limit across a window boundary, so leave some headroom.
- `actual_cost` corrections reach the shared counter. Unused tokens are given back only while the window the call was counted in is still current.
- A `Retry-After` pause applies to the process that received it. The other processes learn it from their own responses.
- If Redis cannot be reached, `fail_open=True` (the default) keeps each process on its own limit, and `fail_open=False` rejects calls with `RateLimitExceededError`.

See [Shared State](../advanced/shared-state.md) for the details, the circuit breaker and retry budget, and forked workers.

## How do I fall back to another LLM provider?

`FallbackConfig(alternatives=[...])` calls the next provider with the same arguments when the first one fails. Both functions below return the same small `Reply` type, so the caller does not care which provider answered:

```python
from dataclasses import dataclass

import anthropic
import openai
from pyresilience import FallbackConfig, RateLimit, RateLimiterConfig, RetryConfig, resilient

openai_client = openai.OpenAI(max_retries=0)
anthropic_client = anthropic.Anthropic(max_retries=0)


@dataclass
class Reply:
    text: str
    tokens: int
    provider: str


def estimate_tokens(prompt: str, max_tokens: int = 500) -> int:
    return len(prompt) // 4 + max_tokens


@resilient(
    retry=RetryConfig(
        max_attempts=2,
        retry_on=(
            anthropic.RateLimitError,
            anthropic.APIConnectionError,
            anthropic.InternalServerError,
            anthropic.OverloadedError,
        ),
    ),
    rate_limiter=RateLimiterConfig(
        max_calls=50,
        period=60.0,
        limits=[
            RateLimit(
                max_units=40_000,
                period=60.0,
                name="tokens",
                cost=estimate_tokens,
                actual_cost=lambda reply: reply.tokens,
            )
        ],
    ),
)
def ask_claude(prompt: str, max_tokens: int = 500) -> Reply:
    message = anthropic_client.messages.create(
        model="claude-haiku-5-5",
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}],
    )
    used = message.usage.input_tokens + message.usage.output_tokens
    return Reply(message.content[0].text, used, "anthropic")


@resilient(
    retry=RetryConfig(
        max_attempts=3,
        retry_on=(openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError),
    ),
    rate_limiter=RateLimiterConfig(
        max_calls=500,
        period=60.0,
        max_wait=5.0,
        limits=[
            RateLimit(
                max_units=200_000,
                period=60.0,
                name="tokens",
                cost=estimate_tokens,
                actual_cost=lambda reply: reply.tokens,
            )
        ],
    ),
    fallback=FallbackConfig(
        alternatives=[ask_claude],  # called as ask_claude(prompt, max_tokens)
        cooldown=60.0,  # skip OpenAI for 60 s ...
        cooldown_threshold=3,  # ... after 3 failed calls in a row
    ),
)
def ask(prompt: str, max_tokens: int = 500) -> Reply:
    completion = openai_client.chat.completions.create(
        model="gpt-5.4-mini",
        messages=[{"role": "user", "content": prompt}],
        max_completion_tokens=max_tokens,
    )
    return Reply(completion.choices[0].message.content, completion.usage.total_tokens, "openai")


reply = ask("Give me one sentence about circuit breakers.")
print(reply.provider, reply.text)
```

- Order for a failing call: OpenAI with its retries, then `ask_claude` with the same arguments, then the last error. Add `handler=` to return a fixed answer instead of raising.
- Besides errors that survive the retries, the rejections pyresilience raises itself start the fallback: `RateLimitExceededError` when the OpenAI budget has no capacity within `max_wait`, and `CircuitOpenError` from an open circuit breaker. When the OpenAI token budget is spent, calls spill over to Anthropic.
- Errors that are not retried, such as `openai.BadRequestError`, still fall back. Errors listed in the primary's `RetryConfig.ignore_on` never do: list `openai.BadRequestError` there if a rejected request should fail instead of going to Claude.
- With `cooldown=60.0` and `cooldown_threshold=3`, three failed calls in a row make the next calls skip OpenAI for 60 seconds and go straight to Claude. Local rejections count toward the three.
- An alternative runs outside the primary's retry, timeout and rate limiter. Decorating `ask_claude` gives it its own, with Anthropic's limits.
- Every answer from an alternative emits a `FALLBACK_USED` event with the detail `alternative ask_claude`, and a cooldown emits `COOLDOWN`. See [Observability](../advanced/observability.md) for listeners.

See [Fallback](../core/fallback.md) for the handler, async alternatives and the cooldown rules.

## How do I time out a stalled streaming response?

A call with `stream=True` returns as soon as the response starts; the waiting happens while you read the stream. `stream_idle_seconds` bounds the wait for the first chunk and between two chunks:

=== "Sync"

    ```python
    from openai import OpenAI
    from pyresilience import TimeoutConfig, resilient

    client = OpenAI(max_retries=0)


    @resilient(timeout=TimeoutConfig(seconds=30.0, stream_idle_seconds=15.0))
    def stream_answer(prompt: str):
        return client.chat.completions.create(
            model="gpt-5.4-mini",
            messages=[{"role": "user", "content": prompt}],
            stream=True,
        )


    for chunk in stream_answer("Write a haiku about timeouts."):
        if chunk.choices and chunk.choices[0].delta.content:
            print(chunk.choices[0].delta.content, end="")
    ```

=== "Async"

    ```python
    import asyncio

    from openai import AsyncOpenAI
    from pyresilience import TimeoutConfig, resilient

    client = AsyncOpenAI(max_retries=0)


    @resilient(timeout=TimeoutConfig(seconds=30.0, stream_idle_seconds=15.0))
    async def stream_answer(prompt: str):
        return await client.chat.completions.create(
            model="gpt-5.4-mini",
            messages=[{"role": "user", "content": prompt}],
            stream=True,
        )


    async def main() -> None:
        async for chunk in await stream_answer("Write a haiku about timeouts."):
            if chunk.choices and chunk.choices[0].delta.content:
                print(chunk.choices[0].delta.content, end="")


    asyncio.run(main())
    ```

- `seconds=30.0` bounds the call that opens the stream. A stream that goes quiet for more than 15 seconds raises `ResilienceTimeoutError` from the loop.
- Once the stream has been returned, retries, the fallback and the circuit breaker no longer apply: an error halfway through the stream reaches your loop.
- `actual_cost` would receive the stream object, not the usage. On a streaming function with a token limit, leave `actual_cost` out: the estimate stays charged.
- With the Anthropic SDK, `client.messages.create(..., stream=True)` returns an iterator and is covered. `client.messages.stream(...)` returns a context manager, which pyresilience passes through without the idle limit.

See [TimeLimiter](../core/timelimiter.md#stream-idle-timeout) for how sync streams are read.

## How do I stop retry storms in an agent loop?

An agent calls the model many times for one task. When the provider degrades, every one of those calls retries, and the retries add load when there is least capacity. A retry budget caps the retries of all calls through the function together:

```python
import openai
from openai import OpenAI
from pyresilience import RetryBudgetConfig, RetryConfig, TimeoutConfig, resilient

client = OpenAI(max_retries=0)


@resilient(
    retry=RetryConfig(
        max_attempts=4,
        retry_on=(openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError),
    ),
    retry_budget=RetryBudgetConfig(max_retries=20, refill_rate=0.5),  # 20 at most, then 1 per 2 s
    timeout=TimeoutConfig(seconds=60.0, total_seconds=180.0),  # 180 s per step, waits included
)
def agent_step(messages: list):
    return client.chat.completions.create(model="gpt-5.4-mini", messages=messages)


messages = [{"role": "user", "content": "Plan a three-step research task."}]
for _ in range(3):
    reply = agent_step(messages).choices[0].message
    messages.append({"role": "assistant", "content": reply.content})
    messages.append({"role": "user", "content": "Continue."})
```

- Every retry takes one token from the budget. When the budget is empty, a failing call raises its error at once, or uses its fallback, and a `RETRY_EXHAUSTED` event reports `retry budget exhausted`. The first attempt of a call never needs a token.
- The budget belongs to the decorated function. To share one budget between several functions, register them under one [registry](../advanced/registry.md) name; to share it between processes, add `shared_state=`. Shared budgets are synchronized every `sync_interval` seconds, so a burst shorter than that is limited by each process's own budget.
- With a token limit, `charge_retries=True` on the `RateLimiterConfig` also debits each retry against the limits (`llm_policy()` turns it on with `tokens_per_minute`). OpenAI's rate-limit guide notes that unsuccessful requests can count toward the per-minute limit.

See [Retry](../core/retry.md#retry-budget) for the budget parameters.

## When are the SDK's built-in retries or LiteLLM a better fit?

- **The SDKs' built-in retries.** Both SDKs retry 408, 409, 429 and 5xx responses twice by default, with exponential backoff that honors `retry-after`. A script or a single process that only has to survive occasional 429s needs nothing more. Add a client-side limiter when you have to stay under a token budget, pace many concurrent callers by the server's headers, share limits between processes, or switch providers.
- **LiteLLM.** LiteLLM's Router puts many providers behind one OpenAI-style interface and handles retries, fallbacks, cooldowns (`allowed_fails`, `cooldown_time`) and RPM/TPM-aware routing between deployments, and can track usage and cooldowns in Redis. If you want a model gateway with routing configured in one place, it is the better fit. pyresilience fits when you call the providers' own SDKs and want the same retry, timeout, circuit breaker and rate-limit policy that you use for databases and other HTTP APIs.

## What client-side rate limiting cannot do

- The provider's count decides. The buckets are your estimate of it: feedback can lower them, never raise them, and it cannot add capacity that you did not configure.
- pyresilience does not discover your limits. They depend on the provider, tier, model and project, so read them from the provider's console or its response headers (`x-ratelimit-limit-*`, `anthropic-ratelimit-*-limit`) and configure them.
- Not every 429 can be prevented, for example Anthropic's ramp limits. Keep a retry that honors `Retry-After` next to the limiter.
- In a sync function, waiting for capacity (`max_wait`) and retry sleeps block the calling thread. Use `async def` functions for many concurrent calls.
- State lives in the process unless you configure `shared_state`.

## Related pages

- [RateLimiter](../core/ratelimiter.md#token-limits-for-llm-apis): every `RateLimiterConfig` and `RateLimit` option
- [HTTP & LLM Helpers](../advanced/http.md): `retry_after_delay()`, `retry_on_status()` and `rate_limit_feedback()`
- [Presets](../advanced/presets.md#llm_policy): `llm_policy()` and its defaults
- [Fallback](../core/fallback.md): alternatives, handler and cooldown
- [Shared State](../advanced/shared-state.md): Redis backend, fixed windows and backend outages
- [API Reference](../api.md#ratelimiterconfig): `RateLimiterConfig`, `RateLimit` and `RateLimitFeedback`
- [Retry HTTP 429 with Retry-After](retry-http-429.md#who-should-retry-429-pyresilience-or-the-openai-and-anthropic-sdks): disable SDK retries or keep them
