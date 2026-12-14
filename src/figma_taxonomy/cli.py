"""CLI entrypoint for figma-taxonomy-gen."""

from __future__ import annotations

import json
import os
from pathlib import Path

import click

from figma_taxonomy.auth_cli import auth
from figma_taxonomy.config import TaxonomyConfig, load_config
from figma_taxonomy.extractor import explain_detection, extract_elements, extract_screens
from figma_taxonomy.figma_client import fetch_file, load_fixture
from figma_taxonomy.models import Screen, ScreenElement, TaxonomyEvent
from figma_taxonomy.page_scope import select_page
from figma_taxonomy.taxonomy_engine import generate_taxonomy
from figma_taxonomy.validate import diff_taxonomies, diff_taxonomy_dicts

SUPPORTED_OUTPUT_FORMATS = ("excel", "csv", "json", "markdown", "amplitude-csv")


def _fetch_file(url: str, no_cache: bool, cache_ttl: float, offline: bool, version: str | None) -> dict:
    try:
        return fetch_file(url, no_cache=no_cache, cache_ttl=cache_ttl, offline=offline, version=version)
    except (ValueError, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc


def _load_config(path: Path | None) -> TaxonomyConfig:
    try:
        return load_config(path)
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc


def _generate_taxonomy(
    elements: list[ScreenElement], config: TaxonomyConfig, screens: list[Screen],
) -> list[TaxonomyEvent]:
    try:
        return generate_taxonomy(elements, config, screens=screens)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


def _print_source_changes(changes: list[dict]) -> None:
    if changes:
        click.echo(f"\n  Source changes ({len(changes)}):")
        for change in changes:
            click.echo(f"    {change['event_name']}:")
            for node in change["added"]:
                click.echo(f"      + node {node}")
            for node in change["removed"]:
                click.echo(f"      - node {node}")


def _print_metadata_changes(label: str, changes: list[dict]) -> None:
    if changes:
        click.echo(f"\n  {label} changes ({len(changes)}):")
        for change in changes:
            click.echo(f"    {change['event_name']}: {change['from']} -> {change['to']}")


def _print_schema_changes(changes: list[dict]) -> None:
    if changes:
        click.echo(f"\n  Property schema changes ({len(changes)}):")
        for change in changes:
            click.echo(f"    {change['event_name']}/{change['property']}:")
            for key, values in change["changes"].items():
                click.echo(f"      {key}: {values['from']!r} -> {values['to']!r}")


@click.group()
@click.version_option()
def main():
    """Extract interactive UI elements from Figma designs and generate Amplitude event taxonomies."""
    pass


main.add_command(auth)


@main.command()
@click.argument("figma_url", required=False)
@click.option("--fixture", type=click.Path(exists=True, path_type=Path), help="Use a local JSON fixture instead of Figma API")
@click.option("--config", "-c", "config_path", type=click.Path(exists=True, path_type=Path), help="Path to taxonomy.config.yaml")
@click.option("--output", "-o", "output_dir", type=click.Path(path_type=Path), default=None, help="Output directory (defaults to config output.directory)")
@click.option(
    "--format",
    "-f",
    "formats",
    default=None,
    help="Comma-separated output formats (defaults to output.formats from config)",
)
@click.option("--page", help="Extract only a specific page by name")
@click.option("--explain", "explain_path", type=click.Path(path_type=Path, dir_okay=False), help="Write a JSON report of node decisions and generated events")
@click.option("--figma-version", "version", help="Exact saved Figma version ID")
@click.option("--no-cache", is_flag=True, help="Skip Figma API cache")
@click.option("--cache-ttl", type=click.FloatRange(min=0), default=300, show_default=True, help="Maximum cached age in seconds")
@click.option("--offline", is_flag=True, help="Use a previously cached Figma file without requests")
@click.option("--ai", "use_ai", is_flag=True, help="Enrich events with Claude-suggested properties")
@click.option("--yes", "-y", "assume_yes", is_flag=True, help="Skip cost-estimate confirmation prompt")
def extract(figma_url, fixture, config_path, output_dir, formats, page, explain_path, no_cache, cache_ttl, offline, version, use_ai, assume_yes):
    """Extract taxonomy from a Figma file.

    Pass a Figma URL to fetch from the API, or use --fixture with a local JSON file.
    """
    if fixture and version is not None:
        raise click.UsageError("--figma-version requires a remote Figma source.")
    if not figma_url and not fixture:
        raise click.UsageError("Provide a Figma URL or use --fixture with a local JSON file.")

    config = _load_config(config_path)
    format_list = _parse_formats(formats, config.output.formats)
    output_dir = Path(output_dir if output_dir is not None else config.output.directory)
    if explain_path is not None:
        reserved = {output_dir / name for name in (
            "taxonomy.xlsx", "taxonomy.csv", "taxonomy.json", "taxonomy.md",
            "taxonomy.amplitude.csv", "taxonomy.amplitude.json",
        )}
        reserved.update(path for path in (fixture, config_path) if path is not None)
        if explain_path.resolve() in {path.resolve() for path in reserved}:
            raise click.ClickException("Use a different path for --explain; it must not replace inputs or taxonomy outputs.")

    if fixture:
        click.echo(f"Loading fixture: {fixture}")
        figma_file = load_fixture(fixture)
    else:
        click.echo(f"Fetching Figma file: {figma_url}")
        figma_file = _fetch_file(figma_url, no_cache=no_cache, cache_ttl=cache_ttl, offline=offline, version=version)

    source_version = figma_file.get("version")
    if source_version is not None:
        click.echo(f"Figma version: {source_version}")

    click.echo("Extracting interactive elements...")
    try:
        figma_file, scope = select_page(figma_file, config, page)
        elements = extract_elements(figma_file, config)
        screens = extract_screens(figma_file, config)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Found {len(elements)} interactive elements")

    click.echo("Generating taxonomy...")
    events = _generate_taxonomy(elements, config, screens)
    click.echo(f"Generated {len(events)} events")

    if use_ai or config.ai.enabled:
        events = _run_enrichment(events, config, assume_yes)

    if "amplitude-csv" in format_list:
        from figma_taxonomy.output.amplitude_data_csv import build_import_rows
        try:
            build_import_rows(events)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc

    output_dir.mkdir(parents=True, exist_ok=True)

    if "excel" in format_list:
        from figma_taxonomy.output.excel import write_excel
        path = output_dir / "taxonomy.xlsx"
        write_excel(events, config, path)
        click.echo(f"  Excel:    {path}")

    if "csv" in format_list:
        from figma_taxonomy.output.amplitude_csv import write_csv
        path = output_dir / "taxonomy.csv"
        write_csv(events, config, path)
        click.echo(f"  CSV:      {path}")

    if "amplitude-csv" in format_list:
        from figma_taxonomy.output.amplitude_data_csv import IMPORT_NOTES, write_amplitude_csv
        path = output_dir / "taxonomy.amplitude.csv"
        companion_path = write_amplitude_csv(events, config, path, figma_version=source_version, figma_page=scope)
        click.echo(f"  Amplitude CSV: {path}")
        click.echo(f"  Companion:     {companion_path}")
        click.echo(f"  {IMPORT_NOTES}")

    if "json" in format_list:
        from figma_taxonomy.output.json_schema import write_json
        path = output_dir / "taxonomy.json"
        write_json(events, config, path, figma_version=source_version, figma_page=scope)
        click.echo(f"  JSON:     {path}")

    if "markdown" in format_list:
        from figma_taxonomy.output.markdown import write_markdown
        path = output_dir / "taxonomy.md"
        write_markdown(events, config, path)
        click.echo(f"  Markdown: {path}")

    if explain_path is not None:
        explain_path.parent.mkdir(parents=True, exist_ok=True)
        explain_path.write_text(json.dumps(explain_detection(figma_file, config, events), indent=2, ensure_ascii=False), encoding="utf-8")
        click.echo(f"  Explanation: {explain_path}")
    click.echo(f"\nDone! {len(events)} events written to {output_dir}/")


def _parse_formats(raw_formats: str | None, config_formats: list[str]) -> list[str]:
    requested = config_formats if raw_formats is None else raw_formats.split(",")
    normalized: list[str] = []

    for format_name in requested:
        cleaned = format_name.strip().lower()
        if cleaned and cleaned not in normalized:
            normalized.append(cleaned)

    if not normalized:
        raise click.UsageError("At least one output format must be specified.")

    invalid = [format_name for format_name in normalized if format_name not in SUPPORTED_OUTPUT_FORMATS]
    if invalid:
        supported = ", ".join(SUPPORTED_OUTPUT_FORMATS)
        invalid_names = ", ".join(invalid)
        raise click.UsageError(
            f"Unknown output format(s): {invalid_names}. Supported formats: {supported}."
        )

    return normalized


@main.command()
@click.argument("taxonomy_path", type=click.Path(exists=True, path_type=Path))
@click.option("--figma", "figma_url", help="Figma file URL to validate against")
@click.option("--fixture", type=click.Path(exists=True, path_type=Path), help="Local JSON fixture instead of Figma API")
@click.option("--config", "-c", "config_path", type=click.Path(exists=True, path_type=Path), help="Path to taxonomy.config.yaml")
@click.option("--figma-version", "version", help="Exact saved Figma version ID")
@click.option("--no-cache", is_flag=True, help="Skip Figma API cache")
@click.option("--cache-ttl", type=click.FloatRange(min=0), default=0, show_default=True, help="Maximum cached age; validation fetches fresh data by default")
@click.option("--offline", is_flag=True, help="Validate against a previously cached Figma file")
@click.option("--exit-code", is_flag=True, help="Exit non-zero if drift is detected (for CI)")
@click.option("--page", help="Page name for validating a legacy or scoped taxonomy")
def validate(taxonomy_path, figma_url, fixture, config_path, no_cache, cache_ttl, offline, version, exit_code, page):
    """Check an existing taxonomy JSON for drift against the current Figma file."""
    if fixture and version is not None:
        raise click.UsageError("--figma-version requires a remote Figma source.")
    if not figma_url and not fixture:
        raise click.UsageError("Provide --figma URL or --fixture with a local JSON file.")

    config = _load_config(config_path)

    stored = json.loads(Path(taxonomy_path).read_text(encoding="utf-8"))
    existing_events = stored.get("events", {})

    if fixture:
        figma_file = load_fixture(fixture)
    else:
        figma_file = _fetch_file(figma_url, no_cache=no_cache, cache_ttl=cache_ttl, offline=offline, version=version)

    try:
        figma_file, _ = select_page(figma_file, config, page, stored)
        elements = extract_elements(figma_file, config)
        screens = extract_screens(figma_file, config)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if figma_file.get("version") is not None:
        click.echo(f"Figma version: {figma_file['version']}")
    current_events = _generate_taxonomy(elements, config, screens)

    report = diff_taxonomies(existing_events, current_events)

    if report.is_clean():
        click.echo(click.style("No drift detected.", fg="green"))
        return

    click.echo(click.style("Drift detected:", fg="yellow", bold=True))
    if report.added:
        click.echo(f"\n  Added ({len(report.added)}):")
        for event in report.added:
            click.echo(f"    + {event.event_name}  (nodes {', '.join(event.source_node_ids)})")
    if report.removed:
        click.echo(f"\n  Removed ({len(report.removed)}):")
        for name in report.removed:
            click.echo(f"    - {name}")
    if report.renamed:
        click.echo(f"\n  Renamed ({len(report.renamed)}):")
        for old, new in report.renamed:
            click.echo(f"    {old} -> {new}")
    if report.property_changes:
        click.echo(f"\n  Property changes ({len(report.property_changes)}):")
        for change in report.property_changes:
            click.echo(f"    {change['event_name']}:")
            for prop in change["added"]:
                click.echo(f"      + {prop}")
            for prop in change["removed"]:
                click.echo(f"      - {prop}")

    _print_source_changes(report.source_changes)
    _print_metadata_changes("Category", report.category_changes)
    _print_metadata_changes("Event description", report.description_changes)
    _print_schema_changes(report.property_schema_changes)

    if exit_code:
        raise SystemExit(1)


@main.command()
@click.argument("taxonomy_path", type=click.Path(exists=True, path_type=Path))
@click.option("--dry-run", is_flag=True, help="Print what would be pushed without calling the API")
@click.option("--base-url", default="https://amplitude.com", help="Amplitude base URL")
def push(taxonomy_path, dry_run, base_url):
    """Push a taxonomy JSON to Amplitude's Taxonomy API (project access required)."""
    from figma_taxonomy.amplitude_push import events_for_push, make_client, push_taxonomy

    api_key = os.environ.get("AMPLITUDE_API_KEY")
    secret_key = os.environ.get("AMPLITUDE_SECRET_KEY")
    if not dry_run and not (api_key and secret_key):
        raise click.ClickException(
            "AMPLITUDE_API_KEY and AMPLITUDE_SECRET_KEY must be set for non-dry-run pushes."
        )

    try:
        stored = json.loads(Path(taxonomy_path).read_text(encoding="utf-8"))
        events = events_for_push(stored)
    except (OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Loaded {len(events)} events from {taxonomy_path}")

    client = make_client(api_key or "dry", secret_key or "dry", base_url=base_url)
    try:
        result = push_taxonomy(events, client=client, dry_run=dry_run)
    finally:
        client.close()

    if dry_run and not result.errors:
        categories = sorted({e.flow for e in events if e.flow})
        associations = sum(len(e.properties) for e in events)
        click.echo("\nDry run - validated local input (remote changes unknown):")
        click.echo(f"  {len(categories)} categories: {categories}")
        click.echo(f"  {associations} event/property associations")
        click.echo(f"  {len(events)} events")
        return

    click.echo(f"\nCreated: {len(result.events_created)} events, "
               f"{len(result.property_associations_created)} event/property associations, "
               f"{len(result.categories_created)} categories")
    if result.events_skipped:
        click.echo(f"Reused matching events: {len(result.events_skipped)}")
    if result.property_associations_skipped:
        click.echo(f"Reused matching associations: {len(result.property_associations_skipped)}")
    if result.errors:
        click.echo(click.style(f"\n{len(result.errors)} error(s):", fg="red"))
        for err in result.errors[:10]:
            click.echo(f"  {err}")
        raise SystemExit(1)


@main.command(name="diff")
@click.argument("old_path", type=click.Path(exists=True, path_type=Path))
@click.argument("new_path", type=click.Path(exists=True, path_type=Path))
@click.option("--exit-code", is_flag=True, help="Exit non-zero if any differences found")
def diff_cmd(old_path, new_path, exit_code):
    """Diff two taxonomy JSON files (e.g., before/after a design change)."""
    old = json.loads(Path(old_path).read_text(encoding="utf-8")).get("events", {})
    new = json.loads(Path(new_path).read_text(encoding="utf-8")).get("events", {})

    report = diff_taxonomy_dicts(old, new)

    if report.is_clean():
        click.echo(click.style("Taxonomies match.", fg="green"))
        return

    click.echo(click.style("Differences:", fg="yellow", bold=True))
    if report.added:
        click.echo(f"\n  Added ({len(report.added)}):")
        for event in report.added:
            click.echo(f"    + {event.event_name}")
    if report.removed:
        click.echo(f"\n  Removed ({len(report.removed)}):")
        for name in report.removed:
            click.echo(f"    - {name}")
    if report.renamed:
        click.echo(f"\n  Renamed ({len(report.renamed)}):")
        for old_name, new_name in report.renamed:
            click.echo(f"    {old_name} -> {new_name}")
    if report.property_changes:
        click.echo(f"\n  Property changes ({len(report.property_changes)}):")
        for change in report.property_changes:
            click.echo(f"    {change['event_name']}:")
            for prop in change["added"]:
                click.echo(f"      + {prop}")
            for prop in change["removed"]:
                click.echo(f"      - {prop}")

    _print_source_changes(report.source_changes)
    _print_metadata_changes("Category", report.category_changes)
    _print_metadata_changes("Event description", report.description_changes)
    _print_schema_changes(report.property_schema_changes)

    if exit_code:
        raise SystemExit(1)


def _run_enrichment(
    events: list[TaxonomyEvent], config: TaxonomyConfig, assume_yes: bool,
) -> list[TaxonomyEvent]:
    from figma_taxonomy.ai_enricher import (
        enrich_events,
        estimate_cost,
        plan_batches,
    )

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise click.ClickException("Set ANTHROPIC_API_KEY or drop --ai.")

    try:
        import anthropic
    except ImportError:
        raise click.ClickException(
            "anthropic package not installed. Install with: uv pip install 'figma-taxonomy-gen[ai]'"
        )

    try:
        prompts = [prompt for _, _, prompt in plan_batches(events, config)]
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    estimate = estimate_cost(prompts, model=config.ai.model)
    cost = estimate['est_cost_usd']
    cost_label = f"${cost:.4f}" if cost is not None else "unavailable (unknown model pricing)"
    click.echo(
        f"\nAI enrichment: {estimate['num_calls']} call(s), "
        f"~{estimate['est_input_tokens']} input tokens, "
        f"est. cost {cost_label} ({estimate['model']})"
    )
    if not assume_yes and not click.confirm("Proceed?", default=True):
        click.echo("Skipping enrichment.")
        return events

    client = anthropic.Anthropic(api_key=api_key)
    click.echo("Calling Claude for property suggestions...")
    original_prop_count = sum(len(e.properties) for e in events)
    try:
        enriched = enrich_events(
            events, config, client=client,
            model=config.ai.model, max_tokens=config.ai.max_tokens,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        client.close()
    new_prop_count = sum(len(e.properties) for e in enriched) - original_prop_count
    click.echo(f"Enrichment added {max(new_prop_count, 0)} new properties across {len(enriched)} events.")
    return enriched
