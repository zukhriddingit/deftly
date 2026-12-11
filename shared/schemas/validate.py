#!/usr/bin/env python3
"""Validate JSON against the Handiwork schemas.

Usage (from the repo root):
  uv run --project agent-core python shared/schemas/validate.py              # all bundled fixtures
  uv run --project agent-core python shared/schemas/validate.py --ipc-dir D  # every *.json in D as an IPC envelope
  uv run --project agent-core python shared/schemas/validate.py --rows F     # every line of F as an eval_row
  uv run --project agent-core python shared/schemas/validate.py --skill F    # F as a compiled skill

Exits 1 and prints every problem if anything fails.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

HERE = Path(__file__).resolve().parent
BASE = "https://handiwork.local/schemas/"


def _load(name: str) -> dict:
    return json.loads((HERE / name).read_text())


def registry() -> Registry:
    reg = Registry()
    for name in ("ipc.schema.json", "skill.schema.json", "run.schema.json", "mock_script.schema.json"):
        schema = _load(name)
        reg = reg.with_resource(schema["$id"], Resource.from_contents(schema))
    return reg


def validator(ref: str) -> Draft202012Validator:
    """ref is like 'ipc.schema.json' or 'run.schema.json#/$defs/eval_row'."""
    return Draft202012Validator({"$ref": BASE + ref}, registry=registry())


def problems(v: Draft202012Validator, doc: object, label: str) -> list[str]:
    out = []
    for err in sorted(v.iter_errors(doc), key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in err.absolute_path) or "(root)"
        out.append(f"{label}: {where}: {err.message[:300]}")
    return out


def check_fixtures() -> list[str]:
    out: list[str] = []
    fx = HERE / "fixtures"

    ipc = validator("ipc.schema.json")
    seen = set()
    for i, ex in enumerate(json.loads((fx / "ipc_examples.json").read_text())):
        env = ex["envelope"]
        seen.add(env.get("type"))
        out += problems(ipc, env, f"ipc_examples[{i}] {env.get('type')}")
    declared = {
        d["$ref"].split("msg_")[1] for d in _load("ipc.schema.json")["oneOf"]
    }
    for missing in sorted(declared - seen):
        out.append(f"ipc_examples: no example for message type '{missing}'")

    out += problems(validator("skill.schema.json"), json.loads((fx / "skill_example.json").read_text()), "skill_example")

    runs = json.loads((fx / "run_examples.json").read_text())
    out += problems(validator("run.schema.json#/$defs/run_request"), runs["run_request"], "run_request")
    out += problems(validator("run.schema.json#/$defs/run_result"), runs["run_result"], "run_result")
    out += problems(validator("run.schema.json#/$defs/eval_row"), runs["eval_row"], "eval_row")
    out += problems(validator("run.schema.json#/$defs/health"), runs["health"], "health")
    for name in ("run_progress", "conflict", "abort_response", "record_request", "record_started", "recorded_skill"):
        out += problems(validator(f"run.schema.json#/$defs/{name}"), runs[name], name)
    out += problems(
        validator("mock_script.schema.json"),
        json.loads((fx / "mock_script_example.json").read_text()),
        "mock_script_example",
    )
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ipc-dir", type=Path)
    ap.add_argument("--rows", type=Path)
    ap.add_argument("--skill", type=Path)
    args = ap.parse_args()

    out: list[str] = []
    count = 0
    if args.ipc_dir:
        v = validator("ipc.schema.json")
        files = sorted(args.ipc_dir.glob("*.json"))
        if not files:
            out.append(f"{args.ipc_dir}: no .json files found")
        for f in files:
            count += 1
            out += problems(v, json.loads(f.read_text()), f.name)
    if args.rows:
        v = validator("run.schema.json#/$defs/eval_row")
        for n, line in enumerate(args.rows.read_text().splitlines(), 1):
            if line.strip():
                count += 1
                out += problems(v, json.loads(line), f"{args.rows.name}:{n}")
    if args.skill:
        count += 1
        out += problems(validator("skill.schema.json"), json.loads(args.skill.read_text()), args.skill.name)
    if not (args.ipc_dir or args.rows or args.skill):
        out += check_fixtures()
        count = -1

    if out:
        print("\n".join(out))
        print(f"\nFAILED: {len(out)} problem(s)")
        return 1
    print("OK: bundled fixtures valid" if count == -1 else f"OK: {count} document(s) valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
