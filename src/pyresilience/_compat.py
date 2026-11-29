"""Runtime compatibility and performance backend detection.

Auto-detects and configures high-performance backends:
- uvloop (C-based event loop) on Linux/macOS
- orjson (Rust-based JSON) for fast serialization
"""

from __future__ import annotations

import importlib.util
import logging
import sys
import warnings

_logger = logging.getLogger("pyresilience")


def has_uvloop() -> bool:
    """Check if uvloop is available."""
    if sys.platform == "win32":
        return False
    return importlib.util.find_spec("uvloop") is not None


def has_orjson() -> bool:
    """Check if orjson is available."""
    return importlib.util.find_spec("orjson") is not None


def install_uvloop() -> bool:
    """Install uvloop as the default event loop policy if available.

    Returns True if uvloop was installed, False otherwise:

    - uvloop is not installed, or the platform is Windows: returns False and
      logs nothing.
    - This Python has no ``asyncio.set_event_loop_policy``: returns False and
      logs a warning on the ``pyresilience`` logger. Run the program on a uvloop
      loop directly instead, for example ``uvloop.run(main())``.
    - Installing fails for any other reason: returns False and logs a warning
      with the error.

    The deprecation warning that newer Python versions emit for the event loop
    policy API does not reach the caller.
    """
    if not has_uvloop():
        return False

    import asyncio

    set_policy = getattr(asyncio, "set_event_loop_policy", None)
    if set_policy is None:
        _logger.warning(
            "install_uvloop(): this Python has no asyncio.set_event_loop_policy, so uvloop "
            "was not installed. Run the program on a uvloop loop directly, for example "
            "uvloop.run(main())."
        )
        return False
    try:
        import uvloop

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            set_policy(uvloop.EventLoopPolicy())
        return True
    except Exception:
        _logger.warning(
            "install_uvloop() failed; the default event loop stays in use", exc_info=True
        )
        return False
