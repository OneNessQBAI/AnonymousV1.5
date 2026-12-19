"""The tool corpus.

``manifest.json`` is generated from ``corpus.txt`` by
``scripts/build_manifest.py`` and is the file the platform reads at runtime.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

MANIFEST_PATH = Path(__file__).with_name("manifest.json")


@lru_cache(maxsize=1)
def load_manifest() -> dict[str, Any]:
    """Load the tool manifest."""

    with MANIFEST_PATH.open("r", encoding="utf-8") as handle:
        return json.load(handle)


@lru_cache(maxsize=1)
def all_tools() -> list[dict[str, Any]]:
    """Return every tool record."""

    return list(load_manifest().get("tools", []))


@lru_cache(maxsize=1)
def tools_by_category() -> dict[str, list[dict[str, Any]]]:
    """Return the tools grouped by category."""

    grouped: dict[str, list[dict[str, Any]]] = {}
    for tool in all_tools():
        grouped.setdefault(str(tool.get("category", "Other")), []).append(tool)
    return grouped


@lru_cache(maxsize=1)
def tool_count() -> int:
    """Return the number of tools in the manifest."""

    return len(all_tools())


def find_tool(binary: str) -> dict[str, Any] | None:
    """Return the record for a binary, if the corpus knows it."""

    for tool in all_tools():
        if tool.get("binary") == binary:
            return tool
    return None


def tool_prompt_lines(limit_per_category: int = 40) -> list[str]:
    """Return a compact catalogue for injection into an agent prompt."""

    lines: list[str] = []
    for category, tools in tools_by_category().items():
        lines.append(f"{category}:")
        for tool in tools[:limit_per_category]:
            lines.append(f"  - {tool['binary']} :: {tool['description']}")
    return lines


__all__ = [
    "MANIFEST_PATH",
    "all_tools",
    "find_tool",
    "load_manifest",
    "tool_count",
    "tool_prompt_lines",
    "tools_by_category",
]
