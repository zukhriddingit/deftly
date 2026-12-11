"""The model boundary. Context is private to the simulator; only renderings go on the wire."""

import asyncio
import json
import time
import tomllib
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from jsonschema import Draft202012Validator

from handiwork_core.contracts import CoreError
from handiwork_core.grounding.action_schema import ACTION

PRICES = tomllib.loads(Path(__file__).with_name("pricing.toml").read_text())["models"]


@dataclass
class Request:
    system: str
    prompt: str
    images: list[tuple[str, str]]
    schema: dict
    context: dict
    account: Callable[["Usage"], None] | None = None


@dataclass
class Usage:
    model_used: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0
    cost_usd: float = 0
    price_unknown: bool = False
    usage_known: bool = False


@dataclass
class Reply:
    data: dict | None
    calls: list[Usage] = field(default_factory=list)
    error: str | None = None


class Provider(ABC):
    name: str
    model: str
    timeout = 15.0
    free = False

    @abstractmethod
    async def complete(self, request: Request, model: str, usage: Usage) -> str:
        """Return JSON and populate usage even if the model refused."""

    async def call(self, request, override=None):
        model = override or self.model
        start = time.monotonic()
        usage = Usage(model)
        reply = Reply(None, [usage])
        try:
            async with asyncio.timeout(self.timeout):
                raw = await self.complete(request, model, usage)
            data = json.loads(raw)
            if not Draft202012Validator(request.schema).is_valid(data):
                raise CoreError("INVALID_MODEL_OUTPUT")
            # "Not done, no action" is a valid answer (the screen is still changing); callers
            # decide whether to look again.
            if request.schema is ACTION and len(set(data["modifiers"])) != len(data["modifiers"]):
                raise CoreError("INVALID_MODEL_ACTION")
            reply.data = data
        except TimeoutError:
            reply.error = "MODEL_TIMEOUT"
        except CoreError as exc:
            reply.error = str(exc)
        except (ValueError, KeyError, IndexError, AttributeError, TypeError):
            reply.error = "INVALID_MODEL_OUTPUT"
        finally:
            usage.latency_ms = (time.monotonic() - start) * 1000
            if not self.free:
                price = PRICES.get(usage.model_used)
                usage.price_unknown = price is None or not usage.usage_known
                if price:
                    usage.cost_usd = (usage.input_tokens * price[0] + usage.output_tokens * price[1]) / 1e6
            if request.account is not None:
                request.account(usage)
        return reply

    async def close(self):
        if client := getattr(self, "client", None):
            await client.close()
