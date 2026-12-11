import os

import openai

from handiwork_core.contracts import CoreError
from handiwork_core.vlm.provider import Provider


class OpenAIProvider(Provider):
    name = "openai"

    def __init__(self, client=None):
        self.client = client
        self.model = os.getenv("HANDIWORK_OPENAI_MODEL", "")

    def new_client(self):
        if not os.getenv("OPENAI_API_KEY"):
            raise CoreError("OPENAI_NOT_CONFIGURED")
        return openai.AsyncOpenAI(max_retries=0)

    async def complete(self, request, model, usage):
        if not model:
            raise CoreError(f"{self.name.upper()}_MODEL_NOT_CONFIGURED")
        if self.client is None:
            self.client = self.new_client()
        content = [
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}
            for mime, data in request.images
        ]
        content.append({"type": "text", "text": request.prompt})
        try:
            response = await self.client.with_options(timeout=self.timeout).chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": request.system},
                    {"role": "user", "content": content},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": "handiwork_response", "schema": request.schema, "strict": True},
                },
            )
        except openai.RateLimitError:
            raise CoreError("MODEL_RATE_LIMIT") from None
        except openai.APIStatusError as exc:
            raise CoreError(f"MODEL_HTTP_{exc.status_code}") from None
        except openai.APIConnectionError:
            raise CoreError("MODEL_CONNECTION_FAILED") from None
        if response.usage:
            usage.input_tokens = response.usage.prompt_tokens
            usage.usage_known = True
            usage.output_tokens = response.usage.completion_tokens
        usage.model_used = response.model or model
        message = response.choices[0].message
        if getattr(message, "refusal", None):
            raise CoreError("MODEL_REFUSAL")
        return message.content or ""
