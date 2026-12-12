---
title: "FastAPI, Django and Flask Circuit Breaker and Retry"
description: "Add retry, circuit breaker and timeout to FastAPI, Django and Flask with pyresilience: a FastAPI dependency, ASGI and Django middleware, and route decorators."
---

# FastAPI, Django and Flask Circuit Breaker and Retry { #fastapi-django-and-flask-integrations }

pyresilience adds retry, circuit breaker and timeout to FastAPI, Django and Flask apps through built-in integrations: a FastAPI dependency and ASGI middleware, Django middleware and a view decorator, and a Flask extension and route decorator.

## FastAPI

### Dependency Injection (Recommended)

Use `ResilientDependency` with FastAPI's `Depends()` for per-route resilience:

```python
from fastapi import Depends, FastAPI
from pyresilience import ResilienceConfig, RetryConfig, CircuitBreakerConfig
from pyresilience.contrib.fastapi import ResilientDependency

app = FastAPI()

# Create a resilience dependency for the payment service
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

@app.post("/refund")
async def refund(
    amount: float,
    resilience: ResilientDependency = Depends(payment_resilience),
):
    return await resilience.call(payment_service.refund, amount)
```

`resilience.call()` awaits the function it runs, so pass an async function. A sync function raises `TypeError` when its result is awaited.

### ASGI Middleware

Apply resilience to the entire request pipeline:

```python
from fastapi import FastAPI
from pyresilience import ResilienceConfig, TimeoutConfig, CircuitBreakerConfig
from pyresilience.contrib.fastapi import ResilientMiddleware

app = FastAPI()
app.add_middleware(
    ResilientMiddleware,
    config=ResilienceConfig(
        timeout=TimeoutConfig(seconds=30),
        circuit_breaker=CircuitBreakerConfig(failure_threshold=10),
    ),
)
```

!!! note
    The middleware does not support `cache=` or `fallback=`. It wraps the whole ASGI call, so a stored or fallback value cannot be sent as a response. A config that sets either one raises `ValueError` when the middleware is created. With `app.add_middleware(...)` that is when the application starts or handles its first request. Use `ResilientDependency` to cache a call or to give it a fallback. Its cache key is the function plus the arguments, so pass them separately, as in `resilience.call(fetch_user, user_id)`. A `lambda`, a `functools.partial` or a method of an object that is built for each request is a new function every time and is never served from the cache.

### Factory Function

For convenience:

```python
from fastapi import Depends, FastAPI
from pyresilience import ResilienceConfig, RetryConfig
from pyresilience.contrib.fastapi import resilient_dependency

app = FastAPI()

payment_dep = resilient_dependency(ResilienceConfig(
    retry=RetryConfig(max_attempts=3),
))

@app.post("/charge")
async def charge(resilience=Depends(payment_dep)):
    return await resilience.call(charge_service, amount=100)
```

## Django

### Middleware

Apply resilience to all Django views:

```python
# settings.py
MIDDLEWARE = [
    # ... other middleware
    'pyresilience.contrib.django.ResilientMiddleware',
]

PYRESILIENCE_CONFIG = {
    'timeout_seconds': 30,
    'circuit_failure_threshold': 10,
    'circuit_recovery_seconds': 60,
    'max_attempts': 3,
    'retry_delay': 1.0,
}
```

How the middleware treats a response:

- A response with status 500 or above counts as a failure. Django turns an exception raised by a view into such a response before the middleware sees it. The circuit breaker records the failure, and a GET, HEAD or OPTIONS request is retried when `max_attempts` is set.
- When the retries run out, the last 5xx response is returned. A request that is not retried gets its 5xx response as it is.
- While the circuit is open, the middleware does not call the view. It answers `503` with the JSON body `{"detail":"Service temporarily unavailable"}`.
- A response below 500 is returned as it is. It is not retried and counts as a success.
- Any other error, for example a timeout on the last attempt, propagates and Django answers 500.

Every failed attempt counts toward `circuit_failure_threshold`. The circuit can therefore open between the attempts of one request. That request is then answered with 503, not with its last 5xx response.

Which requests are retried:

- Only GET, HEAD and OPTIONS requests are retried.
- A request with any other method (POST, PUT, PATCH, DELETE and the rest) runs the view once. It is not retried after a 5xx response, a timeout or any other error. A retry would repeat the side effects of the view. The request body is also a stream that the first run has already consumed, so a second run would read an empty body or upload.
- Everything else applies to every method: `timeout_seconds`, the circuit breaker and the 5xx rule. One circuit breaker serves all methods, so failed POST requests can open the circuit for GET requests, and the reverse.

!!! warning "Retries run the whole view again"
    Each retry of a GET, HEAD or OPTIONS request calls the view again with the same request object. Set `max_attempts` only when these views are safe to run more than once. Django's error logging and error-reporting hooks, such as the `got_request_exception` signal, fire once per failed attempt.

The middleware works under WSGI and under ASGI. Under ASGI it runs in sync mode: Django calls it in a thread.

!!! warning "ASGI: `timeout_seconds` and async views"
    With `timeout_seconds` set, the view runs on a thread of the timeout pool, and under ASGI an async view then gets an event loop of its own for that request. An object that belongs to the server's event loop and is shared between requests (a module-level `httpx.AsyncClient`, an `asyncio.Lock`, an async connection pool) fails there, for example with `RuntimeError: ... is bound to a different event loop`, or waits until the timeout. `timeout_seconds` is one setting for all views. To use such objects, remove it from `PYRESILIENCE_CONFIG` and put the timeout on the views themselves:

    ```python
    from pyresilience import TimeoutConfig, resilient

    @resilient(timeout=TimeoutConfig(seconds=10))
    async def report_view(request):
        ...
    ```

    Retries and the circuit breaker of the middleware are not affected. Sync views are not affected either.

### Per-View Decorator

Apply resilience to specific views:

```python
from django.http import JsonResponse
from pyresilience.contrib.django import resilient_view
from pyresilience import RetryConfig, TimeoutConfig, CircuitBreakerConfig

@resilient_view(
    retry=RetryConfig(max_attempts=3),
    timeout=TimeoutConfig(seconds=10),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
)
def payment_view(request):
    result = payment_service.charge(request.POST['amount'])
    return JsonResponse(result)
```

`resilient_view` has no method rule. It retries every request that reaches the view, whatever its method, so use `retry=` only on views that are safe to run more than once.

### Retry External API Calls

Put `@resilient` on the function that calls the external API, not on the Django view. A retry then repeats only the API request, not the whole view. Retry only requests that are safe to repeat, such as the GET below.

```python
import requests
from django.http import JsonResponse
from pyresilience import (
    CircuitBreakerConfig,
    CircuitOpenError,
    RetryConfig,
    TimeoutConfig,
    resilient,
)


@resilient(
    retry=RetryConfig(
        max_attempts=3,
        retry_on=(requests.ConnectionError, requests.Timeout, TimeoutError),
    ),
    timeout=TimeoutConfig(seconds=5),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
)
def fetch_rates() -> dict:
    response = requests.get("https://rates.example.com/latest", timeout=3)
    response.raise_for_status()
    return response.json()


def rates_view(request):
    try:
        rates = fetch_rates()
    except CircuitOpenError:
        return JsonResponse({"detail": "Rates service unavailable"}, status=503)
    except (requests.RequestException, TimeoutError):
        return JsonResponse({"detail": "Rates service failed"}, status=502)
    return JsonResponse(rates)
```

- `retry_on` limits retries to connection errors and timeouts. `TimeoutError` covers `ResilienceTimeoutError`, which pyresilience raises when an attempt takes longer than 5 seconds.
- A 4xx or 5xx response makes `raise_for_status()` raise `requests.HTTPError`. That error is not retried, and the view answers 502. It still counts toward `failure_threshold`. To retry 429 and 503 responses, see [Retry HTTP 429](../guides/retry-http-429.md).
- Each attempt runs on a thread of the function's own timeout pool. pyresilience cannot interrupt that thread while it waits in a socket read, so give `requests.get()` its own `timeout=` too. The worst case for one call is about 18 seconds: three attempts of 5 seconds and two retry waits of at most 1 and 2 seconds.
- When the retries run out, `fetch_rates()` raises the last error as it is: a `requests` exception or `ResilienceTimeoutError`. The view answers 502.
- While the circuit is open, `fetch_rates()` raises `CircuitOpenError` and sends no request. The view answers 503. Every failed attempt counts toward `failure_threshold`, so the circuit can open between the attempts of one call. The view then answers 503, not 502.

For an async view, decorate an async function that uses an async client, such as `httpx.AsyncClient`. Its timeout then uses `asyncio.wait_for`, not a thread.

## Flask

### Extension

Run calls through the extension:

```python
from flask import Flask
from pyresilience import ResilienceConfig, TimeoutConfig, CircuitBreakerConfig
from pyresilience.contrib.flask import Resilience

app = Flask(__name__)
resilience = Resilience(app, config=ResilienceConfig(
    timeout=TimeoutConfig(seconds=30),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=10),
))

# Use directly in views:
@app.route("/data")
def get_data():
    return resilience.call(external_api.get_data)
```

The extension holds one executor and applies it only to calls made through `resilience.call(...)`. It does not wrap routes by itself: a route that does not use `resilience.call(...)` runs without resilience. To protect a whole route, use `resilient_route` (see below).

### Factory Pattern

```python
from flask import Flask
from pyresilience import ResilienceConfig, TimeoutConfig
from pyresilience.contrib.flask import Resilience

resilience = Resilience()

def create_app():
    app = Flask(__name__)
    resilience.init_app(app, config=ResilienceConfig(timeout=TimeoutConfig(seconds=30)))
    return app
```

### Per-Route Decorator

```python
from flask import Flask
from pyresilience.contrib.flask import resilient_route
from pyresilience import RetryConfig, TimeoutConfig

app = Flask(__name__)

@app.route("/data")
@resilient_route(
    retry=RetryConfig(max_attempts=3),
    timeout=TimeoutConfig(seconds=10),
)
def get_data():
    return external_api.get_data()
```

## Using Without Integrations

You can always use pyresilience directly with any framework:

```python
from pyresilience import resilient, RetryConfig

@resilient(retry=RetryConfig(max_attempts=3))
async def my_service_call():
    return await http_client.get("/api/data")
```

The framework integrations are convenience wrappers — the core `@resilient()` decorator works everywhere.

!!! tip "Async Fallback Handlers"
    When using async frameworks (FastAPI, async Django), your `FallbackConfig.handler` can be an async function. pyresilience detects this automatically and awaits the handler:

    ```python
    from pyresilience import resilient, FallbackConfig

    async def async_fallback(exc: Exception) -> dict:
        return {"status": "degraded", "error": str(exc)}

    @resilient(
        fallback=FallbackConfig(handler=async_fallback, fallback_on=(Exception,)),
    )
    async def my_endpoint():
        return await external_service.call()
    ```
