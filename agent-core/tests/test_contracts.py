import json
from unittest.mock import ANY, patch

import pytest
from pydantic import ValidationError

from handiwork_core.__main__ import main
from handiwork_core.compiler.skill_schema import Skill
from handiwork_core.contracts import SCHEMAS, Envelope, EvalRow, Health, MockScript, RunRequest, RunResult

FX = SCHEMAS / "fixtures"


@pytest.mark.parametrize(
    "name,model",
    [
        ("run_request", RunRequest),
        ("run_result", RunResult),
        ("eval_row", EvalRow),
        ("health", Health),
        ("skill_example", Skill),
        ("mock_script_example", MockScript),
    ],
)
def test_shared_documents(name, model):
    if name.endswith("example"):
        value = json.loads((FX / f"{name}.json").read_text())
    else:
        value = json.loads((FX / "run_examples.json").read_text())[name]
    assert json.loads(model.model_validate(value).model_dump_json()) == value


@pytest.mark.parametrize(
    "example", json.loads((FX / "ipc_examples.json").read_text()), ids=lambda e: e["envelope"]["type"]
)
def test_shared_envelopes(example):
    value = example["envelope"]
    assert Envelope.model_validate_json(json.dumps(value)).model_dump() == value


def test_dependencies():
    skill = json.loads((FX / "skill_example.json").read_text())
    skill["steps"][0]["depends_on"] = ["s4"]
    with pytest.raises(ValidationError, match="Cyclic"):
        Skill.model_validate(skill)


def test_entrypoint(monkeypatch):
    monkeypatch.setenv("HANDIWORK_PORT", "18333")
    with patch("handiwork_core.__main__.uvicorn.run") as run:
        main()
    run.assert_called_once_with("handiwork_core.main:app", host="127.0.0.1", port=18333, log_config=ANY)
    # The token-redacting filter is on every uvicorn handler.
    config = run.call_args.kwargs["log_config"]
    assert all("redact_tokens" in handler["filters"] for handler in config["handlers"].values())
