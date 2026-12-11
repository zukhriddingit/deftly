import asyncio
import json
import os
import random
import re
from pathlib import Path

from handiwork_core.contracts import CoreError, MockScript
from handiwork_core.grounding.hybrid_grounder import (
    POINTER,
    center,
    element_at,
    fractions,
    table,
    visible_nodes,
    window,
)
from handiwork_core.vlm.provider import Provider


def match(target, elements):
    if not target:
        return None
    candidates = [
        (i, n) for i, n in elements.items() if not target.get("role") or n["role"] == target["role"]
    ]
    for key in ("identifier", "title"):
        if target.get(key):
            for i, n in candidates:
                if n.get(key) == target[key]:
                    return i
    query = (target.get("title") or "").casefold()
    for i, n in candidates:
        title = (n.get("title") or "").casefold()
        if query and title and (query in title or title in query):
            return i
    return None


def keyword_ids(prompt, elements):
    words = re.findall(r"\w+", prompt.casefold())
    matches = []
    for i, n in elements.items():
        labels = set(
            re.findall(
                r"\w+", " ".join(n.get(k) or "" for k in ("title", "identifier", "description")).casefold()
            )
        )
        indices = [j for j, word in enumerate(words) if word in labels]
        if indices:
            matches.append((indices[0], -len(indices), i))
    return [i for _, _, i in sorted(matches)]


class MockProvider(Provider):
    name = model = "mock"
    free = True

    def __init__(self):
        path = os.getenv("HANDIWORK_MOCK_SCRIPT")
        self.script = MockScript.model_validate_json(Path(path).read_bytes()).root if path else {"tasks": {}}

    async def complete(self, request, model, usage):
        await asyncio.sleep(self.script.get("latency_ms", 20) / 1000)
        usage.input_tokens = max(1, len(request.prompt) // 4) + 128 * len(request.images)
        usage.usage_known = True
        usage.output_tokens = 24
        ctx = request.context
        obs = ctx["observation"]
        if ctx["purpose"] == "explain":
            point = obs["cursor"]
            node = element_at(obs, point["x"], point["y"]) or {}
            title = node.get("title") or obs.get("app_name") or "Current window"
            return json.dumps(
                {"title": title, "body": node.get("description") or f"Inspect {title}.", "confidence": 0.9}
            )
        if ctx["purpose"] == "extract_habit":
            return json.dumps({"habit": f"In this app the user asks to {ctx['task_id']}."})
        if ctx["purpose"] == "verify_goal":
            # Script position alone cannot establish that the page shows the intended result.
            return json.dumps({"observation": "No scripted completion evidence.", "goal_achieved": False})
        answer = dict(
            observation="Scripted observation of the current screen.",
            remaining_steps=[],
            done=False,
            dismiss=False,
            action=None,
            label=None,
            ax_id=None,
            x=None,
            y=None,
            text=None,
            key=None,
            modifiers=[],
            dx=None,
            dy=None,
            risk_level="safe",
            confidence=0.95,
        )
        marks = table(obs)
        elements = dict(marks)
        # The script can describe a canvas target whose role has no numbered mark.
        marked = {id(n) for n in marks.values()}
        other = (n for n in visible_nodes(obs) if id(n) not in marked and n["role"] != "AXWindow")
        elements.update(enumerate(other, len(marks) + 1))
        task = self.script["tasks"].get(ctx["task_id"], {})
        index = ctx["steps_completed"]
        dismiss = [i for t in task.get("dismiss", []) if (i := match(t, elements))]
        private_options = {"reject non-essential", "reject all", "only necessary", "decline", "not now"}
        target_id = next(
            (i for i in dismiss if (elements[i].get("title") or "").casefold() in private_options),
            next(iter(dismiss), None),
        )
        if target_id:
            step = {"action": "click", "label": elements[target_id].get("title") or "Dismiss dialog"}
            answer["dismiss"] = True
        elif ctx["purpose"] == "heal":
            failing = ctx["failing_step"]
            step = failing
            target_id = match(failing.get("ax_selector"), elements)
            if target_id is None and index < len(task.get("steps", [])):
                target_id = match(task["steps"][index].get("target"), elements)
            if target_id is None:
                ids = keyword_ids(failing.get("label", ""), elements)
                target_id = next(iter(ids), None)
        elif task:
            if index >= len(task["steps"]):
                return json.dumps(answer | {"done": True})
            step = task["steps"][index]
            target_id = match(step.get("target"), elements)
        else:
            ids = keyword_ids(ctx.get("intent", request.prompt), elements)
            if index >= max(1, len(ids)):
                return json.dumps(answer | {"done": True})
            target_id = ids[index] if ids else next(iter(elements), None)
            step = {"action": "click"}
        answer.update({k: v for k, v in step.items() if k in answer and v is not None})
        if answer["action"] == "scroll" and answer["dx"] is None and answer["dy"] is None:
            # Use the default only when the script omits both deltas.
            answer.update(dx=0, dy=120)
        if answer["action"] in POINTER:
            pure = ctx["arm"] == "arm_a_pure_vlm"
            if not target_id:
                if not task and pure:
                    answer.update(x=0.5, y=0.5)
                else:
                    raise CoreError("MOCK_TARGET_MISSING")
            elif pure or target_id not in marks:
                frame = window(obs)
                x, y = center(elements[target_id]["frame"])
                noise = self.script.get("click_noise_px", 0) if pure else 0
                rng = random.Random(f"{ctx['task_id']}:{index}")
                nx, ny = fractions(frame, x + rng.uniform(-noise, noise), y + rng.uniform(-noise, noise))
                answer.update(x=max(0, min(1, nx)), y=max(0, min(1, ny)))
            else:
                answer["ax_id"] = target_id
        answer["label"] = answer["label"] or (elements.get(target_id, {}).get("title")) or step["action"]
        answer["remaining_steps"] = [answer["label"]]
        return json.dumps(answer)
