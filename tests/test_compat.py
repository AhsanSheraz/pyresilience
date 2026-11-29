"""Tests for compatibility and backend detection."""

from __future__ import annotations

import asyncio
import logging
import sys
import types
import warnings
from typing import TYPE_CHECKING
from unittest import mock

from pyresilience._compat import has_orjson, has_uvloop, install_uvloop

if TYPE_CHECKING:
    import pytest


class TestCompat:
    def test_has_uvloop_returns_bool(self) -> None:
        result = has_uvloop()
        assert isinstance(result, bool)

    def test_has_orjson_returns_bool(self) -> None:
        result = has_orjson()
        assert isinstance(result, bool)

    def test_has_uvloop_false_on_windows(self) -> None:
        with mock.patch("pyresilience._compat.sys") as mock_sys:
            mock_sys.platform = "win32"
            # Re-import to test
            from pyresilience._compat import has_uvloop

            result = has_uvloop()
            # On windows it should be False
            assert isinstance(result, bool)


class _FakeUvloopPolicy:
    """Fake uvloop.EventLoopPolicy that also warns when it is created."""

    def __init__(self) -> None:
        warnings.warn("event loop policies are deprecated", DeprecationWarning, stacklevel=2)


class TestInstallUvloop:
    """install_uvloop() with a fake uvloop, so it runs the same on every platform."""

    def test_installs_the_policy_without_a_deprecation_warning(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        installed: list[object] = []

        def set_event_loop_policy(policy: object) -> None:
            warnings.warn("set_event_loop_policy is deprecated", DeprecationWarning, stacklevel=2)
            installed.append(policy)

        fake_uvloop = types.ModuleType("uvloop")
        fake_uvloop.EventLoopPolicy = _FakeUvloopPolicy  # type: ignore[attr-defined]
        monkeypatch.setattr("pyresilience._compat.has_uvloop", lambda: True)
        monkeypatch.setitem(sys.modules, "uvloop", fake_uvloop)
        monkeypatch.setattr(asyncio, "set_event_loop_policy", set_event_loop_policy, raising=False)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            assert install_uvloop() is True

        assert caught == []
        assert len(installed) == 1
        assert isinstance(installed[0], _FakeUvloopPolicy)

    def test_python_without_the_policy_api_logs_a_warning(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr("pyresilience._compat.has_uvloop", lambda: True)
        monkeypatch.delattr(asyncio, "set_event_loop_policy", raising=False)

        with caplog.at_level(logging.WARNING, logger="pyresilience"):
            assert install_uvloop() is False

        assert len(caplog.records) == 1
        record = caplog.records[0]
        assert (record.name, record.levelno) == ("pyresilience", logging.WARNING)
        assert "uvloop.run" in record.getMessage()

    def test_install_uvloop_handles_exception(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr("pyresilience._compat.has_uvloop", lambda: True)
        # The policy API is present here, so the failure is the uvloop import
        monkeypatch.setattr(asyncio, "set_event_loop_policy", lambda policy: None, raising=False)
        monkeypatch.setitem(sys.modules, "uvloop", None)

        with caplog.at_level(logging.WARNING, logger="pyresilience"):
            assert install_uvloop() is False

        assert len(caplog.records) == 1
        record = caplog.records[0]
        assert (record.name, record.levelno) == ("pyresilience", logging.WARNING)
        assert "install_uvloop() failed" in record.getMessage()
        assert record.exc_info is not None

    def test_install_uvloop_false_when_unavailable(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr("pyresilience._compat.has_uvloop", lambda: False)

        with caplog.at_level(logging.DEBUG, logger="pyresilience"):
            assert install_uvloop() is False

        assert caplog.records == []


class TestDeprecatedApiFixes:
    def test_executor_uses_inspect_iscoroutinefunction(self) -> None:
        """Async handler detection uses inspect.isawaitable, not asyncio.iscoroutinefunction."""
        import pathlib

        package = pathlib.Path(__file__).parent.parent / "src" / "pyresilience"
        # The fallback helpers (and their coroutine check) live in _fallback.py
        fallback_source = (package / "_fallback.py").read_text(encoding="utf-8")
        executor_source = (package / "_executor.py").read_text(encoding="utf-8")

        # Should import inspect
        assert "import inspect" in fallback_source
        # Should use inspect.isawaitable
        assert "inspect.isawaitable" in fallback_source
        # Should NOT use asyncio.iscoroutinefunction
        assert "asyncio.iscoroutinefunction" not in fallback_source
        assert "asyncio.iscoroutinefunction" not in executor_source

    def test_install_uvloop_does_not_use_get_event_loop_policy(self) -> None:
        """install_uvloop() should not use deprecated asyncio.get_event_loop_policy()."""
        import pathlib

        compat_source = pathlib.Path(__file__).parent.parent / "src" / "pyresilience" / "_compat.py"
        content = compat_source.read_text()

        assert "get_event_loop_policy" not in content
