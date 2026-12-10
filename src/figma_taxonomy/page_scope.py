"""Resolve an explicit page locally against the complete file response."""

from figma_taxonomy.config import TaxonomyConfig


class PageScopeError(ValueError):
    """The selected page cannot be identified unambiguously."""


def select_page(
    file: dict, config: TaxonomyConfig, page: str | None, artifact: dict | None = None,
) -> tuple[dict, dict | None]:
    recorded = artifact is not None and "figma_page" in artifact
    if page is None and not recorded:
        return file, None
    document = file.get("document", file)
    pages = [p for p in document.get("children", []) if p.get("type") in {"CANVAS", "PAGE"}]

    def resolve(key: str, value: str) -> dict:
        if not isinstance(value, str) or not value:
            raise PageScopeError(f"Page {key} must be a non-empty string.")
        matches = [p for p in pages if p.get(key) == value]
        if not matches:
            available = [p.get(key) for p in pages]
            raise PageScopeError(f"Page '{value}' not found by {key}. Available: {available}")
        if len(matches) > 1:
            raise PageScopeError(f"Page '{value}' is ambiguous by {key}.")
        return matches[0]

    if recorded:
        scope = artifact["figma_page"]
        if not isinstance(scope, dict) or not isinstance(scope.get("name"), str):
            raise PageScopeError("Invalid recorded figma_page: expected a page name and optional ID.")
        key = "id" if "id" in scope else "name"
        selected = resolve(key, scope[key])
        if page is not None and resolve("name", page) is not selected:
            raise PageScopeError(f"Page '{page}' conflicts with recorded page '{scope['name']}'.")
    else:
        selected = resolve("name", page)
    scope = {"name": selected["name"]}
    if selected.get("id"):
        scope["id"] = selected["id"]
    config.figma.exclude_pages = []
    return {**file, "document": {**document, "children": [selected]}}, scope
