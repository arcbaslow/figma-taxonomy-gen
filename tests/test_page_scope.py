import hashlib
import json
from pathlib import Path

from click.testing import CliRunner

from figma_taxonomy.cli import main

FIXTURE = Path(__file__).parent / "fixtures/page_scope.json"


def test_cli_page_round_trip(tmp_path):
    runner = CliRunner()
    config = tmp_path / "config.yml"
    config.write_text("figma:\n  exclude_pages: [Checkout]\n")
    result = runner.invoke(main, ["extract", "--fixture", str(FIXTURE), "--page", "Checkout",
                                  "--config", str(config), "--format", "json,amplitude-csv",
                                  "--output", str(tmp_path)])
    assert result.exit_code == 0, result.output
    csv = (tmp_path / "taxonomy.amplitude.csv").read_bytes()
    # Exact bytes emitted by master for this fixture and page.
    assert hashlib.sha256(csv).hexdigest() == "1c9002f9836d3dc94a093a2fc4ef98e6c4bca4dec6d2ef1c8a954b7c223fccbb"
    source = tmp_path / "file.json"
    for path in (tmp_path / "taxonomy.json", tmp_path / "taxonomy.amplitude.json"):
        plan = json.loads(path.read_text())
        assert plan["figma_page"] == {"name": "Checkout", "id": "1:0"}
        assert plan["figma_version"] == "old"
        design = json.loads(FIXTURE.read_text())
        checkout, profile = design["document"]["children"]

        def validate(*options):
            source.write_text(json.dumps(design))
            return runner.invoke(main, ["validate", str(path), "--fixture", str(source),
                                        "--config", str(config), "--exit-code", *options])

        assert validate().exit_code == 0
        assert "conflicts" in validate("--page", "Profile").output
        profile["children"][0]["name"] = "Other"
        assert validate().exit_code == 0
        checkout["children"][0]["name"] = "Changed"
        assert "Drift detected" in validate().output
        checkout["id"] = "replacement"
        assert "not found by id" in validate().output
        del plan["figma_page"]
        design = json.loads(FIXTURE.read_text())
        path.write_text(json.dumps(plan))
        assert validate("--page", "Checkout").exit_code == 0
        assert "Drift detected" in validate().output
        design["document"]["children"][1]["name"] = "Checkout"
        assert "ambiguous" in validate("--page", "Checkout").output
