---
title: "Retry 429 with Retry-After in Python: requests, httpx"
description: "Handle 429 Too Many Requests in Python: honor the Retry-After header with a capped wait for requests, httpx, aiohttp and the OpenAI and Anthropic SDKs."
---

# Retry HTTP 429 with Retry-After in Python

To handle 429 Too Many Requests in Python, wait as long as the server's `Retry-After` header says,
cap that wait, retry only requests that are safe to repeat, and stop after a few attempts.
pyresilience adds this to a requests, httpx or aiohttp call with one decorator and two helpers
from `pyresilience.contrib.http`: `retry_on_status(429, 503)` and `retry_after_delay()`. The
OpenAI and Anthropic SDKs already retry 429 on their own, so with them you choose which layer
owns the retries.

!!! note "Versions"
    The helpers on this page need pyresilience 0.4.0 or later (`pip install "pyresilience>=0.4"`).
    `TimeoutConfig.total_seconds` and `rate_limit_feedback()` need 0.5.0 or later.

## What does correct 429 handling look like?

A 429 ([RFC 6585](https://www.rfc-editor.org/rfc/rfc6585#section-4)) or a 503 response means
"not now", and it often says how long to wait. Correct handling follows five rules:

1. **Honor `Retry-After`.** The value is either seconds (`Retry-After: 30`) or an HTTP-date
   (`Retry-After: Wed, 21 Oct 2026 07:28:00 GMT`), as defined in
   [RFC 9110](https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3). A retry that comes sooner
   usually gets another 429.
2. **Cap the wait.** A misconfigured server or a daily quota can ask for hours. Decide how long a
   caller may wait.
3. **Back off with jitter when there is no header.** Exponential backoff with random jitter keeps
   many clients from retrying at the same moment.
4. **Retry only requests that are safe to repeat.** GET, HEAD, OPTIONS, PUT and DELETE are
   idempotent ([RFC 9110](https://www.rfc-editor.org/rfc/rfc9110#section-9.2.2)). A POST may not
   be: see [Should I retry a POST after a 429?](#should-i-retry-a-post-after-a-429)
5. **Give up eventually.** After a few attempts, hand the error to the caller. Some APIs also send
   429 when a monthly quota or spend limit is used up, and that does not clear in seconds.

Do not retry client errors such as 400, 401, 403 or 404. They fail the same way every time.

## How does pyresilience retry a 429?

`pyresilience.contrib.http` has two helpers for [`RetryConfig`](../core/retry.md). They read
response attributes by name, so they work with requests, httpx and aiohttp without importing them.

| Helper | Plugs into | What it does |
|---|---|---|
| `retry_on_status(429, 503)` | `retry_on_result` | Returns `True` when `response.status_code` (requests, httpx) or `response.status` (aiohttp) is one of the codes |
| `retry_after_delay(max_wait=60.0)` | `delay_func` | Reads `Retry-After` from the response, or from `exc.response` when an exception triggered the retry. Parses seconds or an HTTP-date and clamps the wait to `[0, max_wait]` |

When the header is missing or cannot be parsed, `retry_after_delay` returns `None` and
pyresilience uses its own exponential backoff with jitter (`delay`, `backoff_factor`,
`max_delay`, `jitter`).

Details to know before production:

- **`max_delay` caps the wait too.** `RetryConfig.max_delay` defaults to 60 seconds and applies on
  top of `max_wait`. To allow longer waits, raise both.
- **`max_wait` shortens the wait. It does not cancel the retry.** If the server asks for ten
  minutes and `max_wait=30.0`, the retry goes out after 30 seconds, and the server will likely
  answer with another 429. To stop instead, see
  [What if the server asks me to wait too long?](#what-if-the-server-asks-me-to-wait-too-long)
- **A `Retry-After` value is used as is, without jitter.** See
  [How do I add jitter to Retry-After?](#how-do-i-add-jitter-to-retry-after)
- **An HTTP-date is compared with your local clock**, so clock skew changes the wait. A date in the
  past means "retry now".
- **`max_attempts` counts the first call.** `max_attempts=4` is one call plus up to three retries.
- **After the last attempt you get the last response, even if it is a 429.** Call
  `raise_for_status()` on it. Do not call it inside the decorated function: `retry_on` matches
  exception types, not status codes, so retrying on `HTTPError` would retry a 404 as well.

## How do I retry 429 with Python requests?

```python
import requests
from pyresilience import RetryConfig, resilient
from pyresilience.contrib.http import retry_after_delay, retry_on_status


@resilient(
    retry=RetryConfig(
        max_attempts=4,  # the first call + up to 3 retries
        retry_on=(requests.ConnectionError, requests.Timeout),
        retry_on_result=retry_on_status(429, 503),
        delay_func=retry_after_delay(max_wait=30.0),  # Retry-After, at most 30 s
    )
)
def get_items() -> requests.Response:
    return requests.get("https://api.example.com/items", timeout=10)


response = get_items()
response.raise_for_status()  # still 429 or 503 after the last attempt: HTTPError
print(response.json())
```

`retry_on` limits exception retries to network failures. The default, `(Exception,)`, would also
retry bugs in your own code. With these settings one call sleeps at most 90 seconds in total:
three waits of up to 30 seconds.

### Is urllib3's Retry enough for requests?

For a script that only sends GET requests with requests, often yes. urllib3, the library under
requests, can retry status codes and honors `Retry-After`:

```python
import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

retry = Retry(
    total=3,  # retries, not attempts: 4 requests at most
    status_forcelist=(429, 503),
    backoff_factor=0.5,  # used when there is no Retry-After header
)
adapter = HTTPAdapter(max_retries=retry)
session = requests.Session()
session.mount("https://", adapter)
session.mount("http://", adapter)

response = session.get("https://api.example.com/items", timeout=10)
print(response.status_code)
```

What urllib3 2.x does with this configuration:

- Before each retry it waits as long as `Retry-After` says, in seconds or as an HTTP-date. A 413,
  429 or 503 response that carries `Retry-After` is retried even when it is not in
  `status_forcelist`.
- urllib3 2.6.3 and later cap that wait with `retry_after_max`, 21600 seconds (six hours) by
  default. Earlier versions do not cap it.
- Status codes and read errors are retried only for idempotent methods by default (`HEAD`, `GET`,
  `PUT`, `DELETE`, `OPTIONS`, `TRACE`), so a POST that gets a 429 is not retried. Connection
  errors, where the request never reached the server, are retried for every method.
- When the retries run out it raises `requests.exceptions.RetryError` instead of returning the
  last response (`raise_on_status=True`).

Keep urllib3's `Retry` if that covers your case. pyresilience fits better with async clients
(httpx, aiohttp), with SDKs that raise exceptions instead of returning responses, and when the same
call also needs a circuit breaker, a rate limiter, a fallback or retry events.

## How do I retry 429 with httpx?

=== "Sync"

    ```python
    import httpx
    from pyresilience import RetryConfig, resilient
    from pyresilience.contrib.http import retry_after_delay, retry_on_status

    client = httpx.Client(timeout=10.0)


    @resilient(
        retry=RetryConfig(
            max_attempts=4,
            retry_on=(httpx.TimeoutException, httpx.NetworkError),
            retry_on_result=retry_on_status(429, 503),
            delay_func=retry_after_delay(max_wait=30.0),
        )
    )
    def get_items() -> httpx.Response:
        return client.get("https://api.example.com/items")


    response = get_items()
    response.raise_for_status()
    print(response.json())
    ```

=== "Async"

    ```python
    import asyncio

    import httpx
    from pyresilience import RetryConfig, resilient
    from pyresilience.contrib.http import retry_after_delay, retry_on_status


    @resilient(
        retry=RetryConfig(
            max_attempts=4,
            retry_on=(httpx.TimeoutException, httpx.NetworkError),
            retry_on_result=retry_on_status(429, 503),
            delay_func=retry_after_delay(max_wait=30.0),
        )
    )
    async def get_items(client: httpx.AsyncClient) -> httpx.Response:
        return await client.get("https://api.example.com/items")


    async def main() -> None:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await get_items(client)
            response.raise_for_status()
            print(response.json())


    asyncio.run(main())
    ```

The async version waits with `asyncio.sleep`, so the event loop keeps running other tasks. httpx's
own `HTTPTransport(retries=...)` retries only failed connection attempts (connect errors and connect
timeouts). It does not look at status codes or `Retry-After`.

## How do I retry 429 with aiohttp?

```python
import asyncio

import aiohttp
from pyresilience import RetryConfig, resilient
from pyresilience.contrib.http import retry_after_delay, retry_on_status


@resilient(
    retry=RetryConfig(
        max_attempts=4,
        retry_on=(aiohttp.ClientConnectionError, asyncio.TimeoutError),
        retry_on_result=retry_on_status(429, 503),
        delay_func=retry_after_delay(max_wait=30.0),
    )
)
async def get_items(session: aiohttp.ClientSession) -> aiohttp.ClientResponse:
    async with session.get("https://api.example.com/items") as response:
        await response.read()  # load the body before the connection is released
        return response


async def main() -> None:
    timeout = aiohttp.ClientTimeout(total=10)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        response = await get_items(session)
        response.raise_for_status()
        print(await response.json())


asyncio.run(main())
```

`retry_on_status` reads aiohttp's `response.status` and `retry_after_delay` reads
`response.headers`. Reading the body inside the `async with` block keeps `response.json()` usable
after the connection has gone back to the pool.

## How do I add jitter to Retry-After?

When many clients receive the same `Retry-After` (an HTTP-date, or a shared quota that resets for
everyone at once), they all retry at the same moment. A small random extra wait spreads them out:

```python
import random
from typing import Optional

from pyresilience.contrib.http import retry_after_delay

server_delay = retry_after_delay(max_wait=30.0)


def retry_after_with_jitter(attempt: int, trigger: object) -> Optional[float]:
    delay = server_delay(attempt, trigger)
    if delay is None:
        return None  # no Retry-After: pyresilience's own backoff, already jittered
    return delay + random.uniform(0.0, 1.0)
```

Pass it as `delay_func=retry_after_with_jitter`. The result is still capped by
`RetryConfig.max_delay`.

## What if the server asks me to wait too long?

`max_wait` caps each wait but still retries. To give up instead when the server's wait does not
fit your time budget, add an overall deadline with `TimeoutConfig(total_seconds=...)`
(pyresilience 0.5.0 or later):

```python
import requests
from pyresilience import RetryConfig, TimeoutConfig, resilient
from pyresilience.contrib.http import retry_after_delay, retry_on_status


@resilient(
    retry=RetryConfig(
        max_attempts=4,
        max_delay=300.0,
        retry_on=(requests.ConnectionError, requests.Timeout),
        retry_on_result=retry_on_status(429, 503),
        delay_func=retry_after_delay(max_wait=300.0),  # follow the server's wait...
    ),
    timeout=TimeoutConfig(seconds=10.0, total_seconds=45.0),  # ...if it fits in 45 s
)
def get_items() -> requests.Response:
    return requests.get("https://api.example.com/items", timeout=10)


response = get_items()
print(response.status_code)  # 429 at once when the server asks for more than the time left
```

When the next wait would end past the deadline, pyresilience stops retrying and returns the last
response at once instead of sleeping. With these numbers a first `Retry-After: 20` is honored and a
`Retry-After: 120` comes back as a 429 immediately. When exceptions drive the retries, as with the
SDKs below, the call raises `ResilienceTimeoutError` instead. `seconds=10.0` also limits each
attempt; for a sync function every attempt then runs in a worker thread, see
[TimeLimiter](../core/timelimiter.md#per-attempt-limit-and-overall-deadline-together).

## Should I retry a POST after a 429?

Usually yes: a 429 or a 503 normally means the server refused the request without acting on it. A
timeout or a dropped connection is different. The server may have created the order or charged the
card before the connection broke, and a retry does it a second time.

!!! warning "Do not retry non-idempotent requests on errors"
    For a POST or PATCH that must not run twice, retry on status codes only. `retry_on=()` makes
    sure no exception triggers a retry:

    ```python
    import requests
    from pyresilience import RetryConfig, resilient
    from pyresilience.contrib.http import retry_after_delay, retry_on_status


    @resilient(
        retry=RetryConfig(
            max_attempts=4,
            retry_on=(),  # never retry on errors: the order may already exist
            retry_on_result=retry_on_status(429, 503),
            delay_func=retry_after_delay(max_wait=30.0),
        )
    )
    def create_order(order: dict) -> requests.Response:
        return requests.post("https://api.example.com/orders", json=order, timeout=10)


    response = create_order({"sku": "A-1", "quantity": 2})
    response.raise_for_status()
    ```

If the API accepts an idempotency key (often an `Idempotency-Key` header), create the key once per
operation, outside the decorated function, and send it with every attempt. Then network errors are
safe to retry as well.

## Who should retry 429: pyresilience or the OpenAI and Anthropic SDKs?

The OpenAI and Anthropic Python SDKs retry by themselves. With the default `max_retries=2`, a call
makes up to three attempts on 408, 409, 429 and 5xx responses, on connection errors and on timeouts.
Between attempts they wait for `Retry-After` (or the non-standard `retry-after-ms`); without it they
back off from 0.5 up to 8 seconds with jitter. The longest `Retry-After` they follow depends on the
version: 60 seconds in openai 2.48 and anthropic 0.125 (longer values fall back to their backoff),
120 seconds in openai 3.68 (longer values are not retried), and no practical limit in
anthropic 2.20.

A pyresilience retry around a call that still retries on its own multiplies the attempts:
`max_attempts=4` around the default `max_retries=2` can send 12 requests for one call. Choose one of
two setups.

### Let pyresilience own the retries

Turn the SDK retries off with `max_retries=0` and retry the SDK's exceptions:

=== "OpenAI"

    ```python
    from openai import APIConnectionError, InternalServerError, OpenAI, RateLimitError
    from pyresilience import RetryConfig, resilient
    from pyresilience.contrib.http import retry_after_delay

    client = OpenAI(max_retries=0)  # pyresilience owns the retries


    @resilient(
        retry=RetryConfig(
            max_attempts=4,
            retry_on=(RateLimitError, InternalServerError, APIConnectionError),
            delay_func=retry_after_delay(max_wait=30.0),  # reads e.response.headers
        )
    )
    def ask(prompt: str) -> str:
        completion = client.chat.completions.create(
            model="gpt-5.4-mini",
            messages=[{"role": "user", "content": prompt}],
        )
        return completion.choices[0].message.content or ""


    print(ask("Name one HTTP status code."))
    ```

=== "Anthropic"

    ```python
    import anthropic
    from pyresilience import RetryConfig, resilient
    from pyresilience.contrib.http import retry_after_delay

    client = anthropic.Anthropic(max_retries=0)  # pyresilience owns the retries


    @resilient(
        retry=RetryConfig(
            max_attempts=4,
            retry_on=(
                anthropic.RateLimitError,
                anthropic.InternalServerError,
                anthropic.OverloadedError,  # 529; separate from InternalServerError in older SDKs
                anthropic.APIConnectionError,
            ),
            delay_func=retry_after_delay(max_wait=30.0),  # reads e.response.headers
        )
    )
    def ask(prompt: str) -> str:
        message = client.messages.create(
            model="claude-opus-5-5",
            max_tokens=1024,
            messages=[{"role": "user", "content": prompt}],
        )
        return "".join(block.text for block in message.content if block.type == "text")


    print(ask("Name one HTTP status code."))
    ```

The SDKs raise `RateLimitError` instead of returning the 429 response. The exception carries the
HTTP response in `e.response`, so `retry_after_delay` reads `e.response.headers["Retry-After"]`. It
reads only that standard header: when an API sends only `retry-after-ms` or `x-ratelimit-reset-*`,
pyresilience falls back to its own backoff. `APITimeoutError` is a subclass of
`APIConnectionError`, so timeouts are retried too. Exceptions that are not listed, such as
`AuthenticationError` or `BadRequestError`, are raised at once.

### Keep the SDK retries and add rate limiting

If you prefer the SDK's retries, do not add a pyresilience retry. Use pyresilience for what the SDK
does not do: a client-side rate limiter that keeps you under the provider's limit, and a circuit
breaker that stops calling during an outage.

```python
from openai import APIConnectionError, InternalServerError, OpenAI
from pyresilience import CircuitBreakerConfig, RateLimiterConfig, resilient

client = OpenAI()  # the SDK retries 429, 5xx and connection errors (max_retries=2)


@resilient(
    rate_limiter=RateLimiterConfig(max_calls=50, period=60.0, max_wait=30.0),
    circuit_breaker=CircuitBreakerConfig(
        failure_threshold=5,
        recovery_timeout=30.0,
        error_types=(APIConnectionError, InternalServerError),
    ),
)
def ask(prompt: str) -> str:
    completion = client.chat.completions.create(
        model="gpt-5.4-mini",
        messages=[{"role": "user", "content": prompt}],
    )
    return completion.choices[0].message.content or ""


print(ask("Name one HTTP status code."))
```

The limiter is a token bucket of 50 calls that refills over 60 seconds; a call waits up to 30
seconds for a token, then raises `RateLimitExceededError`. The breaker opens after five
consecutive connection or 5xx errors that outlasted the SDK's retries, then fails fast with
`CircuitOpenError` for 30 seconds. A `RateLimitError` that outlasts the SDK's retries reaches your
code and does not trip the breaker.
The same setup works with `anthropic.Anthropic()` and the Anthropic exception classes; list
`anthropic.OverloadedError` as well, as in the example above.

## How do I make other calls wait too?

A retry only delays the call that got the 429. Other threads or tasks in the same process keep
sending and collect their own 429s. A rate limiter with `feedback=rate_limit_feedback()`
(pyresilience 0.5.0 or later) holds back every call that goes through it for the `Retry-After`
period (at most `max_pause`, 60 seconds by default). A call made during the pause waits if the
limiter's `max_wait` covers the rest of the pause; otherwise it raises `RateLimitExceededError` at
once. The limiter also follows `x-ratelimit-*` and `anthropic-ratelimit-*` headers. The parsed
results of the OpenAI and Anthropic SDKs carry no headers, so with them it learns only from errors.
See [Following the Server](../core/ratelimiter.md#following-the-server).

The [`llm_policy()`](../advanced/presets.md#llm_policy) preset combines a status-code retry with
`retry_after_delay`, a rate limiter, a timeout and a circuit breaker. It includes a retry that
retries any exception by default, so create SDK clients with `max_retries=0` and pass terminal
errors such as `AuthenticationError` as `ignore_on`.

## Related pages

- [HTTP & LLM Helpers](../advanced/http.md): reference for `retry_on_status`, `retry_after_delay`
  and `rate_limit_feedback`
- [Retry](../core/retry.md): `retry_on_result`, `delay_func`, `ignore_on` and backoff settings
- [RateLimiter](../core/ratelimiter.md) and [CircuitBreaker](../core/circuitbreaker.md)
- [TimeLimiter](../core/timelimiter.md): per-attempt timeouts and overall deadlines
- [API reference: `RetryConfig`](../api.md#retryconfig)
- [OpenAI and Anthropic rate limits](llm-rate-limits.md): 429s, token limits and provider fallback
- [Coming from `backoff.runtime`](../migration/from-backoff.md#honor-retry-after-backoffruntime)
- [FAQ: OpenAI or Anthropic 429 rate limit errors](../faq.md#how-do-i-handle-openai-or-anthropic-429-rate-limit-errors-in-python)
