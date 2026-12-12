---
title: "Contributing to pyresilience"
description: "Set up a pyresilience development environment, run the tests with coverage, lint with ruff, type-check with mypy and follow the project's guidelines."
---

# Contributing to pyresilience

Contributions to pyresilience are welcome. Here's how to set up a development environment, run the tests and check your change.

## Development Setup

```bash
git clone https://github.com/AhsanSheraz/pyresilience.git
cd pyresilience
pip install -e ".[dev]"
```

## Running Tests

```bash
pytest -v
```

With coverage:

```bash
pytest --cov=pyresilience --cov-branch --cov-report=term-missing --cov-fail-under=95
```

## Linting

```bash
ruff check src/ tests/
ruff format src/ tests/
```

## Type Checking

```bash
mypy src/pyresilience
```

## Project Structure

```
src/pyresilience/
    __init__.py            # Public API exports
    _types.py              # Config dataclasses, event types
    _exceptions.py         # ResilienceError and its subclasses
    _decorator.py          # The @resilient() decorator
    _executor.py           # Core execution pipeline (sync + async)
    _events.py             # Event emission to listeners
    _circuit_breaker.py    # Circuit breaker state machine
    _shared_breaker.py     # Circuit breaker shared through a backend
    _bulkhead.py           # Concurrency limiter
    _rate_limiter.py       # Token bucket rate limiter
    _weighted_limiter.py   # Several limits, weighted costs, server feedback
    _limiter_core.py       # Token-bucket state of the weighted limiter
    _retry_budget.py       # Retry budget (token bucket)
    _fallback.py           # Fallback handler, alternatives and cooldown
    _cache.py              # LRU result cache with TTL
    _stream.py             # Idle timeout for streamed results
    _registry.py           # Named configs and their shared state
    _parts.py              # Stateful parts shared between executors
    _shared.py             # Sharing rate limits and retry budgets across processes
    _backend.py            # StateBackend protocol, InMemoryBackend
    _health.py             # health_check()
    _presets.py            # Preset policies
    _logging.py            # JsonEventLogger, MetricsCollector, resilience_context
    _compat.py             # Runtime backend detection (uvloop, orjson)
    contrib/               # http, fastapi, django, flask, otel, prometheus, redis

tests/
    test_<feature>.py      # one or more test modules per feature
```

## Guidelines

- Keep zero runtime dependencies
- Support Python 3.9+
- Keep test coverage at 95% or more (CI runs with `--cov-fail-under=95`)
- All code must pass `ruff check`, `ruff format --check`, and `mypy --strict`
- Follow existing patterns for new resilience modules
- Add tests for every new feature
