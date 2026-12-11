import json
import site
from pathlib import Path

import httpx
import pytest

# The offline tool is run with the core environment. Use the same renderer and its dependencies
# when pytest is launched from the separate benchmark environment.
repo = Path(__file__).resolve().parents[2]
site.addsitedir(str(next((repo / "agent-core/.venv/lib").glob("python*/site-packages"))))
from tools.grounding_eval import evaluate, load_items  # noqa: E402


@pytest.mark.parametrize("arm", ["a", "b"])
async def test_offline_endpoint(tmp_path, arm):
    obs = json.loads((repo / "agent-core/tests/fixtures/window.json").read_text())
    obs["window_b64"] = "fixture"
    label = json.loads((repo / "agent-core/tests/fixtures/model_action.json").read_text())
    for index, ax_id in enumerate([1, 3]):
        item = dict(
            observation=obs,
            answer=label | {"ax_id": ax_id},
            history=[],
            options=dict(task_id="export", prompt="Export"),
            run_id="one",
            steps_completed=index,
            purpose="next_action",
        )
        (tmp_path / f"{index}.json").write_text(json.dumps(item))

    def endpoint(req):
        body = json.loads(req.content)
        assert req.url.path == "/v1/chat/completions" and body["model"] == "stub"
        prompt = body["messages"][1]["content"][-1]["text"]
        assert ("Controls on screen" in prompt) == (arm == "b")
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(label | {"ax_id": 3})}}],
                "usage": {"prompt_tokens": 37},
            },
        )

    async with httpx.AsyncClient(
        base_url="http://stub/v1/", transport=httpx.MockTransport(endpoint)
    ) as client:
        summary = await evaluate(client, load_items(tmp_path), arm, "stub", 1, None, tmp_path / "rows.jsonl")
    assert summary["overall"] == {"correct": 2 if arm == "b" else 0, "total": 2}
    assert summary["median_prompt_tokens"] == 37 and summary["wrongly_destructive"] == 0
    assert len((tmp_path / "rows.jsonl").read_text().splitlines()) == 2
