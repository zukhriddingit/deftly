import os
import stat
from pathlib import Path

import pytest
from conftest import local_client
from test_harness_api import finished, start, until
from test_service import Daemon, receive, send

from handiwork_core import paths, settings
from handiwork_core.main import Service
from handiwork_core.memory.episodic_store import Store
from handiwork_core.observation import summary, tidy
from handiwork_core.vlm.anthropic import AnthropicProvider
from handiwork_core.vlm.provider import PRICES
from handiwork_core.vlm.router import Router


def test_private_database_and_token_on_first_start(monkeypatch, caplog):
    for key in ("HANDIWORK_API_TOKEN", "HANDIWORK_DB_PATH"):
        monkeypatch.delenv(key)
    db, token = paths.default_db(), paths.token_file()
    assert not db.exists() and not token.exists()
    with caplog.at_level("INFO", logger="uvicorn.error"):
        service = Service()
    service.store.db.close()
    assert paths.read_token() == service.token and len(service.token) == 43
    assert "token authentication enabled" in caplog.text and service.token not in caplog.text
    for path in (db, token):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_load_settings_order(monkeypatch):
    seen = []
    monkeypatch.setenv("HANDIWORK_PORT", "19001")

    def load(path, *, override):
        assert not override
        seen.append(path)
        os.environ.setdefault("HANDIWORK_PORT", "19002")
        os.environ.setdefault("HANDIWORK_VLM", "none" if path == paths.core_env_file() else "auto")

    monkeypatch.delenv("HANDIWORK_VLM")
    monkeypatch.setattr(settings, "load_dotenv", load)
    settings.load_settings()
    assert seen == [paths.core_env_file(), Path(settings.__file__).resolve().parents[2] / ".env"]
    assert os.environ["HANDIWORK_PORT"] == "19001" and os.environ["HANDIWORK_VLM"] == "none"


def test_configured_bind_address(monkeypatch):
    monkeypatch.setenv("HANDIWORK_HOST", "192.168.64.1")
    with local_client() as client:
        assert client.get("/health", headers={"Host": "192.168.64.1:18420"}).status_code == 200
        assert client.get("/health", headers={"Host": "192.168.64.2:18420"}).status_code == 403


def test_repeated_hello_and_space(client, observation):
    assert client.get("/health").json()["autopilot_allowed"] is None
    hello = dict(daemon_version="release", screens=[], ax_trusted=True, screen_capture_ok=True)
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        for allowed in (True, False):
            send(ws, "hello", hello | {"autopilot_allowed": allowed, "ax_trusted": allowed})
            ws.send_text("{}")
            assert receive(ws)["type"] == "error"  # the preceding hello has been handled
            status = client.get("/health").json()
            assert status["autopilot_allowed"] is allowed and status["ax_trusted"] is allowed
        run_id = start(client)
        plan = until(daemon, ws, "flight_path_preview")
        assert plan["payload"]["auto_confirm"] is False  # Autopilot is off on the Mac: do not ask for it
        assert client.get(f"/api/runs/{run_id}").json()["needs_space"]
        daemon.confirmation = "space"
        daemon.respond(ws, plan)
        daemon.pump(ws)
        assert finished(client, run_id)["ok"]
        assert all(s["risk_level"] != "destructive" for s in client.get("/api/skills").json()[0]["steps"])
    assert client.get("/health").json()["autopilot_allowed"] is None


def test_browser_skill_and_no_model_replay(client, observation):
    learned = "https://learned.example:8443"
    observation["page_origin"] = learned
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert daemon.run(client, ws)["compiled"]
        (skill,) = client.get("/api/skills").json()
        assert skill["page_origin"] == learned
        client.app.state.service.router.mode = "none"
        assert client.get("/health").status_code == 200
        for current in (learned, "https://other.example", None):
            observation["page_origin"] = current
            daemon.reset()
            daemon.confirmation = "space" if current != learned else "autopilot"
            result = daemon.run(client, ws, selector_signals=["ax"])
            assert result["ok"] and result["telemetry"]["vlm_calls"] == 0, (current, result.get("error"))
            plans = [m["payload"] for m in daemon.messages if m["type"] == "flight_path_preview"]
            assert plans
            for plan in plans:
                assert plan["auto_confirm"] == (current == learned)
                notice = f"Learned on {learned}; this page is {current or 'unknown'}"
                assert plan.get("notice") == (None if current == learned else notice)
        for confirmation in (None, "autopilot"):
            daemon.reset()
            daemon.confirmation = confirmation
            assert daemon.run(client, ws)["error"] == "CONFIRMATION_REQUIRED"
            assert daemon.stage == 0
        daemon.reset()
        daemon.drift = True
        result = daemon.run(client, ws, selector_signals=["ax"])
        assert result["error"] == "MODEL_NOT_CONFIGURED" and result["telemetry"]["vlm_calls"] == 0

    assert client.delete("/api/skills/" + skill["skill_id"]).status_code == 204
    assert client.get("/api/skills").json() == []
    assert client.delete("/api/memory").status_code == 204
    assert not any(client.get("/api/memory").json().values())


@pytest.mark.parametrize("bundle", ["com.example.Exporter", "org.mozilla.firefox"])
def test_skill_learned_without_a_site_waits_on_any_web_page(client, observation, bundle):
    # In a browser it waits everywhere: a page with no site may be an about:blank popup a
    # website filled. Another app's own page with no site is still its own.
    observation |= {"page_origin": None, "bundle_id": bundle}
    browser = bundle == "org.mozilla.firefox"
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert daemon.run(client, ws)["compiled"]
        assert "page_origin" not in client.get("/api/skills").json()[0]
        for current in ("https://anywhere.example", None):
            observation["page_origin"] = current
            daemon.reset()
            held = bool(current) or browser
            daemon.confirmation = "space" if held else "autopilot"
            assert daemon.run(client, ws, selector_signals=["ax"])["ok"]
            plans = [m["payload"] for m in daemon.messages if m["type"] == "flight_path_preview"]
            assert plans
            for plan in plans:
                assert plan["auto_confirm"] == (not held)
                expected = (
                    f"Learned without a known site; this page is {current}"
                    if current
                    else "Learned without a known site; this browser page has none"
                )
                assert plan.get("notice") == (expected if held else None)



def test_browsers_and_their_web_apps_count_as_browsers():
    from handiwork_core.observation import web_browser

    for bundle in ("com.google.Chrome", "com.google.Chrome.app.kjgfgldnnfoeklkmfkjfagphfepbbdan",
                   "com.microsoft.edgemac.app.abc", "com.apple.Safari.WebApp.1A2B", "org.mozilla.firefox"):
        assert web_browser(bundle), bundle
    for bundle in ("com.microsoft.VSCode", "com.apple.mail", "com.google.Chromeish", "", None):
        assert not web_browser(bundle), bundle


def test_a_skill_learned_on_a_browser_page_runs_only_there(client, observation):
    observation |= {"page_origin": "about:preferences", "bundle_id": "org.mozilla.firefox"}
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert daemon.run(client, ws)["compiled"]
        assert client.get("/api/skills").json()[0]["page_origin"] == "about:preferences"
        for current, held in (("about:preferences", False), ("about:config", True), (None, True)):
            observation["page_origin"] = current
            daemon.reset()
            daemon.confirmation = "space" if held else "autopilot"
            assert daemon.run(client, ws, selector_signals=["ax"])["ok"]
            plans = [m["payload"] for m in daemon.messages if m["type"] == "flight_path_preview"]
            assert plans and all(plan["auto_confirm"] == (not held) for plan in plans)


@pytest.mark.parametrize(
    ("held_for", "destructive"), [("sensitive_app", False), ("destructive", True), (None, True)]
)
def test_only_a_destructive_hold_marks_the_step_destructive(client, observation, held_for, destructive):
    daemon = Daemon(observation)
    daemon.confirmation, daemon.held_for = "space", held_for
    with client.websocket_connect("/ws") as ws:
        assert daemon.run(client, ws)["ok"]
    steps = client.get("/api/skills").json()[0]["steps"]
    assert any(s["risk_level"] == "destructive" for s in steps) == destructive


def test_saved_recording_takes_the_site_of_its_clicks():
    import json

    fixtures = Path(__file__).resolve().parents[2] / "shared/schemas/fixtures/ipc_examples.json"
    examples = json.loads(fixtures.read_text())
    (action,) = [
        e["envelope"]["payload"]
        for e in examples
        if e["envelope"]["type"] == "recorded_action" and e["envelope"]["payload"].get("page_origin")
    ]
    service = Service()

    start_site = (action["bundle_id"], "https://start.example")
    bare = {k: v for k, v in action.items() if k != "page_origin"}
    cases = [
        ("Clicked site", action, start_site, action["page_origin"]),
        ("Start site", bare, start_site, "https://start.example"),
        ("No site", bare, ("com.other.app", "https://start.example"), None),
        ("Two sites", [action, action | {"seq": 1, "page_origin": "https://b.example"}], start_site, None),
        # A click on a page with no site (an about:blank popup) never falls back to the start site.
        ("Siteless page", action | {"page_origin": None}, start_site, None),
        ("Site and blank", [action, action | {"seq": 1, "page_origin": None}], start_site, None),
        # A website wins over the browser's own pages on the way to it; browser pages alone count.
        ("New tab first", [action | {"page_origin": "chrome://newtab"}, action | {"seq": 1}], start_site,
         action["page_origin"]),
        ("Settings", action | {"page_origin": "chrome://settings"}, start_site, "chrome://settings"),
        ("Two browser pages", [action | {"page_origin": "chrome://settings"},
                               action | {"seq": 1, "page_origin": "chrome://extensions"}], start_site, None),
    ]
    for name, record, site, expected in cases:
        records = {r["seq"]: r for r in record} if isinstance(record, list) else {0: record}
        saved = service.save_recording(name, records, site)
        (skill,) = [s for s in service.store.skills() if s["skill_id"] == saved["skill_id"]]
        assert skill.get("page_origin") == expected, name
    service.store.db.close()


@pytest.mark.parametrize("mode", ["none", "auto"])
async def test_model_not_configured(monkeypatch, mode):
    monkeypatch.setenv("HANDIWORK_VLM", mode)
    monkeypatch.delenv("LOCAL_VLM_URL", raising=False)
    if mode == "none":
        monkeypatch.setenv("LOCAL_VLM_URL", "http://localhost:8080/v1")
    router = Router()
    reply = await router.call(None)
    assert reply.error == "MODEL_NOT_CONFIGURED" and not router.providers and not reply.calls


def test_health_no_model(monkeypatch):
    monkeypatch.setenv("HANDIWORK_VLM", "none")
    with local_client() as client:
        health = client.get("/health").json()
        assert health["provider"] == "none" and health["model"] is None


def test_default_model_has_pricing(monkeypatch):
    monkeypatch.delenv("HANDIWORK_ANTHROPIC_MODEL", raising=False)
    model = AnthropicProvider().model
    assert model == "claude-haiku-5-5" and PRICES[model] == [0.10, 0.50]


def test_observe_tidy_strings(observation):
    dirty = "A\u202e  \tB\u200b"
    observation.update(app_name=dirty, window_title=dirty)
    node = observation["ax_tree_json"]["nodes"][1]
    node.update(title=dirty, description=dirty, identifier=dirty)
    result = summary(observation)
    assert result["window_title"] == result["app_name"] == tidy(dirty)
    assert next(n for n in result["interactive_sample"] if n["role"] == node["role"]) == {
        "role": node["role"],
        "title": "A B",
        "description": "A B",
        "identifier": "A B",
    }


def test_episode_cap_covers_existing_data_and_search(tmp_path):
    file = tmp_path / "history.db"
    store = Store(file)
    for i in range(502):
        store.episode(str(i % 2), "", f"item{i}", "", "")
    assert [r[0] for r in store.db.execute("SELECT id FROM episodes ORDER BY id")] == list(range(3, 503))
    assert store.db.execute("SELECT count(*) FROM episode_search").fetchone()[0] == 500
    with store.db:
        store.db.execute("INSERT INTO episodes(id, ts) VALUES (503, 0)")
    store.db.close()
    reopened = Store(file)
    assert reopened.db.execute("SELECT count(*) FROM episodes WHERE id=503").fetchone()[0] == 0
    reopened.db.close()
