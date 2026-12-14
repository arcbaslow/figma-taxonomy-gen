import json
from pathlib import Path

from click.testing import CliRunner

from figma_taxonomy.cli import main
from figma_taxonomy.validate import diff_taxonomy_dicts


def test_legacy_empty_descriptions_and_literal_whitespace() -> None:
    for before in ({}, {"description": None}, {"description": ""}):
        for after in ({}, {"description": None}, {"description": ""}):
            assert diff_taxonomy_dicts({"pay": before}, {"pay": after}).is_clean()
    report = diff_taxonomy_dicts({"pay": {}}, {"pay": {"description": " "}})
    assert report.description_changes == [{"event_name": "pay", "from": "", "to": " "}]


def test_visible_text_only_changes_validate_and_diff(tmp_path: Path) -> None:
    fixture = tmp_path / "design.json"
    design = json.loads((Path(__file__).parent / "fixtures/banking_app.json").read_text())
    page = design["document"]["children"][0]
    frame = page["children"][0]
    button = frame["children"][2]
    design["document"]["children"] = [page]
    page["children"] = [frame]
    frame["children"] = [button]
    runner = CliRunner()
    plans = []
    for directory, label in [("old", "Log In"), ("new", "Log In!")]:
        button["children"][0]["characters"] = label
        fixture.write_text(json.dumps(design))
        output = tmp_path / directory
        result = runner.invoke(main, ["extract", "--fixture", str(fixture), "--format", "json",
                                      "--output", str(output)])
        assert result.exit_code == 0, result.output
        plans.append(next(output.glob("*.json")))
    before, after = [json.loads(path.read_text())["events"] for path in plans]
    report = diff_taxonomy_dicts(before, after)
    name = next(name for name, body in before.items() if body["source"] == "figma:node_id:1:14")
    assert report.description_changes == [
        {"event_name": name, "from": "User clicks Log In", "to": "User clicks Log In!"}
    ]
    assert all(not value for key, value in vars(report).items() if key != "description_changes")
    for command in (["validate", str(plans[0]), "--fixture", str(fixture)],
                    ["diff", *map(str, plans)]):
        assert runner.invoke(main, command).exit_code == 0
        result = runner.invoke(main, [*command, "--exit-code"])
        assert result.exit_code == 1 and "Event description changes (1)" in result.output
        assert f"{name}: User clicks Log In -> User clicks Log In!" in result.output
