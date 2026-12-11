import os

from handiwork_core.timeouts import Timeouts
from handiwork_core.vlm.anthropic import AnthropicProvider
from handiwork_core.vlm.local import LocalProvider
from handiwork_core.vlm.mock import MockProvider
from handiwork_core.vlm.openai import OpenAIProvider
from handiwork_core.vlm.provider import Reply


class Router:
    def __init__(self, timeouts=None):
        self.timeouts = timeouts or Timeouts.from_env()
        self.mode = os.getenv("HANDIWORK_VLM", "auto")
        self.providers = {}

    def provider(self, name):
        if name not in self.providers:
            classes = {
                "anthropic": AnthropicProvider,
                "openai": OpenAIProvider,
                "local": LocalProvider,
                "mock": MockProvider,
            }
            provider = classes[name]()
            provider.timeout = self.timeouts.local if name == "local" else self.timeouts.cloud
            self.providers[name] = provider
        return self.providers[name]

    async def call(self, request, model=None):
        if self.mode == "none":
            return Reply(None, error="MODEL_NOT_CONFIGURED")
        if self.mode != "auto":
            if self.mode not in {"mock", "local", "anthropic", "openai"}:
                return Reply(None, error="UNKNOWN_PROVIDER")
            try:
                provider = self.provider(self.mode)
            except (OSError, ValueError):
                return Reply(None, error="INVALID_PROVIDER_CONFIGURATION")
            return await provider.call(request, model)
        cloud = next((name for name in ("anthropic", "openai") if os.getenv(name.upper() + "_API_KEY")), None)
        if not cloud and not os.getenv("LOCAL_VLM_URL"):
            return Reply(None, error="MODEL_NOT_CONFIGURED")
        ctx = request.context
        if cloud and (ctx["purpose"] in {"heal", "reveal"} or ctx.get("unseen_workflow")):
            return await self.provider(cloud).call(request, model)
        local = await self.provider("local").call(request, model)
        if cloud and (local.error or local.data.get("confidence", 1) < 0.72):
            reply = await self.provider(cloud).call(request, model)
            reply.calls = local.calls + reply.calls
            return reply
        return local

    async def close(self):
        for provider in self.providers.values():
            await provider.close()
