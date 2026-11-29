"""Result cache — avoids redundant calls to slow backends."""

from __future__ import annotations

import asyncio
import contextvars
import threading
import time
import weakref
from collections import OrderedDict
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from pyresilience._types import CacheConfig

_SENTINEL = object()
_monotonic = time.monotonic

# The (cache, key) pairs the current call chain is computing. A call that finds its
# own pair here runs without the key lock: an outer call of the same chain holds it.
_computing: contextvars.ContextVar[frozenset[Any]] = contextvars.ContextVar(
    "pyresilience_cache_computing", default=frozenset()
)


def _make_cache_key(*args: Any, **kwargs: Any) -> Any:
    """Create a cache key from function arguments.

    Fast path: when all args are hashable and no kwargs, use the args tuple
    directly (tuple hashing is much faster than string building + repr).
    Falls back to type-qualified string key for unhashable args or kwargs.
    """
    if not kwargs:
        try:
            hash(args)
            return args
        except TypeError:
            pass
    parts = [f"{type(a).__qualname__}:{a!r}" for a in args]
    parts.extend(f"{k}={type(v).__qualname__}:{v!r}" for k, v in sorted(kwargs.items()))
    return "|".join(parts)


class _IdentityKey:
    """Stands in a cache key for a callable that cannot be hashed.

    Equal only to a key of the same object, and it keeps that object alive, so a
    later object at the same address can never be mistaken for it.
    """

    __slots__ = ("_func",)

    def __init__(self, func: Any) -> None:
        self._func = func

    def __hash__(self) -> int:
        return id(self._func)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _IdentityKey) and other._func is self._func


def _make_call_key(func: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    """Create the cache key of a call for a cache that serves several functions.

    The function is part of the key, so functions that share a cache (one registry
    name, one ``ResilientDependency``, one Flask ``Resilience`` extension) never
    read each other's results.
    """
    try:
        hash(func)
    except TypeError:
        # A callable object with __eq__ and no __hash__
        func = _IdentityKey(func)
    return (func, _make_cache_key(*args, **kwargs))


class ResultCache:
    """Thread-safe LRU result cache with TTL support.

    Uses OrderedDict for O(1) LRU eviction and monotonic clock for TTL.
    """

    __slots__ = (
        "_hits",
        "_key_locks",
        "_key_locks_lock",
        "_lock",
        "_max_size",
        "_misses",
        "_store",
        "_ttl",
    )

    def __init__(self, config: CacheConfig) -> None:
        self._max_size = config.max_size
        self._ttl = config.ttl
        self._lock = threading.Lock()
        self._store: OrderedDict[Any, tuple[Any, float]] = OrderedDict()
        self._hits = 0
        self._misses = 0
        # Per-key locks for cache stampede prevention (single-flight).
        # Each entry is [lock, users]: users counts the callers that hold or wait for it.
        # The lock is an RLock because it knows its owner: see release_key_lock().
        self._key_locks: dict[Any, list[Any]] = {}
        self._key_locks_lock = threading.Lock()

    @staticmethod
    def make_key(*args: Any, **kwargs: Any) -> Any:
        """Create a cache key from function arguments."""
        return _make_cache_key(*args, **kwargs)

    def get(self, key: Any) -> Any:
        """Get a cached value. Returns _SENTINEL if not found or expired."""
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self._misses += 1
                return _SENTINEL

            value, timestamp = entry
            if self._ttl > 0 and (_monotonic() - timestamp) > self._ttl:
                del self._store[key]
                self._misses += 1
                return _SENTINEL

            self._store.move_to_end(key)
            self._hits += 1
            return value

    def put(self, key: Any, value: Any) -> list[Any]:
        """Store a value in the cache. Returns list of evicted keys (if any)."""
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = (value, _monotonic())

            # Evict oldest entries if over capacity
            evicted_keys: list[Any] = []
            while len(self._store) > self._max_size:
                evicted_key, _ = self._store.popitem(last=False)
                evicted_keys.append(evicted_key)

            return evicted_keys

    def invalidate(self, key: Any) -> bool:
        """Remove a specific key. Returns True if it existed."""
        with self._lock:
            if key in self._store:
                del self._store[key]
                return True
            return False

    def get_key_lock(self, key: Any) -> threading.RLock:
        """Get a per-key lock for cache stampede prevention.

        Counts the caller as a user of the lock. Every call must be paired with
        one release_key_lock() call.
        """
        with self._key_locks_lock:
            entry = self._key_locks.get(key)
            if entry is None:
                entry = [threading.RLock(), 0]
                self._key_locks[key] = entry
            entry[1] += 1
            lock: threading.RLock = entry[0]
            return lock

    def release_key_lock(self, key: Any, lock: threading.RLock) -> None:
        """Give back one use of a key lock; the entry goes when the last user leaves.

        The lock is released only when the calling thread owns it, so the same call
        serves a caller that got the lock and one that did not. The caller cannot
        tell the two apart itself: a thread interrupt that arrives while it waits
        surfaces after acquire() returned, with the lock already taken. An entry
        that is missing or was replaced (after clear()) is ignored.
        """
        with self._key_locks_lock:
            entry = self._key_locks.get(key)
            if entry is not None and entry[0] is lock:
                entry[1] -= 1
                if entry[1] == 0:
                    del self._key_locks[key]
        try:  # noqa: SIM105 (no context manager on the call path)
            lock.release()
        except RuntimeError:
            # Not the owner: this caller never got the lock
            pass

    def clear(self) -> None:
        """Clear all cached entries and reset stats."""
        with self._lock:
            self._store.clear()
            self._hits = 0
            self._misses = 0
        with self._key_locks_lock:
            self._key_locks.clear()

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._store)

    @property
    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self._hits + self._misses
            return {
                "hits": self._hits,
                "misses": self._misses,
                "hit_rate": self._hits / total if total > 0 else 0.0,
                "size": len(self._store),
                "max_size": self._max_size,
            }


class AsyncResultCache:
    """Async-compatible result cache (delegates to thread-safe ResultCache)."""

    def __init__(self, config: CacheConfig) -> None:
        self._cache = ResultCache(config)
        # Per-key async locks for cache stampede prevention:
        # key -> {loop id: [weak ref to the lock, users, weak ref to the loop]}.
        # An asyncio lock belongs to one event loop, so each loop gets its own (None: a
        # call that is not driven by asyncio). The lock and the loop are held weakly:
        # the calls that use a lock keep it alive, and the table never keeps an
        # abandoned call, its lock or its loop from being collected.
        self._async_key_locks: dict[Any, dict[Optional[int], list[Any]]] = {}
        # Re-entrant: the garbage collector can finalize an abandoned call at any point,
        # and with it run release_async_key_lock() on a thread that is inside this lock
        self._async_key_locks_lock = threading.RLock()

    @staticmethod
    def make_key(*args: Any, **kwargs: Any) -> Any:
        return ResultCache.make_key(*args, **kwargs)

    def get(self, key: Any) -> Any:
        return self._cache.get(key)

    def put(self, key: Any, value: Any) -> None:
        self._cache.put(key, value)

    def invalidate(self, key: Any) -> bool:
        return self._cache.invalidate(key)

    def get_async_key_lock(self, key: Any) -> asyncio.Lock:
        """Get a per-key async lock for cache stampede prevention.

        The lock belongs to the running event loop: callers on other loops do
        not share it. Counts the caller as a user of the lock. Every call must
        be paired with one release_async_key_lock() call, and the caller keeps
        the lock until then: the cache holds it weakly.
        """
        try:
            loop: Optional[asyncio.AbstractEventLoop] = asyncio.get_running_loop()
        except RuntimeError:
            # Not driven by asyncio: one entry for every such caller
            loop = None
        loop_id = None if loop is None else id(loop)
        with self._async_key_locks_lock:
            by_loop = self._async_key_locks.get(key)
            entry = by_loop.get(loop_id) if by_loop is not None else None
            lock: Optional[asyncio.Lock] = None
            # An entry under this id can be left from a loop that is gone, when the
            # program still holds a call of it: then it is not this loop's entry
            if entry is not None and (entry[2] is None or entry[2]() is loop):
                lock = entry[0]()
            if lock is None or entry is None:
                # Built before anything is stored: on Python 3.9 it raises without a loop
                lock = asyncio.Lock()
                try:
                    loop_ref = None if loop is None else weakref.ref(loop)
                except TypeError:
                    # A loop type without weak references is told apart by its id only
                    loop_ref = None
                entry = [weakref.ref(lock), 0, loop_ref]
            entry[1] += 1
            # Stored only now that the caller is counted, and checked: a release run by
            # the garbage collector in between can drop an entry or a table of a key
            # that nobody uses, never one that is in use
            while True:
                by_loop = self._async_key_locks.setdefault(key, {})
                by_loop[loop_id] = entry
                if self._async_key_locks.get(key) is by_loop:
                    break
            return lock

    def release_async_key_lock(self, key: Any, lock: asyncio.Lock, held: bool = True) -> None:
        """Give back one use of a key lock; the entry goes when the last user leaves.

        Pass held=False when the caller never got the lock. An entry that is
        missing or was replaced (after clear()) is ignored.
        """
        with self._async_key_locks_lock:
            by_loop = self._async_key_locks.get(key)
            if by_loop is not None:
                # Over a copy of the table: a release run by the garbage collector in here
                # can remove entries. dict.copy() and not tuple(): before Python 3.12 the
                # collector can run inside tuple(), after it made its iterator, and the
                # iteration then fails because the table changed size.
                for loop_id in by_loop.copy():
                    entry = by_loop.get(loop_id)
                    if entry is None:
                        continue
                    # Found by the lock, not by the running loop: an abandoned call can
                    # be closed outside its loop
                    current = entry[0]()
                    if current is lock:
                        entry[1] -= 1
                    # An entry goes with its last user, or when its lock is gone: the
                    # calls that used it were collected and nobody can use it again
                    if entry[1] <= 0 or current is None:
                        by_loop.pop(loop_id, None)
                if not by_loop and self._async_key_locks.get(key) is by_loop:
                    self._async_key_locks.pop(key, None)
        if held:
            try:  # noqa: SIM105 (no context manager on the call path)
                lock.release()
            except RuntimeError:
                # The loop of the lock is closed: there is nobody left to wake up
                pass

    def clear(self) -> None:
        self._cache.clear()
        with self._async_key_locks_lock:
            self._async_key_locks.clear()

    @property
    def size(self) -> int:
        return self._cache.size

    @property
    def stats(self) -> dict[str, Any]:
        return self._cache.stats
