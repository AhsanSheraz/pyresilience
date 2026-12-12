---
title: "Install pyresilience with pip, uv or Poetry"
description: "Install pyresilience with pip, uv or Poetry. It runs on Python 3.9+ with no runtime dependencies; the optional fast extra adds uvloop and orjson backends."
---

# Install pyresilience

Install pyresilience from PyPI with pip, uv or Poetry. It needs Python 3.9 or later and has no runtime dependencies.

## Basic Install

=== "pip"

    ```bash
    pip install pyresilience
    ```

=== "uv"

    ```bash
    uv pip install pyresilience
    ```

=== "poetry"

    ```bash
    poetry add pyresilience
    ```

## With Performance Backends

To use the optional performance backends, install the `fast` extra:

```bash
pip install "pyresilience[fast]"
```

This adds:

| Backend | Language | Benefit |
|---------|----------|---------|
| [uvloop](https://github.com/MagicStack/uvloop) | Cython (libuv) | 2-4x faster async event loop (Linux/macOS) |
| [orjson](https://github.com/ijl/orjson) | Rust | ~10x faster JSON for structured logging |

The speed figures are the ones each project publishes; uvloop speeds up asyncio code only, and orjson only `JsonEventLogger`. These backends are **optional** — pyresilience works with the standard library alone. The library auto-detects available backends at runtime.

```python
from pyresilience import has_uvloop, has_orjson, install_uvloop

print(has_uvloop())   # True if uvloop is available
print(has_orjson())   # True if orjson is available

install_uvloop()      # Installs uvloop as the default event loop policy
```

`install_uvloop()` returns `True` when uvloop was installed. It returns `False` on Windows and without uvloop. On a Python without the asyncio event loop policy API it also returns `False` and logs a warning: run the program with `uvloop.run(main())` there. See [Performance](../advanced/performance.md#uvloop).

## From Source

```bash
git clone https://github.com/AhsanSheraz/pyresilience.git
cd pyresilience
pip install -e ".[dev]"
```

## Requirements

- **Python 3.9+** (CI tests 3.10, 3.11, 3.12, 3.13, 3.14 and 3.15 on Linux, macOS and Windows)
- **No runtime dependencies** — pure Python stdlib
- Runs on **Linux, macOS, and Windows**

## Verify Installation

```python
import pyresilience
print(pyresilience.__version__)  # 0.5.1
```

## AI coding agents

The repository ships an [Agent Skill](https://github.com/AhsanSheraz/pyresilience/blob/main/skills/pyresilience/SKILL.md) that describes the pyresilience API for coding agents. For Claude Code, copy the `skills/pyresilience` folder into `.claude/skills/` in your project or into `~/.claude/skills/`. Other LLM tools can read [llms.txt](https://pyresilience.readthedocs.io/llms.txt), an index of these docs.
