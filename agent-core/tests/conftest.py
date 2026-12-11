import base64
import io
import json
import os
import secrets
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from handiwork_core.contracts import SCHEMAS
from handiwork_core.main import create_app

FX = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Offline test attempted a network connection")

    # AnyIO uses a local socketpair for its internal event-loop wakeup.
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "bind", forbidden)
    monkeypatch.setenv("HANDIWORK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("HANDIWORK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HANDIWORK_API_TOKEN", secrets.token_urlsafe(32))
    monkeypatch.setenv("HANDIWORK_PORT", "18420")
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("HANDIWORK_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("HANDIWORK_VLM", "mock")
    monkeypatch.setenv("HANDIWORK_MOCK_SCRIPT", str(SCHEMAS / "fixtures/mock_script_example.json"))
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    # A replay rereads a late tree for up to a second. Tests keep exactly one reread.
    monkeypatch.setattr("handiwork_core.compiler.skill_executor.SELECTOR_WAIT_S", 0.05)
    monkeypatch.setattr("handiwork_core.compiler.skill_executor.DIALOG_WAIT_S", 0.05)
    monkeypatch.setattr("handiwork_core.compiler.skill_executor.FOCUS_WAIT_S", 0.05)
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 0.05)
    monkeypatch.setattr("handiwork_core.compiler.skill_executor.TYPED_RESULT_WAIT_S", 0.05)


@pytest.fixture
def observation():
    obs = json.loads((FX / "window.json").read_text())
    obs["window_b64"] = base64.b64encode((FX / "window.png").read_bytes()).decode()
    with Image.open(FX / "window.png") as image:
        crop = image.crop((130 - 256, 92 - 256, 130 + 256, 92 + 256))
    draw = ImageDraw.Draw(crop)
    draw.line((249, 256, 263, 256), fill="red")
    draw.line((256, 249, 256, 263), fill="red")
    output = io.BytesIO()
    crop.save(output, format="PNG")
    obs["crop_b64"] = base64.b64encode(output.getvalue()).decode()
    obs["crop_frame"] = dict(x=-543, y=-47, w=256, h=256)
    return obs


@pytest.fixture
def answer():
    return json.loads((FX / "model_action.json").read_text())


def client_headers():
    return {"Host": "127.0.0.1:18420", "x-handiwork-token": os.environ["HANDIWORK_API_TOKEN"]}


def local_client():
    return TestClient(create_app(), base_url="http://127.0.0.1:18420", headers=client_headers())


@pytest.fixture
def client():
    with local_client() as client:
        yield client


@pytest.fixture
def bench_client(monkeypatch):
    """A core on a dedicated benchmark database, where reset and delete routes are allowed."""
    monkeypatch.setenv("HANDIWORK_BENCHMARK_DB", "1")
    with local_client() as client:
        yield client
