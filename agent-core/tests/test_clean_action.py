from handiwork_core.runner import clean_action


def test_typing_answer_loses_a_stray_key():
    a = {"action": "type", "text": "q3_report", "key": "Enter", "modifiers": ["cmd"], "dx": 3, "dy": 1}
    out = clean_action(a)
    assert out["text"] == "q3_report" and out["key"] is None and out["modifiers"] == []
    assert out["dx"] is None and out["dy"] is None


def test_hotkey_keeps_its_key_and_click_loses_text():
    assert (
        clean_action({"action": "hotkey", "key": "return", "modifiers": ["cmd"], "text": "x"})["key"]
        == "return"
    )
    assert clean_action({"action": "click", "text": "Export", "key": "Enter"}) == {
        "action": "click",
        "text": None,
        "key": None,
        "modifiers": [],
        "dx": None,
        "dy": None,
    }


def test_done_and_empty_answers_pass_through():
    assert clean_action(None) is None
    assert clean_action({"done": True, "action": None})["key"] is None
