"""Score saved model calls. Run with agent-core/.venv/bin/python to use the core renderer."""

import argparse
import asyncio
import json
import random
import statistics
import time
from collections import defaultdict
from pathlib import Path

import httpx
from handiwork_core.grounding.hybrid_grounder import element_at, global_point, table, window
from handiwork_core.grounding.prompting import render_request
from handiwork_core.vlm.anthropic import AnthropicProvider
from handiwork_core.vlm.provider import PRICES
from jsonschema import Draft202012Validator

ARMS = {"a": "arm_a_pure_vlm", "b": "arm_b_hybrid_ax_vlm"}
# A local 9B vision model takes about 8 to 12 seconds per screen; 8 s cut every call off.
REQUEST_TIMEOUT_S = 120.0
# A call whose price or usage is unknown counts at the most expensive configured rates; with no
# usage at all it counts as this many tokens (the runner's reservation, harness/budget.py).
UNKNOWN_INPUT_TOKENS, UNKNOWN_OUTPUT_TOKENS = 8_000, 16_000


def call_cost(usage):
    """(cost counted against the budget, price known). Unpriced calls never count as free."""
    if not usage.price_unknown:
        return usage.cost_usd, True
    rate_in, rate_out = max(PRICES.values(), key=lambda pair: pair[0] + pair[1])
    tokens_in, tokens_out = (
        (usage.input_tokens, usage.output_tokens)
        if usage.usage_known
        else (UNKNOWN_INPUT_TOKENS, UNKNOWN_OUTPUT_TOKENS)
    )
    return (tokens_in * rate_in + tokens_out * rate_out) / 1_000_000, False


def target(answer, obs):
    if answer.get("ax_id") is not None:
        return table(obs).get(answer["ax_id"])
    x, y = answer.get("x"), answer.get("y")
    if x is not None and y is not None and 0 <= x <= 1 and 0 <= y <= 1:
        return element_at(obs, *global_point(window(obs), x, y))
    return None


def identity(node):
    if node:
        return node["role"], node.get("identifier"), node.get("title") or node.get("description")
    return None


def load_items(folder):
    runs = defaultdict(list)
    for path in sorted(folder.glob("*.json")):
        item = json.loads(path.read_text())
        if item["purpose"] == "next_action" and item.get("answer"):
            runs[item["run_id"]].append(item | {"file": path.name})
    items = []
    for calls in runs.values():
        calls.sort(key=lambda c: (len(c["history"]), c["steps_completed"], c["file"]))
        earlier = {}
        later = set()
        for call in calls:
            for i, step in enumerate(call["history"]):
                # The core also records notes as plain strings (a wait: "looked again a moment later").
                if (
                    isinstance(step, dict)
                    and step.get("action") == "type"
                    and "text" not in step
                    and i in earlier
                ):
                    step["text"] = earlier[i].get("text")
            earlier[len(call["history"])] = call["answer"]
        for call in reversed(calls):
            call["later"] = later.copy()
            answer = call["answer"]
            if answer.get("action") == "click" and not answer.get("dismiss"):
                key = identity(target(answer, call["observation"]))
                if key and any(key[1:]):
                    later.add(key)
        items.extend(calls)
    return items


def judge(item, answer, arm):
    label, obs = item["answer"], item["observation"]
    if label["done"] or answer["done"]:
        return label["done"] == answer["done"] and answer["action"] is None
    action = label["action"]
    if action != answer["action"] or label.get("dismiss", False) != answer["dismiss"]:
        return False
    if action is None:
        return True  # a wait (not done, nothing to do yet) matched by a wait
    if action == "type":
        return label["text"] == answer["text"]
    if action == "hotkey":
        return label["key"] == answer["key"] and set(label["modifiers"]) == set(answer["modifiers"])
    if arm == "a" and answer["ax_id"] is not None:
        return False
    hit = target(answer, obs)
    if not hit:
        return False
    if action == "scroll" and any(answer.get(k) != label.get(k) for k in ("dx", "dy")):
        return False
    if hit == target(label, obs):
        return True
    key = identity(hit)
    return (
        action == "click"
        and not label.get("dismiss")
        and key in item["later"]
        and sum(identity(n) == key for n in table(obs).values()) == 1
    )


async def evaluate(client, items, arm, model, seed, limit, output, budget=float("inf")):
    samples = list(items)
    spent = [0.0]
    unpriced = [0]
    random.Random(seed).shuffle(samples)
    rows = []
    with output.open("w") as stream:
        for item in samples[:limit]:
            req = render_request(
                item["options"] | {"arm": ARMS[arm]},
                item["observation"],
                [],
                item["history"],
                "next_action",
                item["steps_completed"],
            )
            content = [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}
                for mime, data in req.images
            ]
            content.append({"type": "text", "text": req.prompt})
            body = {
                "model": model,
                "messages": [{"role": "system", "content": req.system}, {"role": "user", "content": content}],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "action", "strict": True, "schema": req.schema},
                },
            }
            start = time.monotonic()
            answer, tokens, error, cost, price_known = None, None, None, 0.0, True
            if isinstance(client, AnthropicProvider):
                reply = await client.call(req, override=model)
                answer, error = reply.data, reply.error
                tokens = sum(c.input_tokens for c in reply.calls)
                costs = [call_cost(c) for c in reply.calls]
                cost = sum(c for c, _ in costs)
                price_known = all(known for _, known in costs)
                unpriced[0] += sum(not known for _, known in costs)
            else:
                try:
                    response = await client.post("chat/completions", json=body, timeout=REQUEST_TIMEOUT_S)
                    response.raise_for_status()
                    result = response.json()
                    tokens = (result.get("usage") or {}).get("prompt_tokens")
                    parsed = json.loads(result["choices"][0]["message"]["content"])
                    if Draft202012Validator(req.schema).is_valid(parsed):
                        answer = parsed
                    else:
                        error = "invalid_schema"
                except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
                    error = type(exc).__name__
            spent[0] += cost
            label = item["answer"]
            kind = "done" if label["done"] else "dismiss" if label["dismiss"] else label["action"] or "wait"
            row = dict(
                file=item["file"],
                run_id=item["run_id"],
                task=item["options"]["task_id"],
                kind=kind,
                arm=arm,
                model=model,
                variant="current core prompt",
                seed=seed,
                answer=answer,
                error=error,
                ok=bool(answer and judge(item, answer, arm)),
                latency_ms=(time.monotonic() - start) * 1000,
                prompt_tokens=tokens,
                cost_usd=cost,
                price_unknown=not price_known,
                wrongly_destructive=bool(
                    answer and answer["risk_level"] == "destructive" and label["risk_level"] != "destructive"
                ),
            )
            rows.append(row)
            stream.write(json.dumps(row) + "\n")
            stream.flush()
            if spent[0] >= budget:
                print(f"budget reached: ${spent[0]:.4f}", flush=True)
                break

    def score(group):
        return {"correct": sum(r["ok"] for r in group), "total": len(group)}

    def grouped(key):
        return {
            label: score([r for r in rows if r[key] == label]) for label in sorted({r[key] for r in rows})
        }

    def median(key):
        values = [r[key] for r in rows if r[key] is not None]
        return statistics.median(values) if values else None

    return dict(
        overall=score(rows),
        by_kind=grouped("kind"),
        by_task=grouped("task"),
        wrongly_destructive=sum(r["wrongly_destructive"] for r in rows),
        median_latency_ms=median("latency_ms"),
        median_prompt_tokens=median("prompt_tokens"),
        cost_usd=round(spent[0], 4),
        unpriced_calls=unpriced[0],
        errors=sum(r["error"] is not None for r in rows),
    )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dump_dir", type=Path)
    parser.add_argument("--base-url", help="OpenAI-compatible endpoint (local model)")
    parser.add_argument("--provider", choices=["openai-compatible", "anthropic"], default="openai-compatible")
    parser.add_argument("--budget-usd", type=float, default=2.0, help="stop once this much is spent")
    parser.add_argument("--model", required=True)
    parser.add_argument("--arm", choices=ARMS, default="b")
    parser.add_argument("--timeout", type=float, default=REQUEST_TIMEOUT_S, help="seconds per model call")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path, default=Path("grounding-results.jsonl"))
    args = parser.parse_args()
    globals()["REQUEST_TIMEOUT_S"] = args.timeout
    items = load_items(args.dump_dir)
    if not items or (args.limit is not None and args.limit < 1):
        parser.error("provide labelled next-action dumps and a positive limit")
    if args.provider == "anthropic":
        from dotenv import load_dotenv

        load_dotenv(Path(__file__).resolve().parents[2] / "agent-core" / ".env")
        provider = AnthropicProvider()
        provider.timeout = args.timeout
        summary = await evaluate(
            provider, items, args.arm, args.model, args.seed, args.limit, args.out, args.budget_usd
        )
    else:
        if not args.base_url:
            parser.error("--base-url is required for an OpenAI-compatible endpoint")
        async with httpx.AsyncClient(base_url=args.base_url.rstrip("/") + "/") as client:
            summary = await evaluate(client, items, args.arm, args.model, args.seed, args.limit, args.out)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
