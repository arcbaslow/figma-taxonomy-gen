"""MCP server exposing figma-taxonomy-gen tools to Claude Desktop / claude.ai.

Run with: python -m figma_taxonomy.mcp_server
(or via the console script: figma-taxonomy-mcp)

Tools exposed:
  - extract_taxonomy(figma_url_or_path, config_path?, page?)
  - validate_taxonomy(taxonomy_json, figma_url_or_path, config_path?)
  - export_taxonomy(taxonomy_json, format, output_path)
"""

from __future__ import annotations

from typing import Any

from figma_taxonomy import __version__
from figma_taxonomy.mcp_tools import (
    export_taxonomy_tool,
    extract_taxonomy_tool,
    validate_taxonomy_tool,
)
from figma_taxonomy.page_scope import PageScopeError


def build_server():
    """Construct and configure the MCP server. Kept as a function for testability."""
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError
    except ImportError as e:
        raise ImportError(
            "MCP server requires the 'mcp' package version 2.2 or newer (below 3). "
            "Install with: uv pip install 'figma-taxonomy-gen[mcp]'"
        ) from e

    mcp = MCPServer("figma-taxonomy-gen", version=__version__)

    @mcp.tool()
    def extract_taxonomy(
        figma_url_or_path: str,
        config_path: str | None = None,
        page: str | None = None,
        explain: bool = False,
        cache_ttl: float = 300,
        offline: bool = False,
        no_cache: bool = False,
        version: str | None = None,
    ) -> dict[str, Any]:
        """Extract an Amplitude taxonomy from a Figma file.

        Args:
            version: Optional exact saved Figma version ID for remote sources.
            figma_url_or_path: Figma file URL, file key, or path to a local JSON fixture.
            config_path: Optional path to a taxonomy.config.yaml.
            page: Optional page name to restrict extraction to.

        Returns:
            {"count": int, "events": [ {event_name, category, description, ...} ]}
        """
        try:
            return extract_taxonomy_tool(figma_url_or_path, config_path, page, explain=explain, cache_ttl=cache_ttl, offline=offline, no_cache=no_cache, version=version)
        except PageScopeError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool()
    def validate_taxonomy(
        taxonomy_json: dict,
        figma_url_or_path: str,
        config_path: str | None = None,
        cache_ttl: float = 0,
        offline: bool = False,
        no_cache: bool = False,
        version: str | None = None,
        page: str | None = None,
    ) -> dict[str, Any]:
        """Diff a stored taxonomy JSON against the current Figma file.

        Args:
            taxonomy_json: Parsed taxonomy JSON (must contain an "events" key).
            version: Optional exact saved Figma version ID for remote sources.
            figma_url_or_path: Figma URL or path to local fixture.
            config_path: Optional path to a taxonomy.config.yaml.

        Returns:
            {"is_clean": bool, "added": [...], "removed": [...], "renamed": [...],
             "property_changes": [...]}
        """
        try:
            return validate_taxonomy_tool(taxonomy_json, figma_url_or_path, config_path, cache_ttl=cache_ttl, offline=offline, no_cache=no_cache, version=version, page=page)
        except PageScopeError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool()
    def export_taxonomy(
        taxonomy_json: dict,
        format: str,
        output_path: str,
    ) -> dict[str, str]:
        """Write a taxonomy as json, csv, markdown, excel, or amplitude-csv.

        Args:
            taxonomy_json: Parsed taxonomy JSON.
            format: Output format - json | csv | markdown | excel | amplitude-csv.
            output_path: Destination file path.

        Returns:
            {"output_path": str, "format": str}. amplitude-csv also returns
            companion_path (JSON with provenance) and import notes. It requires a .csv path.
        """
        return export_taxonomy_tool(taxonomy_json, format, output_path)

    return mcp


def main():
    server = build_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
