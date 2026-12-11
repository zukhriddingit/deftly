from handiwork_core.grounding.hybrid_grounder import least_sharing


def button(title, x):
    return {"role": "AXButton", "title": title, "frame": {"x": x, "y": 10, "w": 80, "h": 20}}


def obs(*titles):
    return {"ax_tree_json": {"nodes": [button(t, i * 100) for i, t in enumerate(titles)]}}


def click(ax_id, label):
    return {"action": "click", "ax_id": ax_id, "label": label, "dismiss": False}


def test_accept_all_is_swapped_for_the_least_sharing_option():
    screen = obs("Export", "Accept all", "Reject non-essential")
    out = least_sharing(click(2, "Accept all"), screen)
    assert out["ax_id"] == 3 and out["label"] == "Reject non-essential" and out["dismiss"] is True


def test_only_necessary_and_not_now_count_as_least_sharing():
    assert least_sharing(click(1, "Allow all"), obs("Allow all", "Only necessary"))["ax_id"] == 2
    alert = obs("Allow", "Not now")
    alert["ax_tree_json"]["nodes"].append(
        {"role": "AXStaticText", "value": "\u201cMaps\u201d would like to send you notifications."}
    )
    assert least_sharing(click(1, "Allow"), alert)["ax_id"] == 2


def test_other_clicks_and_screens_without_a_choice_are_untouched():
    screen = obs("Export", "Accept all", "Reject non-essential")
    choice = click(1, "Export")
    assert least_sharing(choice, screen) is choice
    lone = click(1, "Accept all")
    assert least_sharing(lone, obs("Accept all")) is lone
    typing = {"action": "type", "ax_id": None, "text": "x"}
    assert least_sharing(typing, screen) is typing


def test_empty_is_destructive_only_when_it_empties_something():
    from handiwork_core.grounding.hybrid_grounder import DESTRUCTIVE

    for label in ("Empty Trash", "empty the bin", "Empty Cache", "Trash"):
        assert DESTRUCTIVE.search(label), label
    for label in ("empty area of Finder window", "Empty area of Finder content", "an empty field"):
        assert not DESTRUCTIVE.search(label), label


def tree(*items):
    """Nodes with parent links: (idx, parent, role, title)."""
    out = []
    for idx, parent, role, title in items:
        node = {"role": role, "title": title, "idx": idx, "parent": parent}
        if role == "AXButton":
            node["frame"] = {"x": idx * 100, "y": 10, "w": 80, "h": 20}
        out.append(node)
    return {"ax_tree_json": {"nodes": out}}


def test_accepting_an_invitation_is_not_a_consent_choice():
    """Finding 10: Accept invitation beside Decline invitation is the user's task, not a cookie
    banner. The guard used to switch the click to Decline invitation."""
    flat = obs("Accept invitation", "Decline invitation")
    choice = click(1, "Accept invitation")
    assert least_sharing(choice, flat) is choice
    screen = tree(
        (0, None, "AXWindow", "Calendar"),
        (1, 0, "AXStaticText", "Privacy Policy"),  # elsewhere on the page
        (2, 0, "AXGroup", "Team lunch"),
        (3, 2, "AXStaticText", "Location: Room 4"),
        (4, 2, "AXButton", "Accept invitation"),
        (5, 2, "AXButton", "Decline invitation"),
    )
    choice = click(1, "Accept invitation")
    assert least_sharing(choice, screen) is choice


def test_cookie_banner_in_a_page_is_still_guarded():
    screen = tree(
        (0, None, "AXWindow", "Shop"),
        (1, 0, "AXButton", "Accept invitation"),
        (2, 0, "AXGroup", "Cookie preferences"),
        (3, 2, "AXButton", "Accept"),
        (4, 2, "AXButton", "Decline"),
    )
    out = least_sharing(click(2, "Accept"), screen)
    assert out["label"] == "Decline" and out["dismiss"] is True
