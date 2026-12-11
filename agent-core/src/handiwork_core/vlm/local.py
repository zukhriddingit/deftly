import os

from openai import AsyncOpenAI

from handiwork_core.vlm.openai import OpenAIProvider


class LocalProvider(OpenAIProvider):
    name = "local"
    timeout = 8.0
    free = True

    def __init__(self, client=None):
        super().__init__(client)
        self.model = os.getenv("HANDIWORK_LOCAL_MODEL", "")

    def new_client(self):
        return AsyncOpenAI(
            base_url=os.getenv("LOCAL_VLM_URL") or "http://127.0.0.1:8080/v1", api_key="local", max_retries=0
        )
