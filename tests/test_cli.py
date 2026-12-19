import json
from pathlib import Path

from dev_orchestrator.cli import main
from dev_orchestrator.schemas import SCHEMAS

ROOT = Path(__file__).resolve().parents[1]


def test_validate_example(capsys):
    assert main(["validate", str(ROOT / "examples/project.toml")]) == 0
    assert "valid" in capsys.readouterr().out


def test_invalid_config(tmp_path, capsys):
    path = tmp_path / "bad.toml"
    path.write_text('project = "test"\n[polling]\ngithub_seconds = 0\n', encoding="utf-8")
    assert main(["validate", str(path)]) == 1
    assert capsys.readouterr().err


def test_export_and_checked_in_schemas(tmp_path):
    assert main(["schema", "--output", str(tmp_path)]) == 0
    assert {p.name for p in (ROOT / "schemas/v1").glob("*.schema.json")} == {
        f"{name}.schema.json" for name in SCHEMAS
    }
    for name in SCHEMAS:
        generated = json.loads((tmp_path / f"{name}.schema.json").read_text(encoding="utf-8"))
        checked_in = json.loads(
            (ROOT / "schemas/v1" / f"{name}.schema.json").read_text(encoding="utf-8")
        )
        assert generated == checked_in


def test_print_schema(capsys):
    assert main(["schema", "execution-state"]) == 0
    assert json.loads(capsys.readouterr().out)["title"] == "ExecutionState"
