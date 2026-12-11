import json

from handiwork_core.contracts import SCHEMAS
from handiwork_core.memory.episodic_store import Store


async def test_fts_scope_persistence_and_confidence(tmp_path):
    path = tmp_path / "nested" / "db"
    store = Store(path)
    skill = json.loads((SCHEMAS / "fixtures/skill_example.json").read_text())
    app = skill["bundle_id"]
    store.save(skill, "export", {"defaults": {"filename": "report"}})
    store.episode("foreign", "Elsewhere", "export", "wrong app", "unrelated")
    store.episode(app, "Report", "export csv", "slow the first time", "Export complete")
    for _ in range(2):
        await store.learn(
            app, "export", "export csv", [dict(label="Save", action="click", ok=True)], corrected=True
        )
    store.db.close()
    reopened = Store(path)
    try:
        result = reopened.match(app, "export csv", "Report")
        assert result[0] == skill and result[1]["defaults"]["filename"] == "report"
        assert reopened.match("foreign", "export csv") is None
        assert reopened.match(app, "an unrelated task") is None
        memory = reopened.recall(app, "export csv")
        assert len(memory) == 2 and "unrelated" not in str(memory)
        assert reopened.memory()["user_habits"][0]["confidence"] > 0.6
        assert reopened.lookup(app, "export") == result
    finally:
        reopened.db.close()


def test_lifetime_replay_savings_include_older_runs(tmp_path):
    from handiwork_core.runner import COMPILED, HYBRID

    store = Store(tmp_path / "db")

    def log(arm, calls, tokens, ms, ok=True):
        store.log_run(
            dict(
                arm=arm,
                task_id="task",
                skill_id="skill",
                compiled=False,
                ok=ok,
                telemetry=dict(input_tokens=tokens, output_tokens=0, total_latency_ms=ms, vlm_calls=calls),
            ),
            "app",
        )

    try:
        log(HYBRID, 5, 100, 250)
        for _ in range(30):
            log(COMPILED, 0, 0, 50)
        log(HYBRID, 4, 80, 200)
        log(COMPILED, 1, 10, 100)
        log(COMPILED, 1, 10, 100, False)
        assert len(store.recent()) == 25
        assert store.replay_savings() == dict(calls_avoided=153, tokens_saved=3070, ms_saved=6100)
    finally:
        store.db.close()
