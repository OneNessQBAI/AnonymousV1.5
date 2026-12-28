#!/usr/bin/env python3
"""Build ``app/tools/manifest.json`` from the curated tool corpus.

The corpus lives in ``app/tools/corpus.txt``; one tool per line::

    category|name|binary|package|description|example

``package`` is an apt package name or ``pip:<distribution>`` for PyPI
installs.  ``binary`` is the executable the platform invokes, and it is
what ``docker/install-tools.sh --verify`` counts against the minimum.

Run::

    python scripts/build_manifest.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CORPUS = REPO_ROOT / "app" / "tools" / "corpus.txt"
OUTPUT = REPO_ROOT / "app" / "tools" / "manifest.json"

MINIMUM_TOOLS = 160


def parse_corpus(text: str) -> list[dict[str, str]]:
    """Parse the corpus file into tool records."""

    tools: list[dict[str, str]] = []
    seen: set[str] = set()

    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|")
        if len(parts) != 6:
            raise ValueError(f"corpus.txt line {number}: expected 6 fields, got {len(parts)}")
        category, name, binary, package, description, example = (p.strip() for p in parts)
        if binary in seen:
            raise ValueError(f"corpus.txt line {number}: duplicate binary {binary!r}")
        seen.add(binary)
        tools.append(
            {
                "category": category,
                "name": name,
                "binary": binary,
                "package": package,
                "description": description,
                "example": example,
            }
        )
    return tools


def main() -> int:
    if not CORPUS.exists():
        print(f"corpus not found: {CORPUS}", file=sys.stderr)
        return 1

    tools = parse_corpus(CORPUS.read_text(encoding="utf-8"))

    if len(tools) < MINIMUM_TOOLS:
        print(
            f"corpus holds {len(tools)} tools, the platform requires at least {MINIMUM_TOOLS}",
            file=sys.stderr,
        )
        return 1

    categories: dict[str, int] = {}
    for tool in tools:
        categories[tool["category"]] = categories.get(tool["category"], 0) + 1

    manifest = {
        "version": "1.5.0",
        "count": len(tools),
        "categories": dict(sorted(categories.items())),
        "tools": tools,
    }

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    # ``newline="\n"`` keeps the checked-in file LF-only: without it the text
    # layer rewrites every newline to ``\r\n`` on Windows and the whole
    # manifest shows up as modified.
    OUTPUT.write_text(
        json.dumps(manifest, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    print(f"wrote {OUTPUT.relative_to(REPO_ROOT)} with {len(tools)} tools")
    for category, count in sorted(categories.items()):
        print(f"  {category:<14} {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
