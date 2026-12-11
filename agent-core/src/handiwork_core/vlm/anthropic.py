import os

import anthropic

from handiwork_core.contracts import CoreError
from handiwork_core.vlm.provider import Provider


def beta_request(request, model):
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
        for mime, data in request.images
    ]
    content.append({"type": "text", "text": request.prompt})
    body = dict(
        model=model,
        max_tokens=16000,
        system=request.system,
        messages=[{"role": "user", "content": content}],
        output_config={
            "effort": os.getenv("HANDIWORK_ANTHROPIC_EFFORT") or "medium",
            "format": {"type": "json_schema", "schema": request.schema},
        },
    )
    # Server-side refusal fallback is documented for the Fable line; Haiku 5.5 has none,
    # so other models are called without it.
    if model.startswith("claude-fable"):
        body |= dict(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    return body


class AnthropicProvider(Provider):
    name = "anthropic"

    def __init__(self, client=None):
        self.client = client
        self.model = os.getenv("HANDIWORK_ANTHROPIC_MODEL") or "claude-haiku-5-5"

    async def complete(self, request, model, usage):
        if self.client is None:
            if not os.getenv("ANTHROPIC_API_KEY"):
                raise CoreError("ANTHROPIC_NOT_CONFIGURED")
            self.client = anthropic.AsyncAnthropic(max_retries=0)
        try:
            response = await self.client.with_options(timeout=self.timeout).beta.messages.create(
                **beta_request(request, model)
            )
        except anthropic.RateLimitError:
            raise CoreError("MODEL_RATE_LIMIT") from None
        except anthropic.APIStatusError as exc:
            raise CoreError(f"MODEL_HTTP_{exc.status_code}") from None
        except anthropic.APIConnectionError:
            raise CoreError("MODEL_CONNECTION_FAILED") from None
        usage.input_tokens = response.usage.input_tokens
        usage.usage_known = True
        usage.output_tokens = response.usage.output_tokens
        usage.model_used = response.model
        if response.stop_reason == "refusal":
            raise CoreError("MODEL_REFUSAL")
        return next((b.text for b in response.content if b.type == "text"), "")
