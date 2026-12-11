import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import anthropic
import httpx
import httpx2
import openai
import pytest

from handiwork_core.vlm.anthropic import AnthropicProvider
from handiwork_core.vlm.local import LocalProvider
from handiwork_core.vlm.mock import MockProvider
from handiwork_core.vlm.openai import OpenAIProvider
from handiwork_core.vlm.provider import ACTION, Reply, Request, Usage
from handiwork_core.vlm.router import Router


def request(obs):
    return Request(
        "system instructions",
        "visible prompt",
        [("image/png", obs["window_b64"])],
        ACTION,
        {
            "task_id": "sandbox_exporter_export_csv",
            "arm": "arm_b_hybrid_ax_vlm",
            "purpose": "next_action",
            "steps_completed": 0,
            "observation": obs,
            "secret_context": "never serialize context",
        },
    )


def anthropic_result(answer, **values):
    return SimpleNamespace(
        model="claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=100, output_tokens=20),
        content=[SimpleNamespace(type="text", text=json.dumps(answer))],
        **({"stop_reason": "end_turn"} | values),
    )


async def test_anthropic_sdk_shape_and_billing(observation, answer):
    client = Mock()
    create = client.with_options.return_value.beta.messages.create = AsyncMock(
        return_value=anthropic_result(answer)
    )
    provider = AnthropicProvider(client)
    result = await provider.call(request(observation))
    assert result.data == answer
    client.with_options.assert_called_once_with(timeout=15.0)
    args = create.await_args.kwargs
    assert set(args) == {"model", "max_tokens", "system", "messages", "output_config"}
    assert args["max_tokens"] == 16000 and args["output_config"]["effort"] == "medium"
    assert args["output_config"]["format"] == {"type": "json_schema", "schema": ACTION}
    assert args["messages"][0]["content"][0]["source"]["media_type"] == "image/png"
    assert result.calls[0].cost_usd == pytest.approx(0.0008)
    create.return_value = anthropic_result(answer, stop_reason="refusal")
    create.return_value.content = None
    refused = await provider.call(request(observation))
    assert refused.error == "MODEL_REFUSAL" and refused.calls[0].output_tokens == 20


@pytest.mark.parametrize(
    "status,expected", [(429, "MODEL_RATE_LIMIT"), (503, "MODEL_HTTP_503"), (0, "MODEL_CONNECTION_FAILED")]
)
async def test_sdk_errors_are_sanitized(observation, status, expected):
    for cls, sdk, http_module in (
        (OpenAIProvider, openai.AsyncOpenAI, httpx),
        (AnthropicProvider, anthropic.AsyncAnthropic, httpx2),
    ):

        def transport(req, module=http_module):
            if status:
                return module.Response(status, json={"error": {"message": "sensitive request details"}})
            raise module.ConnectError("unreachable", request=req)

        async with http_module.AsyncClient(transport=http_module.MockTransport(transport)) as http:
            provider = cls(sdk(api_key="offline-fixture", max_retries=0, http_client=http))
            reply = await provider.call(request(observation), "fixture-model")
            assert reply.error == expected and reply.data is None and len(reply.calls) == 1


@pytest.mark.parametrize("provider_class,timeout", [(OpenAIProvider, 15.0), (LocalProvider, 8.0)])
async def test_chat_sdk_serialization(observation, answer, provider_class, timeout):
    def transport(req):
        body = json.loads(req.content)
        assert req.extensions["timeout"]["read"] == timeout
        assert "secret_context" not in str(body)
        assert body["model"] == "fixture-model"
        assert body["response_format"] == {
            "type": "json_schema",
            "json_schema": {"name": "handiwork_response", "strict": True, "schema": ACTION},
        }
        image, text = body["messages"][1]["content"]
        assert image["image_url"]["url"].startswith("data:image/png;base64,")
        assert text == {"type": "text", "text": "visible prompt"}
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "created": 1,
                "object": "chat.completion",
                "model": "fixture-model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(answer)},
                    }
                ],
                "usage": {"prompt_tokens": 14, "completion_tokens": 7, "total_tokens": 21},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        sdk = openai.AsyncOpenAI(api_key="offline-fixture", http_client=http)
        reply = await provider_class(sdk).call(request(observation), "fixture-model")
    assert reply.data == answer
    usage = reply.calls[0]
    assert usage.input_tokens == 14 and usage.output_tokens == 7 and usage.latency_ms > 0
    assert usage.cost_usd == 0 and usage.price_unknown == (provider_class is OpenAIProvider)


@pytest.mark.parametrize("error,confidence", [(None, 0.71), ("MODEL_CONNECTION_FAILED", 1.0)])
async def test_router_escalation(monkeypatch, observation, error, confidence):
    monkeypatch.setenv("HANDIWORK_VLM", "auto")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "offline-fixture")
    router = Router()
    local = Reply({"confidence": confidence}, [Usage("local")], error)
    cloud = Reply({"confidence": 0.99}, [Usage("cloud")])
    router.providers = {
        "local": SimpleNamespace(call=AsyncMock(return_value=local)),
        "anthropic": SimpleNamespace(call=AsyncMock(return_value=cloud)),
    }
    req = request(observation)
    reply = await router.call(req)
    assert [c.model_used for c in reply.calls] == ["local", "cloud"]
    for context in ({"purpose": "heal"}, {"unseen_workflow": True}):
        req.context.update(context)
        await router.call(req)
    assert router.providers["local"].call.await_count == 1


async def test_mock_pure_noise_and_done(observation):
    mock = MockProvider()
    req = request(observation)
    req.context["arm"] = "arm_a_pure_vlm"
    a = await mock.call(req)
    b = await mock.call(req)
    assert a.data == b.data and a.data["ax_id"] is None and 0 < a.data["x"] < 1
    assert a.calls[0].input_tokens and a.calls[0].latency_ms >= 15
    req.context["steps_completed"] = 4
    assert (await mock.call(req)).data["done"]


async def test_mock_keywords_and_missing_target(observation):
    req = request(observation)
    mock = MockProvider()
    req.context.update(task_id="unscripted", intent="Export then Save")
    assert (await mock.call(req)).data["ax_id"] == 1
    req.context["steps_completed"] = 1
    assert (await mock.call(req)).data["ax_id"] == 3
    req.context.update(task_id="sandbox_exporter_export_csv", steps_completed=0)
    observation["ax_tree_json"]["nodes"] = []
    assert (await mock.call(req)).error == "MOCK_TARGET_MISSING"


async def test_provider_timeout(observation):
    provider = MockProvider()
    provider.timeout = 0.001
    assert (await provider.call(request(observation))).error == "MODEL_TIMEOUT"


async def test_anthropic_request_serializes_through_installed_sdk(observation, answer):
    def transport(req):
        body = json.loads(req.content)
        assert "fallbacks" not in body and "anthropic-beta" not in req.headers
        assert req.extensions["timeout"]["read"] == 15.0
        return httpx2.Response(
            200,
            json=dict(
                id="m",
                type="message",
                role="assistant",
                model="claude-sonnet-5-5",
                usage=dict(input_tokens=120, output_tokens=10),
                stop_reason="end_turn",
                content=[{"type": "text", "text": json.dumps(answer)}],
            ),
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(transport)) as http:
        sdk = anthropic.AsyncAnthropic(api_key="offline-fixture", max_retries=0, http_client=http)
        reply = await AnthropicProvider(sdk).call(request(observation))
    assert reply.data == answer
    assert reply.calls[0].model_used == "claude-sonnet-5-5"
    assert reply.calls[0].cost_usd == pytest.approx(0.00034)


async def test_invalid_model_and_absent_script(monkeypatch, observation, answer, tmp_path):
    client = Mock()
    client.with_options.return_value.beta.messages.create = AsyncMock(
        return_value=anthropic_result(answer | {"modifiers": ["cmd", "cmd"]})
    )
    assert (await AnthropicProvider(client).call(request(observation))).error == "INVALID_MODEL_ACTION"
    # Not done with nothing to do yet is a valid answer; the runner looks again.
    waiting = answer | {"done": False, "action": None}
    client.with_options.return_value.beta.messages.create = AsyncMock(return_value=anthropic_result(waiting))
    reply = await AnthropicProvider(client).call(request(observation))
    assert reply.error is None and reply.data["action"] is None
    monkeypatch.setenv("HANDIWORK_MOCK_SCRIPT", str(tmp_path / "missing.json"))
    assert (await Router().call(request(observation))).error == "INVALID_PROVIDER_CONFIGURATION"


async def test_scripted_scroll_distances(tmp_path, monkeypatch, observation):
    script = {
        "tasks": {
            "sandbox_exporter_export_csv": {
                "steps": [{"action": "scroll", "target": {"title": "Export"}, "dx": -28, "dy": 74}]
            }
        }
    }
    path = tmp_path / "scroll.json"
    path.write_text(json.dumps(script))
    monkeypatch.setenv("HANDIWORK_MOCK_SCRIPT", str(path))
    reply = await MockProvider().call(request(observation))
    assert (reply.data["dx"], reply.data["dy"]) == (-28, 74)


def test_refusal_fallback_only_for_fable(observation):
    from handiwork_core.vlm.anthropic import beta_request

    fable = beta_request(request(observation), "claude-fable-5-2")
    assert fable["betas"] == ["server-side-fallback-2026-07-01"] and fable["fallbacks"] == "default"
    for model in ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"):
        body = beta_request(request(observation), model)
        assert "fallbacks" not in body and "betas" not in body


def test_effort_comes_from_the_environment(monkeypatch, observation):
    from handiwork_core.vlm.anthropic import beta_request

    assert beta_request(request(observation), "claude-haiku-5-5")["output_config"]["effort"] == "medium"
    monkeypatch.setenv("HANDIWORK_ANTHROPIC_EFFORT", "low")
    assert beta_request(request(observation), "claude-haiku-5-5")["output_config"]["effort"] == "low"
