"""HANDIWORK_MEMORY=off must stop both recall and learning, so benchmark runs cannot inform each other."""

from handiwork_core.runner import memory_enabled


def test_memory_is_on_by_default(monkeypatch):
    monkeypatch.delenv("HANDIWORK_MEMORY", raising=False)
    assert memory_enabled()


def test_memory_can_be_switched_off(monkeypatch):
    for value in ("off", "OFF", "0", "false", " no "):
        monkeypatch.setenv("HANDIWORK_MEMORY", value)
        assert not memory_enabled()
    monkeypatch.setenv("HANDIWORK_MEMORY", "on")
    assert memory_enabled()
