"""MkDocs hook: write llms-full.txt, every docs page in nav order, for AI agents and LLM tools.

Read the Docs serves llms.txt and llms-full.txt from the default version at the domain root.
docs/llms.txt is a hand-written index; this file holds the full text and is rebuilt on every build.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_FRONT_MATTER = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n", re.S)
_sources: list[str] = []


def on_nav(nav: Any, config: Any, files: Any) -> Any:
    _sources[:] = [page.file.abs_src_path for page in nav.pages]
    return nav


def on_post_build(config: Any) -> None:
    parts = [f"# {config['site_name']}\n\n> {config['site_description']}\n"]
    for src in _sources:
        text = Path(src).read_text(encoding="utf-8")
        parts.append(_FRONT_MATTER.sub("", text, count=1).strip() + "\n")
    out = Path(config["site_dir"], "llms-full.txt")
    out.write_text("\n\n---\n\n".join(parts), encoding="utf-8")
