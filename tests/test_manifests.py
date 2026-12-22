"""The plugin manifests stay in step with the Python package.

One version for the whole repository: the PyPI package, the Claude Code
plugin and the Gemini CLI extension. Bump them together; the publish
workflow runs this test before it uploads anything.
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MCP_URL = "https://api.pdata.world/mcp"


def _load(relative: str):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


@unittest.skipUnless(
    (ROOT / ".claude-plugin" / "plugin.json").exists(), "plugin files are not in this copy"
)
class ManifestTests(unittest.TestCase):
    def setUp(self):
        text = (ROOT / "src" / "pdata" / "_version.py").read_text(encoding="utf-8")
        self.version = re.search(r'__version__ = "([^"]+)"', text).group(1)

    def test_versions_match_the_package(self):
        self.assertEqual(_load(".claude-plugin/plugin.json")["version"], self.version)
        marketplace = _load(".claude-plugin/marketplace.json")
        self.assertEqual(marketplace["version"], self.version)
        self.assertEqual(marketplace["plugins"][0]["version"], self.version)
        self.assertEqual(_load("gemini-extension.json")["version"], self.version)
        self.assertEqual(_load("plugin.json")["version"], self.version)

    def test_every_manifest_points_at_the_hosted_server(self):
        claude = _load(".mcp.json")["mcpServers"]["pdata"]
        gemini = _load("gemini-extension.json")["mcpServers"]["pdata"]
        copilot = _load("mcp.json")["mcpServers"]["pdata"]
        self.assertEqual((claude["type"], claude["url"]), ("http", MCP_URL))
        self.assertEqual(gemini.get("httpUrl"), MCP_URL)
        self.assertNotIn("url", gemini)
        self.assertEqual((copilot["type"], copilot["url"]), ("streamable-http", MCP_URL))

    def test_claude_directory_metadata(self):
        plugin = _load(".claude-plugin/plugin.json")
        self.assertEqual(plugin["privacyPolicyUrl"], "https://pdata.world/privacy")
        icon = (ROOT / plugin["icon"]).read_bytes()
        self.assertEqual(icon[:8], b"\x89PNG\r\n\x1a\n")
        width = int.from_bytes(icon[16:20], "big")
        height = int.from_bytes(icon[20:24], "big")
        self.assertEqual(width, height)
        self.assertTrue(512 <= width <= 2048)
        self.assertLess(len(icon), 2_000_000)

    def test_names_line_up(self):
        plugin = _load(".claude-plugin/plugin.json")["name"]
        entry = _load(".claude-plugin/marketplace.json")["plugins"][0]
        self.assertEqual(entry["name"], plugin)
        self.assertEqual(entry["source"], "./")
        self.assertEqual(_load("gemini-extension.json")["name"], plugin)
        self.assertEqual(_load("plugin.json")["name"], plugin)
        skill_path = ROOT / "skills" / "prediction-market-odds" / "SKILL.md"
        skill = skill_path.read_text(encoding="utf-8")
        self.assertTrue(skill.startswith("---\nname: prediction-market-odds\n"))
        self.assertNotIn("top_movers", skill)
        self.assertLess(len(skill_path.read_bytes()), 5000)


if __name__ == "__main__":
    unittest.main()
