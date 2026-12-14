"""JSON Schema output formatter."""

from __future__ import annotations

import json
from pathlib import Path

from figma_taxonomy.config import TaxonomyConfig
from figma_taxonomy.models import TaxonomyEvent


def write_json(
    events: list[TaxonomyEvent],
    config: TaxonomyConfig,
    output_path: Path,
    *, figma_version: str | None = None, figma_page: dict | None = None,
) -> None:
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": f"{config.app.name} Event Taxonomy",
        "events": {},
    }

    if figma_page is not None:
        schema["figma_page"] = figma_page
    if figma_version is not None:
        schema["figma_version"] = figma_version

    for event in events:
        properties = {}
        for prop in event.properties:
            prop_schema: dict = {"type": prop.type, "description": prop.description}
            if prop.enum_values:
                prop_schema["enum"] = prop.enum_values
            properties[prop.name] = prop_schema

        schema["events"][event.event_name] = {
            "description": event.description,
            "category": event.flow,
            "source": f"figma:node_id:{event.source_node_id}" if event.source_node_id else "",
            "sources": [f"figma:node_id:{node}" for node in event.source_node_ids],
            "properties": properties,
        }

    output_path.write_text(json.dumps(schema, indent=2, ensure_ascii=False), encoding="utf-8")
