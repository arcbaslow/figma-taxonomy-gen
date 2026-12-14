"""Exercise real stdio JSON-RPC against fixture-only tools in an isolated process."""

import json
import sys
from pathlib import Path

import anyio
import pytest

pytest.importorskip("mcp")

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def _data(result) -> dict:
    assert not result.is_error, result
    return result.structured_content or json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_stdio_extract_export_validate_and_errors(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    fixture = str(root / "tests" / "fixtures" / "banking_app.json")
    parameters = StdioServerParameters(
        command=sys.executable, args=["-m", "figma_taxonomy.mcp_server"], cwd=tmp_path,
        env={"PYTHONPATH": str(root / "src"), "PYTHONUTF8": "1"},
    )
    with anyio.fail_after(45):
        async with stdio_client(parameters) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                initialized = await client.initialize()
                assert initialized.server_info.name == "figma-taxonomy-gen"
                listing = await client.list_tools()
                assert {tool.name for tool in listing.tools} == {"extract_taxonomy", "export_taxonomy", "validate_taxonomy"}
                extracted = _data(await client.call_tool("extract_taxonomy", {"figma_url_or_path": fixture, "explain": True}))
                assert extracted["count"] == 21
                assert extracted["explanation"]["schema_version"] == 1
                assert all(event["source_node_ids"] for event in extracted["events"])
                path = tmp_path / "taxonomy.json"
                _data(await client.call_tool("export_taxonomy", {"taxonomy_json": extracted, "format": "json", "output_path": str(path)}))
                stored = json.loads(path.read_text(encoding="utf-8"))
                validated = _data(await client.call_tool("validate_taxonomy", {"taxonomy_json": stored, "figma_url_or_path": fixture}))
                assert validated["is_clean"]
                name, body = next(iter(stored["events"].items()))
                description = body["description"]
                body["description"] = "Previous copy"
                changed = _data(await client.call_tool("validate_taxonomy", {
                    "taxonomy_json": stored, "figma_url_or_path": fixture,
                }))
                assert not changed["is_clean"]
                assert changed["description_changes"] == [
                    {"event_name": name, "from": "Previous copy", "to": description}
                ]
                assert all(not changed[key] for key in (
                    "added", "removed", "renamed", "property_changes", "property_schema_changes",
                    "category_changes", "source_changes",
                ))
                extracted["events"][0]["properties"][0]["type"] = "boolean"
                changed = _data(await client.call_tool("validate_taxonomy", {"taxonomy_json": extracted, "figma_url_or_path": fixture}))
                assert changed["property_schema_changes"] and not changed["is_clean"]
                invalid = await client.call_tool("export_taxonomy", {"taxonomy_json": stored, "format": "invalid", "output_path": str(tmp_path / "bad")})
                assert invalid.is_error
                assert not (tmp_path / "bad").exists()
                unnamed_fixture = tmp_path / "emoji.json"
                design = json.loads(Path(fixture).read_text(encoding="utf-8"))
                frame = design["document"]["children"][0]["children"][0]
                frame["name"] = "🔥"
                unnamed_fixture.write_text(json.dumps(design), encoding="utf-8")
                unnamed = _data(await client.call_tool("extract_taxonomy", {
                    "figma_url_or_path": str(unnamed_fixture), "explain": True,
                }))
                assert unnamed["count"] == 23
                assert unnamed["explanation"]["decisions"] == [{
                    "reason": "unnamed_screen", "node_id": "1:1", "raw_frame_name": "🔥",
                    "screen_name": "frame_1_1",
                }]
                pageview = next(event for event in unnamed["events"] if event["event_name"] == "frame_1_1_pageview")
                assert pageview["source_node_ids"] == ["1:1"]
                validated = _data(await client.call_tool("validate_taxonomy", {
                    "taxonomy_json": unnamed, "figma_url_or_path": str(unnamed_fixture),
                }))
                assert validated["is_clean"]


@pytest.mark.asyncio
async def test_scoped_exports_over_stdio(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    source = tmp_path / "file.json"
    design = json.loads((root / "tests/fixtures/page_scope.json").read_text())
    source.write_text(json.dumps(design))
    params = StdioServerParameters(command=sys.executable, args=["-m", "figma_taxonomy.mcp_server"],
                                   cwd=tmp_path, env={"PYTHONPATH": str(root / "src")})
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()
        args = {"figma_url_or_path": str(source)}
        plan = _data(await client.call_tool("extract_taxonomy", {**args, "page": "Checkout"}))
        for fmt, name in [("json", "plan.json"), ("amplitude-csv", "import.csv")]:
            path = tmp_path / name
            _data(await client.call_tool("export_taxonomy", {
                "taxonomy_json": plan, "format": fmt, "output_path": str(path),
            }))
            stored = json.loads(path.with_suffix(".json").read_text())
            assert stored["figma_version"] == "old"
            assert stored["figma_page"] == {"name": "Checkout", "id": "1:0"}
            validation = {**args, "taxonomy_json": stored}
            assert _data(await client.call_tool("validate_taxonomy", validation))["is_clean"]
        design["document"]["children"][1]["children"][0]["name"] = "Account"
        source.write_text(json.dumps(design))
        assert _data(await client.call_tool("validate_taxonomy", validation))["is_clean"]
        conflict = await client.call_tool("validate_taxonomy", {**validation, "page": "Profile"})
        assert conflict.is_error and "conflicts" in conflict.content[0].text
        del stored["figma_page"]
        assert _data(await client.call_tool("validate_taxonomy", {**validation, "page": "Checkout"}))["is_clean"]
        assert not _data(await client.call_tool("validate_taxonomy", validation))["is_clean"]
        design["document"]["children"][0]["children"][0]["name"] = "Changed"
        source.write_text(json.dumps(design))
        validation["taxonomy_json"] = plan
        assert not _data(await client.call_tool("validate_taxonomy", validation))["is_clean"]
        design["document"]["children"][0]["id"] = "replacement"
        source.write_text(json.dumps(design))
        missing = await client.call_tool("validate_taxonomy", validation)
        assert missing.is_error and "not found by id" in missing.content[0].text
