"""Pydantic boundary models backed directly by the integrator's offline schemas."""

import json
from functools import cache
from pathlib import Path
from typing import ClassVar

from jsonschema import Draft202012Validator
from pydantic import RootModel, model_validator
from referencing import Registry, Resource

SCHEMA_FILES = ("ipc.schema.json", "run.schema.json", "skill.schema.json", "mock_script.schema.json")


PACKAGE = Path(__file__).resolve().parent


def schema_dir(package=PACKAGE):
    """The schemas bundled into an installed wheel, else the monorepo's shared/schemas."""
    bundled = package / "schemas"
    if all((bundled / name).is_file() for name in SCHEMA_FILES):
        return bundled
    return package.parents[2] / "shared" / "schemas"


SCHEMAS = schema_dir()


@cache
def registry():
    resources = []
    for path in SCHEMAS.glob("*.schema.json"):
        schema = json.loads(path.read_text())
        resources.append((schema["$id"], Resource.from_contents(schema)))
    return Registry().with_resources(resources)


@cache
def validator(reference):
    return Draft202012Validator({"$ref": f"https://handiwork.local/schemas/{reference}"}, registry=registry())


class Contract(RootModel[dict]):
    reference: ClassVar[str]

    @model_validator(mode="after")
    def check_schema(self):
        error = next(validator(self.reference).iter_errors(self.root), None)
        if error:
            # Error messages can otherwise include image data and arbitrary user text.
            location = ".".join(map(str, error.absolute_path)) or "body"
            raise ValueError(f"{location} violates {self.reference} ({error.validator})")
        return self


class Envelope(Contract):
    reference = "ipc.schema.json"


@cache
def run_fields(definition):
    schema = registry().contents("https://handiwork.local/schemas/run.schema.json")
    return schema["$defs"][definition]["properties"]


class RunRequest(Contract):
    reference = "run.schema.json#/$defs/run_request"

    def options(self):
        fields = run_fields("run_request")
        return {k: v["default"] for k, v in fields.items() if "default" in v} | self.root


class ObserveRequest(Contract):
    reference = "ipc.schema.json#/$defs/observe_request"


class Health(Contract):
    reference = "run.schema.json#/$defs/health"


class RunResult(Contract):
    reference = "run.schema.json#/$defs/run_result"


class RunProgress(Contract):
    reference = "run.schema.json#/$defs/run_progress"


class Conflict(Contract):
    reference = "run.schema.json#/$defs/conflict"


class AbortResponse(Contract):
    reference = "run.schema.json#/$defs/abort_response"


class RecordRequest(Contract):
    reference = "run.schema.json#/$defs/record_request"


class RecordStarted(Contract):
    reference = "run.schema.json#/$defs/record_started"


class RecordedSkill(Contract):
    reference = "run.schema.json#/$defs/recorded_skill"


class EvalRow(Contract):
    reference = "run.schema.json#/$defs/eval_row"


class MockScript(Contract):
    reference = "mock_script.schema.json"


class CoreError(Exception):
    """Safe, user-facing failure code or message."""
