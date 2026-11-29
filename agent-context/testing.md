# Testing

<!-- human-owned -->

## Test Types

- **Unit tests per feature**: one `tests/test_<feature>.py` per module or pattern (`test_retry.py`, `test_circuit_breaker.py`, `test_bulkhead.py`, `test_rate_limiter.py`, `test_cache.py`, `test_timeout.py`, `test_fallback.py`, `test_retry_budget.py`, `test_sliding_window.py`, `test_registry.py`, `test_shutdown.py`, ...). Framework: pytest.
- **Cross-pattern tests**: `test_combined.py`, `test_events.py`, `test_context.py` for user-visible interactions only.
- **Contrib tests**: `test_contrib.py`, `test_contrib_http.py`, `test_otel.py`, `test_prometheus.py`.
- **Public surface tests**: `test_public_modules.py`, `test_main.py` (checks that `python -m pyresilience` prints `__version__`; no test compares it with `pyproject.toml`, so keep both in sync by hand).
- Async tests are plain `async def test_...` functions: `asyncio_mode = "auto"` in `pyproject.toml`.

## Test Profile Guards

Not applicable (no profiles, no external services). Tests must not need network, credentials or optional frameworks.

## Mocking Rules

No mocking framework is used. Use plain functions, closures and `nonlocal` counters, and a `listener` that appends to a list to assert on `EventType`. There is no `conftest.py`; define helpers locally in each test file.

## Naming and Layout

- Files start with a docstring, then `from __future__ import annotations`.
- Group in `class Test<Concept><Mode>` (for example `TestRetryBudget`, `TestRetryBudgetAsync`); methods are `test_<behavior_in_snake_case>`.
- Cover both sync and async variants for every pattern that has an `Async*` sibling.
- Add one test per `__post_init__` `raise`, using `pytest.raises(ValueError, match="...")`.
- Keep delays tiny (`delay=0.01`) and use `jitter=False` for deterministic timing; leave headroom for Windows timer resolution and avoid tight upper bounds on elapsed time.
- Example to copy: `tests/test_retry_budget.py` (parametrised sync/async, listener on/off).

## Running Tests

```bash
make test        # pytest -v
make test-cov    # pytest -v --cov=pyresilience --cov-branch --cov-report=term-missing --cov-fail-under=95
pytest -v tests/test_retry_budget.py
pytest -v tests/test_retry_budget.py::TestRetryBudget::test_acquire_until_depleted
```

## What NOT to Do

- Do NOT weaken or bypass the `--cov-fail-under=95` branch coverage gate.
- Do NOT introduce `unittest.mock`/fixture frameworks or a `conftest.py` without approval.
- Do NOT write tests that depend on wall-clock precision, network access or installed optional frameworks without a guard.
- Do NOT leave `pdb` or `breakpoint()` in tests (pre-commit `debug-statements`).

<!-- /human-owned -->

<!-- agent-updatable -->

## Test Inventory (0.5.1)

- 863 tests collected for 0.5.0 (862 pass, 1 skipped on Windows: the real `os.fork` test); the suite ran on Python 3.9, 3.10, 3.14 and 3.15.
- 0.5.1: 1039 tests collected (1038 pass, 1 skipped on Windows, Python 3.14). On Python 3.9 one more test is skipped: the key lock of a call driven without asyncio (`TestAsyncKeyLocksPerEventLoop` in `test_cache.py`). No new test files; the tests went into `test_cache.py`, `test_timeout.py`, `test_logging.py`, `test_events.py`, `test_prometheus.py`, `test_retry.py`, `test_sliding_window.py`, `test_fallback.py`, `test_compat.py`, `test_contrib.py`, `test_fallback_cooldown_cache.py` and `test_shutdown.py`.
- Files added in 0.5.0: `test_timeout_deadline.py`, `test_stream_timeout.py`, `test_rate_limiter_weighted.py`, `test_rate_limiter_feedback.py`, `test_rate_limiter_weighted_decorator.py`, `test_contrib_http_feedback.py`, `test_fallback_cooldown.py`, `test_fallback_cooldown_async.py`, `test_backend.py`, `test_registry_shared.py`, `test_shared_breaker.py`, `test_shared_limits.py`, `test_shared_sync.py`, `test_shared_outage.py`, `test_shared_fork.py`, `test_timeout_deadline_fallback.py`, `test_fallback_cooldown_cache.py`.
- Shared-state tests use `InMemoryBackend`; none needs a running Redis.
- `test_compat.py` never installs the real uvloop policy: every `install_uvloop()` test (`TestInstallUvloop`) patches `has_uvloop`, and the ones that reach the policy call patch `asyncio.set_event_loop_policy` too. A real call would change the event loop policy of the process for every later async test.
- The interrupt guard of the sync timeout is tested without timing in `TestTimeoutInterruptGuardSync` (`test_timeout.py`), with a stand-in pool (`_TimeoutOnCue`) that reports the timeout at a chosen moment; `TestInterruptThread` covers `_interrupt_thread` itself.
- Tests that reach into the cache of a decorated function build its key with `_key_of(decorated, *args)` (`test_cache.py`), which is `ResultCache.make_key(*args)`: a decorated function has its cache to itself. Executors that serve several functions (registry, adapters, a bare `_SyncExecutor(config)`) key by function and arguments (`_make_call_key`).
- `_HookedTable` (`test_cache.py`) stands in for the async key-lock table and runs a hook right after its next `get()`, `setdefault()` or item assignment, that is inside the table lock. `TestAsyncKeyLockTableReentry` uses it to finalize an abandoned call at that point, which is what the garbage collector can do; `_HookedLock` in `test_shutdown.py` does the same for the tracking lock. A hook cannot place a collection inside C code. For that, `test_collection_inside_the_copy_of_the_table_does_not_break_a_release` sweeps `gc.set_threshold` so that one collection lands on every allocation of a release in turn. Its table has 25 entries on purpose: a tuple of fewer than 20 items comes from a free list, allocates nothing, and so cannot start a collection. Do not rely on `__hash__` of an argument for this: Python 3.14 caches the hash of a tuple.
- A test whose regression would leave pool threads blocked must free them itself, or the pytest process never exits and CI runs into its job timeout. `test_timed_out_callers_of_a_slow_cached_call_do_not_wedge_the_key` does this in its `finally`: only the owning thread can release an `RLock`, and a pool does not hand work to its idle threads in turn, so each round submits one job per pool thread that tries to release every leftover key lock and then sleeps briefly. Threads that may stay blocked after a regression are daemon threads.

<!-- /agent-updatable -->
