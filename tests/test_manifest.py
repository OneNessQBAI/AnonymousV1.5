"""Tests for the tool manifest."""

from __future__ import annotations

import json
from pathlib import Path

from app.tools import all_tools, tool_count, tools_by_category

MANIFEST = Path(__file__).resolve().parent.parent / "app" / "tools" / "manifest.json"
CORPUS = Path(__file__).resolve().parent.parent / "app" / "tools" / "corpus.txt"


class TestManifest:
    def test_manifest_exists(self):
        assert MANIFEST.exists()

    def test_manifest_has_at_least_160_tools(self):
        assert tool_count() >= 160

    def test_every_tool_has_the_required_fields(self):
        for tool in all_tools():
            for field in ("category", "name", "binary", "description", "example"):
                assert tool.get(field), f"{tool.get('name')} is missing {field}"

    def test_binaries_are_unique(self):
        binaries = [tool["binary"] for tool in all_tools()]
        assert len(binaries) == len(set(binaries))

    def test_every_tool_declares_a_package(self):
        for tool in all_tools():
            package = tool["package"]
            assert package, f"{tool['name']} has no package"
            if package.startswith("pip:"):
                assert package.startswith("pip:")
            else:
                assert "/" not in package

    def test_categories_cover_the_corpus(self):
        grouped = tools_by_category()
        assert len(grouped) >= 10
        assert "Recon" in grouped
        assert "Web" in grouped
        assert "Exploitation" in grouped

    def test_manifest_is_valid_json(self):
        payload = json.loads(MANIFEST.read_text(encoding="utf-8"))
        assert payload["count"] == len(payload["tools"])
        assert payload["count"] >= 160

    def test_corpus_and_manifest_agree(self):
        corpus_lines = [
            line
            for line in CORPUS.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ]
        assert len(corpus_lines) == tool_count()
