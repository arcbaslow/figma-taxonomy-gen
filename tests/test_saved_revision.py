"""Exercise revision selection through public commands using only synthetic files."""

import json
import os
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from click.testing import CliRunner

from figma_taxonomy import figma_client as fc
from figma_taxonomy.cli import main
from figma_taxonomy.mcp_tools import extract_taxonomy_tool, validate_taxonomy_tool


def design(version, screen):
    frame = {"type": "FRAME", "id": "2:1", "name": screen, "children": []}
    page = {"type": "CANVAS", "id": "1:1", "name": "Shop", "children": [frame]}
    return {"version": version, "document": {"type": "DOCUMENT", "children": [page]}}


class SavedRevisionTest(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(fc, "CACHE_DIR", self.root / "cache"))
        stack.enter_context(patch.dict(os.environ, {"FIGMA_TOKEN": "synthetic"}, clear=True))
        self.calls = []
        self.data = {"new": design("new", "Receipt"), "old": design("old", "Checkout")}

        def respond(request):
            self.assertEqual(request.url.path, "/v1/files/Branch")
            version = request.url.params.get("version")
            self.calls.append(version)
            return httpx.Response(200, json=self.data[version or "new"])

        client = httpx.Client
        stack.enter_context(patch.object(fc.httpx, "Client", lambda **kw: client(
            transport=httpx.MockTransport(respond)
        )))
        self.source = "https://www.figma.com/design/Parent/branch/Branch/Shop"

    def cli(self, *args):
        result = CliRunner().invoke(main, args)
        self.assertEqual(result.exit_code, 0, result.output)
        return result.output

    def test_extract_and_validate(self):
        latest = extract_taxonomy_tool(self.source)
        pinned = extract_taxonomy_tool(self.source, version="old", page="Shop")
        self.assertEqual(self.calls, [None, "old"])
        self.assertEqual(latest["figma_version"], "new")
        self.assertEqual(pinned["figma_version"], "old")
        self.assertTrue(latest["events"] and pinned["events"])
        def names(result):
            return [e["event_name"] for e in result["events"]]
        self.assertNotEqual(names(latest), names(pinned))

        for plan, args in [(latest, []), (pinned, ["--figma-version", "old"])]:
            self.cli("extract", self.source, "--offline", "--format", "json",
                     "--output", str(self.root), *args)
            path = self.root / "taxonomy.json"
            stored = json.loads(path.read_text())
            self.assertEqual(list(stored["events"]), names(plan))
            self.assertEqual(stored["figma_version"], plan["figma_version"])
            self.assertIn("No drift", self.cli("validate", str(path), "--figma",
                          self.source, "--offline", "--exit-code", *args))
        self.assertIn("Drift detected", self.cli("validate", str(path), "--figma",
                                                self.source, "--offline"))
        self.assertTrue(validate_taxonomy_tool(pinned, self.source, version="old",
                                               offline=True)["is_clean"])
        self.assertFalse(validate_taxonomy_tool(pinned, self.source, offline=True)["is_clean"])
        self.assertEqual(self.calls, [None, "old"])

    def test_pin_never_falls_back(self):
        fc.fetch_file(self.source)
        with self.assertRaisesRegex(RuntimeError, "offline"):
            fc.fetch_file(self.source, version="old", offline=True)
        self.data["old"] = self.data["new"]
        with self.assertRaisesRegex(RuntimeError, "requested version"):
            fc.fetch_file(self.source, version="old")
        self.assertEqual(self.calls, [None, "old"])
        with self.assertRaisesRegex(RuntimeError, "offline"):
            fc.fetch_file(self.source, version="old", offline=True)
