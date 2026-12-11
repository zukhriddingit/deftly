"""Validators for the shared contracts in shared/schemas (read-only; eval-bench never edits them)."""

from __future__ import annotations

import json
from functools import cache

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from harness.paths import SCHEMAS_DIR

BASE = "https://handiwork.local/schemas/"
SCHEMA_FILES = ("ipc.schema.json", "skill.schema.json", "run.schema.json", "mock_script.schema.json")


@cache
def _registry() -> Registry:
    reg = Registry()
    for name in SCHEMA_FILES:
        schema = json.loads((SCHEMAS_DIR / name).read_text())
        reg = reg.with_resource(schema["$id"], Resource.from_contents(schema))
    return reg


@cache
def validator(ref: str) -> Draft202012Validator:
    """ref is e.g. 'ipc.schema.json' or 'run.schema.json#/$defs/eval_row'."""
    return Draft202012Validator({"$ref": BASE + ref}, registry=_registry())


def problems(ref: str, doc: object) -> list[str]:
    out = []
    for err in sorted(validator(ref).iter_errors(doc), key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in err.absolute_path) or "(root)"
        out.append(f"{where}: {err.message[:300]}")
    return out


def ipc_problems(envelope: object) -> list[str]:
    return problems("ipc.schema.json", envelope)


def row_problems(row: object) -> list[str]:
    return problems("run.schema.json#/$defs/eval_row", row)


def run_request_problems(req: object) -> list[str]:
    return problems("run.schema.json#/$defs/run_request", req)


def run_result_problems(res: object) -> list[str]:
    return problems("run.schema.json#/$defs/run_result", res)


def mock_script_problems(script: object) -> list[str]:
    return problems("mock_script.schema.json", script)


ARMS = ("arm_a_pure_vlm", "arm_b_hybrid_ax_vlm", "arm_c_compiled_self_heal")
DRIFT_TYPES = ("moved", "renamed", "renamed_id", "popup", "combined")
SIGNAL_SUBSETS = (("relative_xy",), ("ax",), ("ax", "phash"), ("ax", "phash", "relative_xy"))
ALL_SIGNALS = ["ax", "phash", "relative_xy"]
