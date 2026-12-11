"""Shared execution path for REST trials and interactive Act invocations."""

import asyncio
import hashlib
import json
import os
import re
import time
from dataclasses import replace
from uuid import uuid4

from handiwork_core.compiler.skill_compiler import (
    CLICK_ACTIONS,
    LINE_BREAKS,
    POINTER_CONTROLS,
    TEXT_INPUTS,
    TOGGLES,
    Trace,
    ancestor_ids,
    bind_parameters,
    compile_trace,
    compress,
    contains,
    coordinate_control,
    field_ancestry,
    field_boundary,
    field_owner_names,
    in_web_area,
    inside,
    learned_pointer,
    named_by_identifier,
    owner_state,
    reads,
    screen_state,
    search_field_context,
    selector_for,
    single_line_holds,
    text_offset,
    toggle_state,
    typing_recipient,
    whole_field_selector,
)
from handiwork_core.compiler.skill_executor import (
    FieldValueMismatch,
    MissingPostcondition,
    SkillExecutor,
    ToggleStateMismatch,
    dialogs,
    match_ax,
    pixels_changed,
    reads_label,
    same_element,
    unchanged,
)
from handiwork_core.contracts import CoreError, RunResult
from handiwork_core.grounding.hybrid_grounder import (
    DELETE_KEYS,
    INTERACTIVE,
    KEY_FIELDS,
    POINTER,
    Target,
    ancestors,
    canonical_key,
    center,
    consent_choice,
    element_at,
    keyboard_field,
    label_text,
    least_sharing,
    menu_scroll_target,
    model_target,
    move_for,
    nodes,
    picks_accept,
    presses_return,
    table,
    types_return,
    visible_nodes,
)
from handiwork_core.grounding.prompting import render_request
from handiwork_core.mood import element_names
from handiwork_core.observation import WEB_APPS, named, normalized, sparse, web_browser


def dump_name(run_id, index):
    """A file name inside the dump folder for any run id: path parts never leave the folder."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", run_id).lstrip(".")
    if safe != run_id:
        safe = f"{safe}-{hashlib.sha1(run_id.encode()).hexdigest()[:8]}"
    return f"{safe}-{index:02d}.json"


def dump_model_call(run, request, purpose, failing, reply):
    """Save one model call, with its full observation, under HANDIWORK_OBS_DUMP_DIR if set.

    The dumps are the raw material for an offline grounding eval: the same screen can be shown
    to a different model or prompt later without touching the mouse. They contain screenshots,
    so the folder must stay out of the repository.
    """
    folder = os.getenv("HANDIWORK_OBS_DUMP_DIR")
    if not folder:
        return
    try:
        os.makedirs(folder, exist_ok=True)
        index = run.usage["vlm_calls"]
        path = os.path.join(folder, dump_name(run.result["run_id"], index))
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "run_id": run.result["run_id"],
                    "options": {k: run.options.get(k) for k in ("arm", "task_id", "prompt", "parameters")},
                    "purpose": purpose,
                    "steps_completed": run.progress,
                    "history": run.history,
                    "failing_step": failing,
                    "observation": run.obs,
                    "system": request.system,
                    "prompt": request.prompt,
                    "answer": reply.data,
                    "error": reply.error,
                },
                fh,
            )
    except OSError:
        pass


MAX_TIMEOUT_RETRIES = 2
PURE = "arm_a_pure_vlm"
HYBRID = "arm_b_hybrid_ax_vlm"
COMPILED = "arm_c_compiled_self_heal"
LOOKED_AGAIN = "looked again a moment later: the screen shown now is current"
NOTHING_CHANGED = (
    "looked again: the screen is the same as before waiting, so waiting longer is unlikely to show "
    "more. It may not show the last action's result at all: decide from what is on screen"
)
STILL_DONE = "the model said done right after the screen stayed the same while it waited."
WAITED = (
    "since then the model has asked three times in a row to wait instead of acting or finishing, "
    "so judge whether the goal is already achieved."
)
SCROLL_WITHOUT_DISTANCE = "scroll not sent: a scroll needs a nonzero dy (or dx)"
ASK_AGAIN = {"INVALID_MODEL_POINT", "INVALID_MODEL_SCROLL", "INVALID_MODEL_TYPE", "INVALID_MODEL_HOTKEY"}
TYPE_WITHOUT_TEXT = (
    "type not sent: a type needs the text to type. To press a key or a key combination (in a "
    "shortcut field too), answer hotkey with key and modifiers"
)
LEAVES_APP_NOTE = (
    "hotkey not sent: on a Mac {combo} {what} the app this task is in. Use the app's own menu for "
    "the command you meant (in an editor, Replace is in the Edit menu; Quit is in the app's menu)"
)
KEY_INTO_FIELD_NOTE = (
    "hotkey not sent: {field} has keyboard focus, so {key} would be typed into it instead of reaching "
    "the app's shortcut. To use the shortcut, first move focus out of the field (click what the "
    "command acts on), or choose the command from the app's menu"
)
POSTCONDITION_WAIT_S = 1.5  # seconds a replayed step waits for its postcondition text
VALUE_CAP = 200  # the daemon sends at most this many characters of a field's value
# The daemon shows an autopilot plan for 0.4 s (ConfirmationPolicy.autopilotDelay). A plan still on
# screen after this long is held for Space: the daemon found something destructive under a step
# that the core rated safe, and says so to no one (agent-core/SCHEMA_REQUESTS.md).
AUTOPILOT_HELD_S = 2.0
APP_WAIT_S = 2.0  # how long a run waits for its declared app to be frontmost
IMAGE_RETRIES = 3  # arm A looks again this many times when the window image came back empty
IMAGE_RETRY_S = 0.4


def field_holds(value, text):
    """Whether a field's observed value is the whole typed text. The daemon truncates long values
    to their first 200 characters, so a full-length prefix of the text counts as the text."""
    if value == text:
        return True
    # A line break at the end was a Return press, which a single-line field does not keep.
    if single_line_holds(value, text):
        return True
    return isinstance(value, str) and len(value) >= VALUE_CAP and text.startswith(value)


def focused_input(obs):
    return next((n for n in nodes(obs) if n.get("focused") and n["role"] in TEXT_INPUTS), None)


def origin(node):
    frame = node.get("frame") or {}
    return frame.get("x"), frame.get("y")


def element_key(obs, node):
    """Where `node` was in `obs`: its stable ancestor identifiers, its origin and its width. Not its
    size as such: Chrome's search box narrowed from 652 to 624 points once it held text, for its
    clear button (chrome-focus-42g); see `kept_place`."""
    frame = node.get("frame") or {}
    return {
        "ancestry": ancestor_ids(node, obs),
        "origin": origin(node),
        "width": frame.get("w"),
        "height": frame.get("h"),
    }


PLACE_TOLERANCE = 0.5  # points: a centre or right edge this close is the same place


def kept_place(node, key):
    """`node` sits where the keyed element sat: the same top, and the same left edge, centre or right
    edge. A field that grows or shrinks with its text keeps one of them: Chrome's search box its left
    edge (chrome-focus-42g), Finder's rename field its centre under the icon (fix47-check-2:
    "untitled folder" at x 414, 82 wide, became "handiwork_reports" at x 405, 100 wide, and the
    replay's readback, which wanted the same origin, failed it with POSTCONDITION_FAILED)."""
    x, y = origin(node)
    x0, y0 = key["origin"]
    if x is None or y is None or y != y0:
        return False
    frame = node.get("frame") or {}
    # Sideways only, whichever edge it kept: the same height, as the daemon's `grewInPlace` (Codex:
    # a replacement that was also taller shared the centre; round 25, or the left edge).
    if frame.get("h") is None or frame.get("h") != key.get("height"):
        return False
    if x == x0:
        return True
    w, w0 = frame.get("w"), key.get("width")
    if w is None or w0 is None:
        return False
    return abs((x + w / 2) - (x0 + w0 / 2)) <= PLACE_TOLERANCE or abs((x + w) - (x0 + w0)) <= PLACE_TOLERANCE


def the_element(obs, node, key):
    """The one element in `obs` that is `node` (`same_element`) under the same stable ancestors at
    the same place (`kept_place`), or None.

    Nothing looser: a Billing editor holding the text after Shipping's went away, a twin row, or a
    replacement editor at the same place or under the same ancestors cannot be told from the field
    itself moving (Codex, eleventh to fourteenth rounds). A field that moves or is re-rendered
    under renamed wrappers while the keys arrive fails the check instead."""
    if node is None:
        return None
    same = [
        n
        for n in nodes(obs)
        if same_element(n, node)
        and kept_place(n, key)
        and bool(n.get("focus_added")) == bool(node.get("focus_added"))  # Codex, round 26
        and ancestor_ids(n, obs) == key["ancestry"]
    ]
    return same[0] if len(same) == 1 else None


WINDOW_KEYS = ("bundle_id", "window_title", "window_frame", "window_number")


def window_of(obs):
    """The app and window `obs` shows. Its frame is the tree's own, as the field waits compare it
    (`skill_executor.window_scope`; Codex, round 28: a write read back from a look without a
    screenshot failed against one taken with it)."""
    from handiwork_core.compiler.skill_compiler import window_scope

    return window_scope(obs, WINDOW_KEYS)


BEHIND_READS = 3  # tree reads before a click by its point that the model's look does not name
BEHIND_STEP_S = 0.3
HOLDS_PER_STEP = 2  # clicks held at one step for a look again; a third look behind ends the run
LISTED_AGAIN = (
    "click not sent: the list of controls was behind the screenshot and has been read again; choose "
    "from the controls listed now"
)
HELD_DONE = (
    "the model said done right after its click was held back (the list of controls was behind the "
    "screenshot), so nothing was carried out since."
)


FIELD_WORDS = {"field", "text", "box", "input", "area", "the", "a", "an", "in", "into", "of", "on", "to"}


def field_words(text):
    """The words of a field's name, value or label, short ones and ordinals kept ("First", "2")."""
    return set(re.findall(r"\w+", (text or "").casefold())) - FIELD_WORDS


def trusted_control(answer, node):
    """The control under a click by its point is the one the step means: its own name reads the
    step's label, or it is a text input whose name or text shares a word with the label (the word
    a click into it lands on). Not an unnamed control, and not any text field (Codex)."""
    if node is None or node["role"] not in POINTER_CONTROLS:
        return False
    name, label = node.get("title") or node.get("description"), answer.get("label")
    if node["role"] in TEXT_INPUTS:
        # Every word of the label that says which field (not "field" or "text") is in its name or
        # its text: "Billing address field" is not the Shipping address field, nor "First address"
        # the Second (Codex).
        words = field_words(label)
        return bool(words) and words <= field_words(name) | field_words(str(node.get("value") or ""))
    return bool(name and label and reads(label, name))


def controls_at(obs, x, y):
    """What a click at (x, y) could act on: the numbered controls there, and any toggle (Settings'
    switches are not numbered; Codex), by what they are. Not by frame: a control that shifts a
    point and still covers the point is the same click."""
    toggles = [n for n in visible_nodes(obs) if n["role"] in TOGGLES]
    return {
        (n["role"], n.get("subrole"), n.get("title"), n.get("description"), n.get("identifier"))
        for n in [*table(obs).values(), *toggles]
        if inside(n.get("frame"), x, y)
    }


def point_state(obs, x, y):
    """What a click at (x, y) meets on `obs`: the controls there, and the one it hits."""
    hit = element_at(obs, x, y)
    key = hit and (
        hit["role"],
        hit.get("subrole"),
        hit.get("title"),
        hit.get("description"),
        hit.get("identifier"),
    )
    return controls_at(obs, x, y), key


def consent_key(answer, chosen, obs):
    """What the consent rule clicks on `obs` for the accept-style control `chosen` (found by what
    it is and where it starts, so a twin in another row is not it; Codex): the refusal it picks,
    "accept" when there is none, or None when the control is not there."""
    same = [i for i, n in table(obs).items() if same_element(n, chosen) and origin(n) == origin(chosen)]
    if len(same) != 1:
        return None
    probe = answer | {"action": "click", "ax_id": same[0], "x": None, "y": None}
    guarded = least_sharing(probe, obs)
    if guarded is probe:
        return "accept"
    refusal = table(obs)[guarded["ax_id"]]
    return refusal["role"], refusal.get("title"), refusal.get("description"), origin(refusal)


def learn_pointer(context, key, step, entry, following=None):
    """Record what a replay of the pointer step `key` holds to: the learned target
    (`learned_pointer`) and, for a click by point with no control, whether it was on the label's
    own text, which replays then find at the point (`read_labels`; Codex, rounds 29 and 30).
    Returns the target record."""
    pointer = learned_pointer(entry, step.get("ax_selector"), following)
    context.setdefault("pointer_targets", {})[key] = pointer
    at = entry.target
    if not (step.get("ax_selector") or {}).get("role") and at.x is not None:
        # Either way: a repair of a click learned elsewhere may take a text area bearing the label
        # under a caption that reads it (Codex, round 30).
        on_label = bool(reads_label(entry.observation, at.x, at.y, step.get("label")))
        context.setdefault("read_labels", {})[key] = on_label
    return pointer


def learn_typing(context, key, entry):
    """Record what a replay of the typing step `key` holds to. A whole-field edit (`whole_fields`),
    with its field's owners, named and identified (Codex, rounds 29 and 30), and how a late focus
    may be waited for (`named_fields`, `search_fields`). Else, when another field showed the text,
    the one that had the focus (`typing_fields`, `typing_recipient`; Codex, round 30). A look after
    the typing of another window says nothing about the field that took the keys (Codex,
    fifteenth round)."""
    if (field := whole_field_selector(entry)) and window_of(entry.after) == window_of(entry.observation):
        context.setdefault("whole_fields", {})[key] = field
        if took := match_ax(field, entry.after):
            context.setdefault("field_owners", {})[key] = field_owner_names(took, entry.after)
            context.setdefault("field_ancestry", {})[key] = field_ancestry(took, entry.after)
            context.setdefault("field_boundary", {})[key] = field_boundary(took, entry.after)
        named = named_by_identifier(field, entry.observation, entry.after)
        if named is not None:
            context.setdefault("named_fields", {})[key] = named
        elif (searched := search_field_context(field, entry.observation, entry.after)) is not None:
            context.setdefault("search_fields", {})[key] = searched
    elif recipient := typing_recipient(entry):
        context.setdefault("typing_fields", {})[key] = recipient
        if took := match_ax(recipient, entry.observation):
            context.setdefault("field_owners", {})[key] = field_owner_names(took, entry.observation)
            context.setdefault("field_ancestry", {})[key] = field_ancestry(took, entry.observation)
            context.setdefault("field_boundary", {})[key] = field_boundary(took, entry.observation)


def tree_window(obs):
    """The window the tree is of, by its own root node, not the captured image's frame (which can
    differ by a point of border; Codex). A sheet the daemon reports as the window is its root."""
    root = next((n for n in nodes(obs) if n.get("parent", -1) == -1 and n.get("role") != "AXMenuBar"), None)
    if root is None:
        return None
    frame = tuple(sorted((root.get("frame") or {}).items()))
    # And the window server's number: two same-sized windows of one app differ only there (Codex,
    # round 29: a second Settings window came forward during the model call).
    return root["role"], root.get("subrole"), root.get("title"), frame, obs.get("window_number")


def still_arriving(value, text):
    """Whether a field's observed value is the start of the typed text, short of all of it: the
    keys were sent and acknowledged, but the app has not taken all of them yet."""
    if not isinstance(value, str) or not isinstance(text, str) or len(value) >= VALUE_CAP:
        return False  # the daemon sends no more of a value than VALUE_CAP characters (Codex)
    whole = text.rstrip(LINE_BREAKS)  # a final Return is not kept by a single-line field
    return len(value) < len(whole) and whole.startswith(value)


SIDEBAR_SKIP = {"AXScrollBar", "AXValueIndicator"}


def sidebar_at(obs, x, y):
    """The sidebar list under a point: an outline, table or list named Sidebar."""
    lists = [
        n
        for n in visible_nodes(obs)
        if n["role"] in {"AXOutline", "AXTable", "AXList"}
        and "sidebar" in label_text(n).casefold()
        and n["frame"]["x"] <= x < n["frame"]["x"] + n["frame"]["w"]
        and n["frame"]["y"] <= y < n["frame"]["y"] + n["frame"]["h"]
    ]
    return min(lists, key=lambda n: n["frame"]["w"] * n["frame"]["h"], default=None)


def pane_signature(obs, sidebar):
    """What the window shows beside a sidebar: its controls and texts, by name, not by place."""
    by_index = {n.get("idx"): n for n in nodes(obs)}

    def in_sidebar(node):
        hops = 0
        while node is not None and hops < 64:
            if node["role"] == sidebar["role"] and label_text(node) == label_text(sidebar):
                return True
            node, hops = by_index.get(node.get("parent", -1)), hops + 1
        return False

    return sorted(
        (n["role"], label_text(n), str(n.get("value") or ""), n.get("identifier") or "")
        for n in nodes(obs)
        if n["role"] not in SIDEBAR_SKIP and not in_sidebar(n)
    )


def repeat_note(answer):
    """The history line for a repeat the guard did not send."""
    if answer["action"] == "hotkey":
        what = "+".join([*(answer.get("modifiers") or []), answer.get("key") or ""])
    else:
        what = f"{answer['action']} {answer.get('label') or ''}".rstrip()
    return (
        f"{what} again was not sent, because the same action was just done. Its effect may not show "
        "on screen (a copy, for example). Look at the current screen and choose the next step."
    )


def cycle_note(steps):
    """The history line after a step that starts the same cycle a third time."""

    def what(a):
        if a["action"] == "hotkey":
            return "+".join([*(a.get("modifiers") or []), a.get("key") or ""])
        return f"{a['action']} {a.get('label') or ''}".rstrip()

    listed = ", then ".join(what(t.action) for t in steps)
    return (
        f"The last {len(steps)} steps ({listed}) were done twice in a row from the same screen and "
        "brought it back each time, and the step just done starts them a third time. If they change "
        "something the screen does not show, go on; if not, they are not working here: look at what "
        "the screen says and try a different way."
    )


def open_menu(obs):
    """The items of whatever menu is open (the daemon lists menu items only while one is open)."""
    return tuple(n.get("title") for n in nodes(obs) if n["role"] == "AXMenuItem")


def memory_enabled():
    """Per-app memory can be switched off with HANDIWORK_MEMORY=off.

    A benchmark must switch it off: an episode written by one run lists the steps that run took,
    and recalling it in the next run would hand the answer to whichever arm goes second.
    """
    return os.getenv("HANDIWORK_MEMORY", "on").strip().lower() not in {"off", "0", "false", "no"}


def has_text(answer):
    """A "type" answer has something to type. Spaces count; an empty string does not (the daemon
    refuses it as BAD_REQUEST)."""
    return isinstance(answer.get("text"), str) and answer["text"] != ""


def leaves_app(answer):
    """Cmd+H hides the frontmost app and Cmd+Q quits it; with Shift or Control, Cmd+Q logs out or
    locks the Mac. Returns (keys, what they do) for a key a step never presses, else None.

    fix39-check-1, VS Code edit JSON, arm A: Haiku pressed Cmd+H for Replace (its Windows meaning);
    VS Code hid, Finder came forward and the run ended FRONTMOST_APP_CHANGED. The prompt already
    warns about both keys. They are never sent, whatever the goal says (Codex, eighth and ninth
    reviews: "hide" and "lock" name preferences, and "do not quit" mentions quitting); an app that
    must be quit is quit from its own menu. No benchmark task asks to hide or quit an app.
    """
    if answer.get("action") != "hotkey":
        return None
    mods = {MODIFIER_NAMES.get(m.casefold(), m.casefold()) for m in answer.get("modifiers") or []}
    key = (answer.get("key") or "").casefold()
    if "cmd" not in mods:
        return None
    if key == "q":
        return ("Cmd+Q", "quits") if mods == {"cmd"} else ("Cmd+Q", "logs out of or locks")
    if key == "h" and mods == {"cmd"}:
        return "Cmd+H", "hides"
    return None


MODIFIER_NAMES = {"command": "cmd", "meta": "cmd", "⌘": "cmd", "alt": "option", "opt": "option"}


def key_into_field(answer, obs, clicked=None):
    """(key, field) for a key with no modifier but Shift that the focused text input would take as
    text instead of passing it to a shortcut, else None. `clicked` is the text field the last click
    landed on: where nothing but the window reports focus (a Qt Quick field), the keys go there.

    shotcut-trim-sonnet-6 (and Haiku in shotcut-abc-2 and -4): after typing the player position,
    the model pressed O (Set Out) with the caret still in the position field. The field took the
    letter, nothing was trimmed, the model pressed O again, and the repeat guard ended the run. In
    an ordinary text field the letter would have been inserted. Return, Tab, Escape, the arrows
    and Delete are not text and still go through.
    """
    if answer.get("action") != "hotkey":
        return None
    mods = {MODIFIER_NAMES.get(m.casefold(), m.casefold()) for m in answer.get("modifiers") or []}
    key = canonical_key(answer.get("key")) or ""  # a literal " " is Space (Codex)
    text_key = key.casefold() == "space" or (len(key) == 1 and key.isprintable() and not key.isspace())
    if mods - {"shift"} or not text_key:
        return None
    field = keyboard_field(obs) or clicked_caret(clicked, obs)
    if field is None:
        return None
    # A spin box's text field is nameless; the spin box carries the name ("Current position").
    box = next((n for n in nodes(obs) if n.get("idx") == field.get("parent")), {})
    name = label_text(field) or (label_text(box) if box.get("role") == "AXIncrementor" else "")
    shown = key.upper() if len(key) == 1 else key.capitalize()
    return ("Shift+" if mods else "") + shown, f'the field "{name}"' if name else "a text field"


KEY_NOTES_MAX = 3  # notes about a key going into a field, per run
RISKS = ("safe", "caution", "destructive")


def higher_risk(*levels):
    """The higher of the given risk levels (unknown ones ignored)."""
    known = [v for v in levels if v in RISKS]
    return max(known, key=RISKS.index) if known else "caution"


FIELD_IDENTITY = ("identifier", "role", "subrole", "title", "description", "frame")


def verified_field(field, raw):
    """`execute_step.field`: the identity of the field a typing step was verified on, or None.

    The daemon types only into the element that has exactly this identity, so it is the node as
    the daemon listed it in that look (`raw`), not as `normalized` renamed it: a browser field
    has a description and no title, and the daemon reads it so. The raw node is the one with the
    same index, and only if renaming it gives back `field` (a raw look from another read proves
    nothing about this one)."""
    index = field.get("idx")
    same = next((n for n in nodes(raw) if index is not None and n.get("idx") == index), None)
    if same is None or named(same) != field:
        return None
    return {k: same.get(k) for k in FIELD_IDENTITY}


def field_identity_now(obs, clicked=None):
    """The field keys go to now: its window, role, identifier and place (two unnamed fields differ)."""
    field = keyboard_field(obs) or clicked_caret(clicked, obs) or {}
    place = json.dumps(field.get("frame"), sort_keys=True)
    return obs.get("window_title"), field.get("role"), field.get("identifier"), place


def screen_still(before, after):
    """Nothing changed between two looks: the tree (focus aside) and dialogs, and the window
    image, each where both looks have it; at least one of them must (Codex: identical trees over
    visibly different images)."""
    trees = before.get("ax_tree_json") is not None and after.get("ax_tree_json") is not None
    images = bool(before.get("window_b64")) and bool(after.get("window_b64"))
    if not trees and not images:
        return False

    def available(obs):
        return [(n.get("role"), n.get("title"), n.get("enabled")) for n in nodes(obs)]

    crops = bool(before.get("crop_b64")) and bool(after.get("crop_b64"))
    crop_same = not crops or not pixels_changed(
        {"window_b64": before["crop_b64"]}, {"window_b64": after["crop_b64"]}
    )
    tree_same = not trees or (unchanged(before, after) and available(before) == available(after))
    return tree_same and crop_same and (not images or not pixels_changed(before, after))


def clicked_caret(clicked, obs):
    """The clicked text field, still in place in the same window, when nothing but a window reports
    focus."""
    if not clicked or any(n.get("focused") and n.get("role") != "AXWindow" for n in nodes(obs)):
        return None
    if clicked.get("window_title") not in (None, obs.get("window_title")):
        return None  # another window's field at the same place (Codex)
    same = [
        n
        for n in nodes(obs)
        if n.get("role") == clicked.get("role") and n.get("frame") == clicked.get("frame")
    ]
    return same[0] if len(same) == 1 else None


def clean_action(answer):
    """Drop fields the chosen action does not use.

    Small models fill every field: a "type" answer often carries key "Enter". Left in place, that
    key reaches the safety checks, which then treat a plain typing step as a possible submit.
    """
    if not answer:
        return answer
    action = answer.get("action")
    out = dict(answer)
    if action == "type" and not has_text(answer) and answer.get("key"):
        # full-haiku-38, Finder new folder, arm B: "type" with key Return and no text, to end a
        # rename. With the key dropped below, the run ended MISSING_TEXT. It is a key press.
        action = out["action"] = "hotkey"
    if action != "hotkey":
        out["key"] = None
        out["modifiers"] = []
    else:
        # "\r" or "\n" as a key is Return, " " is Space: the safety checks know keys by name.
        out["key"] = canonical_key(out.get("key"))
    if action != "type":
        out["text"] = None
    if action != "scroll":
        out["dx"] = None
        out["dy"] = None
    return out


def log_event(event, **fields):
    """Append one JSON line to the file named by HANDIWORK_EVENT_LOG, if set.

    This is the record of what the model said and what the core did with it: every model
    answer, every plan shown, every confirmation and every step. Images are never written.
    """
    path = os.getenv("HANDIWORK_EVENT_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": round(time.time(), 3), "event": event} | fields, default=str) + "\n")
    except OSError:
        pass


class Run:
    def __init__(self, options, session, store, router):
        self.options = options
        self.session = session
        self.store = store
        self.router = router
        self.start = time.monotonic()
        self.timeout_retries = 0
        self.bundle = ""
        self.obs = {}
        # The same look as the daemon sent it, before `normalized` named its nodes (verified_field).
        self.raw_obs = {}
        # The first window image of the run, which the goal check compares with (render_request),
        # taken only before the first step is sent (`dispatched`).
        self.start_image = None
        self.dispatched = False
        self.fresh = False
        self.tree_checked = False
        # The text field the last click landed on, while no step since may have moved the caret:
        # Qt Quick fields take the caret but never report focus (UnreportedFieldFocus).
        self.caret_field = None
        self.compiled_estimate = None
        self.memory = []
        self.pending_stuck = None
        self.overlapping_stuck = None
        self.stuck_line = None
        self.usage = dict(
            model_used=None,
            vlm_calls=0,
            preview_wait_ms=0.0,
            usage_unknown=False,
            input_tokens=0,
            output_tokens=0,
            cost_usd=0.0,
            vlm_latency_ms=0.0,
            total_latency_ms=0.0,
            heals=0,
            healed_automatically=False,
        )
        self.result = dict(
            run_id=str(uuid4()) if options.get("run_id") is None else options["run_id"],
            arm=options["arm"],
            task_id=options["task_id"],
            ok=False,
            error=None,
            steps=[],
            compiled=False,
            skill_id=None,
            telemetry=self.usage,
        )
        self.price_unknown = False
        self.progress = 0
        self.trace = []
        self.history = []
        self.skill_origin = None
        self.replaying_skill = False  # a stored skill drives this run (its site rules apply)
        self.preview_notice = None
        self.awaiting_confirm = False
        self.confirm_since = 0.0
        self.visible_plan = []
        self.abort_requested = False
        self.execution: asyncio.Task | None = None
        self.plan = None
        self.refused_typing_plan = None
        self.approved = {}
        self.space = False
        # The step records of actions the executor added itself (a select-all), by record, not by
        # id: a task step may share an id (Codex, eleventh review).
        self.helper_rows = []

    @property
    def phase(self):
        if self.awaiting_confirm:
            return "awaiting_confirm"
        if not self.obs:
            return "starting"
        # Replay announces healing before fetching the fresh observation for the model.
        # The same halo covers that observation and the ensuing repair call.
        halo = self.session.halo_state
        return halo if halo in ("healing", "executing") else "planning"

    @property
    def autopilot_disabled(self):
        return getattr(self.session, "hello", {}).get("autopilot_allowed") is False

    def snapshot(self):
        plan = self.visible_plan if self.plan not in self.session.aborted else []
        return dict(
            run_id=self.result["run_id"],
            task_id=self.options["task_id"],
            status="running",
            phase=self.phase,
            steps_done=len(self.result["steps"]),
            plan=plan,
            needs_space=self.phase == "awaiting_confirm"
            and bool(plan)
            and (
                not self.options["autopilot"]
                or self.autopilot_disabled
                or self.preview_notice is not None
                or any(s["risk_level"] == "destructive" for s in plan)
                or time.monotonic() - self.confirm_since >= AUTOPILOT_HELD_S
            ),
            skill_id=self.result["skill_id"],
            abort_requested=self.abort_requested,
            elapsed_ms=(time.monotonic() - self.start) * 1000,
        )

    def request_abort(self):
        if self.abort_requested:
            return
        self.abort_requested = True
        if self.plan is not None:
            self.session.aborted[self.plan] = "caller_abort"
        if self.execution is not None:
            self.execution.cancel()

    def late_success(self, step_id):
        """Correct the last step's record: its learned text showed after it was reported failed.

        A repair's click on page content can take effect after the postcondition wait (Codex, sixth
        review). Later replay steps read this record (a learned retry is skipped after a success).
        """
        row = self.result["steps"][-1] if self.result["steps"] else None
        if not row or row.get("step_id") != step_id or row.get("ok"):
            return
        row.update(ok=True, error_code=None)
        last = self.history[-1] if self.history else {}
        same = (last.get("action"), last.get("label")) == (row.get("action"), row.get("label"))
        if same and not last.get("ok"):
            last["ok"] = True
        log_event("step_late_success", run_id=self.result["run_id"], step_id=step_id)

    def frontmost_changed(self, found):
        log_event(
            "frontmost_changed",
            run_id=self.result["run_id"],
            expected=self.bundle,
            found=found,
            window_title=self.obs.get("window_title") if self.obs else None,
        )
        return CoreError("FRONTMOST_APP_CHANGED")

    def observe(self, obs):
        if self.bundle and obs["bundle_id"] != self.bundle:
            raise self.frontmost_changed(obs["bundle_id"])
        self.bundle = obs["bundle_id"]
        if self.replaying_skill and self.obs and self.obs.get("page_origin") != obs.get("page_origin"):
            self.approved.clear()
        self.obs = normalized(obs)
        self.raw_obs = obs
        if self.start_image is None and obs.get("window_b64") and not self.dispatched:
            # Only a look from before the first step went out: one taken after it would pass for
            # the start (Codex: a second turn would look like one turn from it; round 25: the
            # step's own refresh comes before its row is recorded).
            self.start_image = (obs.get("image_media_type", "image/jpeg"), obs["window_b64"])
        self.tree_checked = False
        self.fresh = True
        if obs.get("ax_tree_json") is not None:
            self.session.latest_tree = obs["ax_tree_json"]

    def model_include(self):
        if self.options["arm"] == PURE:
            return ["ax_tree", "window"] if self.router.mode == "mock" else ["window"]
        return ["ax_tree", "window", "crop"]

    async def refresh(self, include):
        self.observe(await self.session.observe(include))

    async def settle_title(self, before):
        """Wait briefly while a titled window reports no title: it is between two panes.

        In System Settings the read right after clicking a sidebar row had an empty title and no
        controls of the new pane, so the model's next click (on a switch) was compiled against
        a tree that did not contain it.
        """
        if not before or (self.obs or {}).get("window_title") or "ax_tree" not in self.model_include():
            return
        for _ in range(6):
            await asyncio.sleep(0.25)
            await self.refresh(self.model_include())
            if self.obs.get("window_title"):
                return

    async def settle_pane(self, before, x, y):
        """Wait briefly after a click in a sidebar until the pane beside it changes.

        demo-rec-3, Settings clock: the read right after clicking "Menu Bar" still showed the
        General pane (the sidebar had only scrolled), so the model clicked "Clock Options..."
        by its place in the screenshot and missed. A click that changes nothing waits 1.5 s.
        """
        if not before or "ax_tree" not in self.model_include() or x is None or y is None:
            return
        sidebar = sidebar_at(before, x, y)
        if sidebar is None:
            return
        old = pane_signature(before, sidebar)
        for _ in range(6):
            if pane_signature(self.obs, sidebar) != old:
                return
            await asyncio.sleep(0.25)
            await self.refresh(self.model_include())

    async def settle_tree(self, include, *, wait_for_page=False):
        if self.tree_checked or "ax_tree" not in include:
            return False
        refreshed = False
        deadline = time.monotonic() + (4 if wait_for_page else 2)
        for attempt in range(8):
            tree = nodes(self.obs)
            has_page = any(n["role"] == "AXWebArea" for n in tree)
            # A browser window whose page is not in the tree yet waits like an empty page.
            web = wait_for_page and (has_page or (self.obs or {}).get("bundle_id") in WEB_APPS)
            if web and not has_page:
                pass
            elif web:
                parents = {n["idx"]: n for n in tree if "idx" in n}
                if any(
                    not n.get("hidden")
                    and (
                        n["role"] in INTERACTIVE | TOGGLES | TEXT_INPUTS
                        or "AXPress" in (n.get("actions") or [])
                    )
                    and in_web_area(n, parents)
                    for n in visible_nodes(self.obs)
                ):
                    break
            elif attempt >= 2 or not sparse(self.obs):
                break
            remaining = deadline - time.monotonic()
            if web and remaining <= 0.25:
                break
            try:
                async with asyncio.timeout(remaining if web else None):
                    await asyncio.sleep(0.25)
                    await self.refresh(include)
                refreshed = True
            except TimeoutError:
                if not web:
                    raise
                break
        self.tree_checked = True
        return refreshed

    async def ensure_image(self, purpose):
        """Arm A's request is the screenshot alone: when the capture came back empty, look again.

        full-haiku-39: one arm A run's first look had no window image and the run ended
        MISSING_WINDOW_IMAGE before any model call. The capture is a sensor read, so it is taken
        again a few times before the run gives up (the same request shape as render_request's).
        """
        if self.options["arm"] != PURE or purpose not in ("next_action", "verify_goal"):
            return
        for attempt in range(1, IMAGE_RETRIES + 1):
            if self.obs.get("window_b64"):
                return
            log_event("window_image_missing", run_id=self.result["run_id"], purpose=purpose, attempt=attempt)
            await asyncio.sleep(IMAGE_RETRY_S)
            await self.refresh(self.model_include())

    async def model(self, purpose="next_action", failing=None, unexpected=None, goal_reason=None):
        if purpose in ("next_action", "verify_goal") and (
            getattr(self, "halo_state", None) == "executing"
            or getattr(self.session, "halo_state", None) == "healing"
        ):
            # Back to "thinking" for each model turn after a step ran, not only the first one (a
            # heal sets "healing" itself before it asks).
            await self.session.halo("thinking")
            self.halo_state = "thinking"
        await self.ensure_image(purpose)
        stuck = None
        if purpose == "next_action" and self.pending_stuck:
            stuck, self.pending_stuck = self.pending_stuck, None
            log_event(
                "stuck_context_used",
                run_id=self.result["run_id"],
                kind=stuck["kind"],
                element_names=element_names(stuck),
            )
        request = render_request(
            self.options,
            self.obs,
            self.memory,
            self.history,
            purpose,
            self.progress,
            failing,
            unexpected,
            stuck=stuck,
            goal_reason=goal_reason,
            start_image=self.start_image if purpose == "verify_goal" else None,
        )
        request.account = self.account
        for attempt in range(2):
            reply = await self.router.call(request, self.options.get("model"))
            last = reply.calls[-1] if reply.calls else None
            log_event(
                "model",
                run_id=self.result["run_id"],
                arm=self.options["arm"],
                purpose=purpose,
                error=reply.error,
                answer=reply.data,
                model=last and last.model_used,
                latency_ms=last and round(last.latency_ms),
                input_tokens=last and last.input_tokens,
                output_tokens=last and last.output_tokens,
                attempt=attempt,
            )
            dump_model_call(self, request, purpose, failing, reply)
            if (
                purpose == "reveal"
                or reply.error != "MODEL_TIMEOUT"
                or attempt
                or self.timeout_retries >= MAX_TIMEOUT_RETRIES
            ):
                break
            # One slow reply (over the 15 s limit) ended 7 runs in full-haiku-21. Ask once more,
            # with the same limit, at most twice per run. Every arm gets the same retry. Not after
            # the person stopped the plan meanwhile (Codex).
            self.check_plan()
            self.timeout_retries += 1
        if reply.error:
            raise CoreError(reply.error)
        return clean_action(reply.data) if purpose in {"next_action", "heal", "reveal"} else reply.data

    def account(self, call):
        self.price_unknown |= call.price_unknown
        self.usage["usage_unknown"] |= not call.usage_known
        self.usage["model_used"] = call.model_used
        self.usage["vlm_calls"] += 1
        for key in ("input_tokens", "output_tokens", "cost_usd"):
            self.usage[key] += getattr(call, key)
        self.usage["vlm_latency_ms"] += call.latency_ms

    def check_plan(self):
        if self.abort_requested:
            raise CoreError("CALLER_ABORT")
        if self.plan in self.session.aborted:
            if self.plan != self.refused_typing_plan or self.session.aborted[self.plan] != "focus_changed":
                raise self.session.abort_error(self.plan)
            self.approved.clear()  # Recovery must use a fresh preview.

    async def preview(self, moves, source):
        self.check_plan()
        self.plan = self.session.active_plan = str(uuid4())
        self.preview_id = str(uuid4())
        steps = [m.preview for m in moves]
        current = self.obs.get("page_origin")
        notice = None
        if self.skill_origin and current != self.skill_origin:
            notice = f"Learned on {self.skill_origin}; this page is {current or 'unknown'}"
            if len(notice) > 200:
                learned, here = (
                    s if len(s) <= 85 else s[:84] + "…" for s in (self.skill_origin, current or "unknown")
                )
                notice = f"Learned on {learned}; this page is {here}"
        elif (
            self.replaying_skill
            and not self.skill_origin
            and (current or web_browser(self.obs.get("bundle_id")))
        ):
            # A skill with no known site (learned on two sites, or where the page could not be
            # read) never runs on a web page by itself, nor anywhere in a browser: the page in
            # front may be an about:blank popup a website filled (Gemini review).
            if current:
                here = current if len(current) <= 150 else current[:149] + "…"
                notice = f"Learned without a known site; this page is {here}"
            else:
                notice = "Learned without a known site; this browser page has none"
        self.preview_notice = notice
        # The daemon holds the plan anyway when its Autopilot setting is off; asking for
        # auto_confirm then would turn a late hello into an abort (Gemini review).
        auto_confirm = self.options["autopilot"] and notice is None and not self.autopilot_disabled
        self.awaiting_confirm = True
        self.confirm_since = time.monotonic()
        self.visible_plan = [{k: step[k] for k in ("action", "label", "risk_level")} for step in steps]
        started = time.monotonic()
        confirm = {}
        try:
            confirm = await self.session.ask(
                "flight_path_preview",
                dict(
                    plan_id=self.plan,
                    source=source,
                    steps=steps,
                    estimated_ms=(
                        self.compiled_estimate
                        if source == "compiled_skill" and self.compiled_estimate is not None
                        else 80 * len(steps)
                    ),
                    auto_confirm=auto_confirm,
                    **({"notice": notice} if notice else {}),
                ),
                "user_confirm_plan",
                self.session.timeouts.confirm,
                message_id=self.preview_id,
            )
        except CoreError as exc:
            if str(exc) == "TIMEOUT_WAITING_FOR_USER_CONFIRM_PLAN":
                confirm = {"reason": "timeout"}
            raise
        finally:
            self.awaiting_confirm = False
            if not confirm.get("approved"):
                self.visible_plan = []
            self.usage["preview_wait_ms"] += (time.monotonic() - started) * 1000
            log_event(
                "plan",
                run_id=self.result["run_id"],
                plan_id=self.plan,
                source=source,
                steps=[
                    {k: st.get(k) for k in ("step_id", "action", "label", "risk_level", "x", "y")}
                    for st in steps
                ],
                approved=None if confirm.get("reason") == "timeout" else confirm.get("approved"),
                reason=confirm.get("reason"),
            )
        self.space = confirm.get("reason") == "space"
        if not confirm["approved"] and confirm.get("reason") == "focus_changed":
            raise CoreError("FOCUS_CHANGED")
        if not confirm["approved"] or confirm.get("reason") in {"esc", "mouse_jiggle", "timeout"}:
            raise CoreError("USER_ABORT")
        if (notice or self.autopilot_disabled) and not self.space:
            raise CoreError("CONFIRMATION_REQUIRED")
        if confirm.get("reason") == "autopilot" and not auto_confirm:
            raise CoreError("CONFIRMATION_REQUIRED")
        lone = len(moves) == 1 and steps[0]["risk_level"] != "destructive"
        held = confirm.get("held_for")
        if self.space and auto_confirm and lone and held in (None, "destructive"):
            # The daemon held this autopilot plan because it judged the step destructive itself
            # (held_for says so; a daemon that predates held_for only held for that). The trace,
            # a compiled skill and any later preview of the step keep that (Codex: a replacement
            # plan sent it as caution). A hold for a sensitive app, an unreadable front app or a
            # change during the delay says nothing about the step (Gemini review).
            moves[0].step["risk_level"] = "destructive"
            moves[0].preview["risk_level"] = "destructive"
        self.approved = {s["step_id"]: s for s in steps}

    async def wait_for_text(self, condition):
        """full-haiku-32, Settings Dark: the click opened the Appearance pane, but System Settings
        published the pane's tree after the one read that followed the click."""
        deadline = time.monotonic() + POSTCONDITION_WAIT_S
        while time.monotonic() < deadline:
            await asyncio.sleep(0.25)
            await self.refresh(["ax_tree"])
            if contains(self.obs, condition):
                return True
        return False

    def taken(self):
        """Steps that count against the task's budget: a replay's own select-all before rewriting a
        field does not (fix40-check-1: a skill learned in exactly 24 steps ran past 24 with three)."""
        helpers = getattr(self, "helper_rows", [])
        return sum(1 for s in self.result["steps"] if not any(s is h for h in helpers))

    def limit(self, steps=1):
        """MAX_STEPS unless `steps` more counted steps still fit in the task's budget."""
        if self.taken() + steps > self.options["max_steps"]:
            raise CoreError("MAX_STEPS")

    async def goal_achieved(self, reason=None):
        """Ask the goal check about the current screen; record and log its verdict. `reason` says
        why it is asked (by default: the last action was proposed again)."""
        try:
            verdict = await self.model("verify_goal", goal_reason=reason)
        except CoreError:
            self.check_plan()  # an Esc during a failed check is the person's stop (Codex)
            raise
        # An Esc while the check ran ends the run aborted, whatever the verdict (Codex: a run that
        # was stopped then reported success).
        self.check_plan()
        achieved = verdict["goal_achieved"]
        if self.trace:
            self.trace[-1].goal_achieved = achieved
        log_event("goal_verification", run_id=self.result["run_id"], goal_achieved=achieved)
        return achieved

    def menu_in_the_way(self, move, attempt=1):
        """An Escape step to close the open menu before a click on another menu's title, or None.

        full-haiku-35, Preview: with the File menu open, a click on "Tools" closed File and opened
        nothing; with the toolbar's overflow menu open, it did nothing at all. Escape, then the
        click, opened Tools each time. A click on the open menu's own title still closes it.
        """
        node = move.target.node
        if (
            self.options["arm"] == PURE  # arm A acts on the picture alone
            or move.step["action"] != "click"
            or not node
            or node.get("role") != "AXMenuBarItem"
        ):
            return None
        parents = {n["idx"]: n for n in nodes(self.obs) if "idx" in n}
        # A page's own menu items (Chrome Settings' sidebar) are not an open native menu.
        items = [n for n in nodes(self.obs) if n["role"] == "AXMenuItem" and in_web_area(n, parents) is False]
        mine = (node.get("title"), json.dumps(node.get("frame"), sort_keys=True))
        if not items or any(
            (a.get("title"), json.dumps(a.get("frame"), sort_keys=True)) == mine
            for item in items
            for a in ancestors(item, self.obs)
            if a.get("role") == "AXMenuBarItem"
        ):
            return None
        close = {
            "step_id": f"{move.step['step_id']}_close_menu" + ("" if attempt == 1 else str(attempt)),
            "action": "hotkey",
            "key": "escape",
            "modifiers": [],
            "label": "Close the open menu",
        }
        return move_for(close, Target(), self.obs, move.preview["index"])

    async def close_menu_first(self, move, source):
        """Escape the open native menu before a click on another menu's title (menu_in_the_way).

        At most two Escapes (a submenu, then its menu), each previewed with the click so the click
        keeps its approval. The click then goes to the title's place in the tree read after them.
        """
        for attempt in (1, 2, 3):
            close = self.menu_in_the_way(move, attempt)
            if close is None:
                return move
            if attempt == 3:
                raise CoreError("MENU_STILL_OPEN")
            if self.taken() + 2 > self.options["max_steps"]:
                raise CoreError("MAX_STEPS")  # Never spend the last step on the Escape alone.
            # The daemon refuses a preview whose step numbers do not increase: the Escape takes the
            # click's number, the click the next.
            move = replace(move, preview=move.preview | {"index": close.preview["index"] + 1})
            await self.preview([close, move], "compiled_skill" if source == "compiled" else "hybrid_vlm")
            await self.execute(close, source, None)
            await asyncio.sleep(0.3)
            await self.refresh(["ax_tree"])
            self.limit()
            title = move.target.node.get("title")
            live = [
                n for n in visible_nodes(self.obs) if n["role"] == "AXMenuBarItem" and n.get("title") == title
            ]
            if len(live) != 1:
                raise CoreError("MENU_TITLE_MISSING")
            x, y = center(live[0]["frame"])
            if (x, y) != (move.preview["x"], move.preview["y"]):
                # Click the title where it is now; the changed step is previewed again.
                target = Target(x, y, live[0], move.target.signal)
                where = {"x": x, "y": y, "bbox": target.bbox}
                move = replace(move, target=target, preview=move.preview | where)
        return move

    async def execute(
        self, move, source, resolver, *, verify_field=None, verify_toggle=None, whole_field=True
    ):
        self.limit()
        move = await self.close_menu_first(move, source)
        p, step = move.preview, move.step
        row = dict(
            step_id=p["step_id"],
            action=p["action"],
            x=p["x"],
            y=p["y"],
            label=p["label"],
            source=source,
            resolved_by=resolver,
            ok=False,
            error_code=None,
            elapsed_ms=0,
        )
        history = {"action": step["action"], "label": p["label"]}
        if step["action"] == "type":
            history["text"] = step.get("text")
            if self.options["arm"] != PURE:
                focus = next(
                    (
                        n
                        for n in (self.obs.get("ax_tree_json") or {}).get("nodes", [])
                        if n.get("focused") and n["role"] in {"AXTextField", "AXTextArea"}
                    ),
                    {},
                )
                history["field"] = focus.get("title") or focus.get("description")
        start = time.monotonic()
        try:
            self.check_plan()
            if self.approved.get(p["step_id"]) != p:
                await self.preview([move], "compiled_skill" if source == "compiled" else "hybrid_vlm")
            if higher_risk(p["risk_level"], step.get("risk_level")) == "destructive" and not self.space:
                raise CoreError("DESTRUCTIVE_NOT_CONFIRMED")
            # Consume this step's consent even if its acknowledgment or postcondition fails.
            self.approved.pop(p["step_id"], None)
            await self.session.halo("executing")
            self.halo_state = "executing"
            payload = {
                k: step[k] for k in ("action", "step_id", "text", "key", "modifiers", "dx", "dy") if k in step
            }
            if step["action"] == "type" and not isinstance(step.get("text"), str):
                raise CoreError("MISSING_TEXT")
            if step["action"] == "hotkey" and not step.get("key"):
                raise CoreError("MISSING_KEY")
            typed = None
            if step["action"] == "type" and verify_field:
                # The field was verified in this look: the daemon types only into that very
                # element, not into whatever editable field has the focus when the keys go out (a
                # replacement at the same place, or focus that moved after this look).
                field = match_ax(verify_field, self.obs)
                identity = field and verified_field(field, self.raw_obs)
                if not identity:
                    raise CoreError("FOCUS_CHANGED")
                payload["field"] = identity
                # The write is read back from this element only, in this window.
                typed = field, element_key(self.obs, field), window_of(self.obs)
            self.dispatched = True  # no look from here on is the start (start_image)
            for attempt in range(2):
                ack = await self.session.ask(
                    "execute_step",
                    payload
                    | dict(
                        plan_id=self.plan,
                        preview_id=self.preview_id,
                        x=p["x"],
                        y=p["y"],
                        risk_level=higher_risk(p["risk_level"], step.get("risk_level")),
                        confirmed=self.space,
                    ),
                    "execution_result",
                )
                if not ack["ok"]:
                    self.visible_plan = []
                if (
                    ack["ok"]
                    or ack.get("error_code") != "DESTRUCTIVE_NOT_CONFIRMED"
                    or self.space
                    or attempt
                    or not (
                        presses_return(step)
                        or step["action"] == "hotkey"
                        and (step.get("key") or "").casefold() in DELETE_KEYS
                        or types_return(step)
                    )
                ):
                    break
                # The daemon refused dispatch at the live focus. Escalate this Return (or Delete key,
                # which no longer lands in a text field; Codex; or text whose line break is a Return)
                # alone.
                # The Move itself is raised, not a copy: a refocus retry reuses it (Codex: the
                # retry typed again at caution). The trace and a compiled skill keep it too.
                move.preview["risk_level"] = "destructive"
                p = move.preview
                step["risk_level"] = "destructive"
                if (step.get("key") or "").casefold() in DELETE_KEYS:
                    # Name what it would delete, as read now, and learn it as destructive (Codex,
                    # eleventh review: the preview said "hotkey" and the skill kept "caution").
                    await self.refresh(["ax_tree"])
                    focused = next(
                        (n for n in nodes(self.obs) if n.get("focused") and n.get("role") != "AXWindow"), None
                    )
                    what = (focused or {}).get("title") or (focused or {}).get("description")
                    what = what or (focused or {}).get("role") or "the focused item"
                    p["label"] = f"{step.get('key')} on {what}"
                await self.preview(
                    [replace(move, preview=p)], "compiled_skill" if source == "compiled" else "hybrid_vlm"
                )
                if not self.space:
                    raise CoreError("DESTRUCTIVE_NOT_CONFIRMED")
                self.approved.pop(p["step_id"])
                await self.session.halo("executing")
                self.halo_state = "executing"
            if not ack["ok"]:
                raise CoreError(ack.get("error_code") or "ACTUATION_FAILED")
            if step.get("wait_ms"):
                await asyncio.sleep(step["wait_ms"] / 1000)
            node = move.target.node
            # Where typed keys go when the app never reports the field's focus: the field this
            # click landed on, until a step that may move the caret (as the daemon keeps it).
            if step["action"] in {"click", "double_click"} and not step.get("modifiers"):
                field = node if node and node.get("role") in KEY_FIELDS else None
                self.caret_field = field and field | {"window_title": self.obs.get("window_title")}
            elif not (
                (step["action"] == "type" and not types_return(step))
                or (step["action"] == "hotkey" and (step.get("key"), step.get("modifiers")) == ("a", ["cmd"]))
            ):
                self.caret_field = None
            learning_state = None
            if source == "vlm" and self.options["arm"] == COMPILED and step["action"] == "click" and node:
                if node["role"] in TOGGLES or toggle_state(node) is not None:
                    learning_state = selector_for(node, self.obs)
            self.fresh = False
            before = self.obs
            self.obs = {k: self.obs[k] for k in ("bundle_id", "app_name", "window_title") if k in self.obs}
            title_before = self.obs.get("window_title")
            if source == "vlm":
                await self.refresh(self.model_include())
                await self.settle_title(title_before)
                if step["action"] in {"click", "double_click"}:
                    await self.settle_pane(before, p["x"], p["y"])
                if self.obs.get("bundle_id") in WEB_APPS:
                    # demo-rec-2, Chrome: the read after "Settings…" had no page yet, so the model
                    # opened the Chrome menu, and its click on Downloads only closed that menu.
                    await self.settle_tree(self.model_include(), wait_for_page=True)
                if learning_state:
                    await self.settle_tree(self.model_include())
                    state = toggle_state(match_ax(learning_state, self.obs))
                    if state is None or state == toggle_state(node):
                        await asyncio.sleep(0.2)
                        await self.refresh(self.model_include())
                if step["action"] == "type" and (took := focused_input(before)) is not None:
                    # chrome-focus-42e and -42f: in two of eight learning runs the read after the
                    # keys showed 32 of the 46 typed characters, so the compile found no whole-field
                    # edit, and the replays could neither wait for the field nor reopen it. As the
                    # replay's own check does, read on while the field that had the focus when the
                    # keys went out shows the start of them, wherever the focus is now (Codex).
                    key = element_key(before, took)
                    deadline = time.monotonic() + POSTCONDITION_WAIT_S
                    while (
                        window_of(self.obs) == window_of(before)  # the same window (Codex)
                        and (field := the_element(self.obs, took, key)) is not None
                        and still_arriving(field.get("value"), step.get("text"))
                        and time.monotonic() < deadline
                    ):
                        await asyncio.sleep(0.2)
                        await self.refresh(self.model_include())
            elif verify_field or verify_toggle or step.get("postcondition_ax_contains"):
                await self.refresh(["ax_tree"])
            if verify_toggle:
                selector, expected = verify_toggle
                await self.settle_tree(["ax_tree"])
                if toggle_state(match_ax(selector, self.obs)) != expected:
                    # A successful click may precede the AX update. Observe again before a retry.
                    await asyncio.sleep(0.2)
                    await self.refresh(["ax_tree"])
                    await self.settle_tree(["ax_tree"])
                    if toggle_state(match_ax(selector, self.obs)) != expected:
                        raise ToggleStateMismatch("POSTCONDITION_FAILED")
            # `whole_field`: the typing replaces the field's whole value, which is read back. A typing
            # held only to its recipient (`typing_fields`) may insert into text already there
            # (Codex, round 31: "bar" appended to "foo" failed a whole-value check).
            if verify_field and whole_field:

                def readback():
                    # Codex, tenth round: a same-titled field that replaced the typed one while the
                    # keys arrived showed the whole text, and the write passed.
                    if typed is None or window_of(self.obs) != typed[2]:
                        return None
                    return the_element(self.obs, typed[0], typed[1])

                await self.settle_tree(["ax_tree"])
                field = readback()
                if field is None or field.get("value") is None:
                    # The tree can lag behind the keystrokes. Look once more before deciding.
                    await asyncio.sleep(0.2)
                    await self.refresh(["ax_tree"])
                    await self.settle_tree(["ax_tree"])
                    field = readback()
                # chrome-focus-42d, Chrome's settings search box: both reads after the keys were
                # acknowledged showed 32 of the 46 typed characters, and the replay stopped. While
                # the field shows the start of the text, read on; nothing is sent meanwhile.
                deadline = time.monotonic() + POSTCONDITION_WAIT_S
                while (
                    field is not None
                    and still_arriving(field.get("value"), step["text"])
                    and time.monotonic() < deadline
                ):
                    await asyncio.sleep(0.2)
                    await self.refresh(["ax_tree"])
                    field = readback()
                # A field that vanished or hides its value cannot confirm the write.
                if field is None or not field_holds(field.get("value"), step["text"]):
                    raise FieldValueMismatch("POSTCONDITION_FAILED")
            if (condition := step.get("postcondition_ax_contains")) and not contains(self.obs, condition):
                if source == "vlm" or not await self.wait_for_text(condition):
                    raise MissingPostcondition("POSTCONDITION_FAILED")
            row["ok"] = True
            return ack.get("post_ax_hash")
        except asyncio.CancelledError:
            if self.abort_requested:
                row["error_code"] = "CALLER_ABORT"
            else:
                row["error_code"] = "DAEMON_DISCONNECTED" if self.session.lost.is_set() else "CANCELLED"
            raise
        except CoreError as exc:
            row["error_code"] = str(exc)
            if str(exc) == "FOCUS_CHANGED" and step["action"] == "type":
                self.refused_typing_plan = self.plan
                self.approved.clear()
            raise
        finally:
            row["elapsed_ms"] = (time.monotonic() - start) * 1000
            self.result["steps"].append(row)
            if step.get("helper"):
                self.helper_rows.append(row)
            self.history.append(history | {"ok": row["ok"]})
            log_event("step", run_id=self.result["run_id"], **row)

    async def focus_for_gate(self, answer):
        """Fetch the accessibility tree when the safety gate needs it and the arm did not.

        Whether Return is risky depends on what has focus. The pure-vision arm never asks the
        daemon for the tree, and with no tree every Return counts as destructive, which stops an
        autopilot run. That would fail the baseline for a reason that has nothing to do with
        vision. The tree fetched here is used by the gate only; it is never shown to the model.
        """
        if (
            presses_return(answer)
            or answer.get("action") == "hotkey"
            and (answer.get("key") or "").casefold() in DELETE_KEYS
            or types_return(answer)
        ) and self.obs.get("ax_tree_json") is None:
            seen = await self.session.observe(["ax_tree"])
            if seen.get("bundle_id") != self.bundle:
                raise self.frontmost_changed(seen.get("bundle_id"))
            self.observe(self.obs | {"ax_tree_json": seen.get("ax_tree_json")})

    def model_move(self, step, target, obs, index, advice, *, stored=False):
        # Stored destructive labels remain a floor during repair. New model labels are advice.
        base = step if stored else step | {"risk_level": "safe"}
        move = move_for(base, target, obs, index)
        own = move.preview["risk_level"]
        is_return = presses_return(step) or types_return(step)
        level = own
        if own != "destructive" and advice in {"caution", "destructive"}:
            level = "destructive" if advice == "destructive" and is_return else "caution"
        if own != advice:
            log_event(
                "risk_disagreement",
                run_id=self.result["run_id"],
                step_id=step["step_id"],
                model_risk=advice,
                core_risk=own,
                effective_risk=level,
            )
        # From the move's own step: move_for canonicalized its key ("\r" is sent as "return"; Codex).
        move.step = move.step | {"risk_level": level}
        move.preview["risk_level"] = level
        return move

    def repeat_reason(self, proposal):
        if not self.trace:
            return None
        previous = self.trace[-1]
        signature = proposal.signature()
        if signature != previous.signature():
            return None
        # The window hash leaves menus out. With the File menu open, a click on "Tools" in the menu
        # bar only closed File (sheetfix-2, Preview), so the same click again is progress, not a loop.
        if previous.unchanged and open_menu(previous.observation) == open_menu(proposal.observation):
            return "unchanged_ax_hash"
        if previous.unchanged is None and len(self.trace) >= 2 and signature == self.trace[-2].signature():
            return "three_identical_proposals"
        return None

    def cycle_length(self, proposal):
        """k when the last 2k steps are one k-step cycle done twice from the same screens, and the
        proposal would start it a third time from the screen it started from (k of 2 to 4).

        fix38-check-2, Preview resize arm B: OK on the dialog raised "Some values are too large",
        OK on the alert closed it, and OK on the dialog again, eight times, until the steps ran out.
        The repeat guard sees one action repeated, not a cycle. Never in arm A: its trees exist only
        for the safety gate (Codex, fifth review).
        """
        if self.options["arm"] == PURE:
            return None
        for k in (2, 3, 4):
            if len(self.trace) < 2 * k:
                return None
            loop = self.trace[-2 * k :]
            signatures = [t.signature() for t in loop]
            if signatures[:k] != signatures[k:] or proposal.signature() != signatures[0]:
                continue
            states = [screen_state(t.observation) for t in loop] + [screen_state(proposal.observation)]
            if None not in states and states[:k] == states[k : 2 * k] and states[2 * k] == states[0]:
                return k
        return None

    def click_points(self, answer, target):
        """Where a click by its point would act: the model's point, and the center of the toggle
        `coordinate_control` would move it to on this look (Codex)."""
        points = [(target.x, target.y)]
        if answer["action"] == "click" and not target.node:
            control = coordinate_control(target, self.obs)
            if control and control["role"] in TOGGLES:
                points.append(center(control["frame"]))
        return points

    async def look_was_behind(self, answer, points):
        """The tree read that shows a change at a click's points since the model's look, or None.
        A change is another window, other controls at the model's point or at the toggle the click
        would be moved to, another control hit there, or, for an accept-style choice (`answer` as
        the model gave it, before the consent rule), another decision by that rule. Reads the tree
        only, up to BEHIND_READS times; an Esc in between stops the run (Codex).

        full-haiku-43, Hot Corners, arm C learning: the model answered "Bottom-right corner
        dropdown" from the screenshot, which showed the sheet, while the tree it was given still
        held the Desktop & Dock pane. The step compiled with no control and without the sheet; in
        Dark mode its picture missed, and the repair took the sheet for a blocker
        (DIALOG_REQUIRES_DISMISSAL). The click is then not sent: the model is asked again on the
        look it should have had (in full-haiku-42 it answered that look with the pop-up's number).
        A look with no tree is behind a read that has one, and an accept-style choice with no
        usable read at all counts as behind (Codex).
        """
        seen = self.obs
        window = tree_window(seen) if nodes(seen) else None
        state = [point_state(seen, x, y) for x, y in points]
        chosen = consent_choice(answer, seen) if picks_accept(answer, seen) else None
        decided = chosen and consent_key(answer, chosen, seen)
        usable = False
        for attempt in range(BEHIND_READS):
            if attempt:
                await asyncio.sleep(BEHIND_STEP_S)
            tree = await self.session.observe(["ax_tree"])
            self.check_plan()
            if tree.get("bundle_id") != self.bundle:
                raise self.frontmost_changed(tree.get("bundle_id"))  # never the stale click (Codex)
            if not nodes(tree):
                continue
            usable = True
            look = normalized(tree)
            if tree_window(look) != window or [point_state(look, x, y) for x, y in points] != state:
                return look
            if chosen and consent_key(answer, chosen, look) != decided:
                return look
        return seen if chosen and not usable else None

    def moved_on(self, trigger, seen, points, answer):
        """The current look is past the stale look `seen` the way the read `trigger` that held the
        click was: in the window it showed, or, in the same window, at the click's points or in the
        consent rule's decision. A sheet still filling in counts as past it; the old pane again
        does not (Codex). When no read was usable, any look with a tree is."""
        if not nodes(self.obs):
            return False  # no tree is no evidence of anything (Codex: an empty refresh let it go)
        if trigger is seen:
            return True
        if tree_window(trigger) != tree_window(seen):
            return tree_window(self.obs) == tree_window(trigger)
        if tree_window(self.obs) != tree_window(seen):
            return True
        if [point_state(self.obs, x, y) for x, y in points] != [point_state(seen, x, y) for x, y in points]:
            return True
        chosen = consent_choice(answer, seen) if picks_accept(answer, seen) else None
        return bool(chosen) and consent_key(answer, chosen, self.obs) != consent_key(answer, chosen, seen)

    def consent_guard(self, answer, obs):
        guarded = least_sharing(answer, obs)
        if guarded is not answer:
            log_event(
                "consent_override",
                run_id=self.result["run_id"],
                chosen=answer.get("label"),
                used=guarded["label"],
            )
        return guarded

    async def model_loop(self):
        waits = 0
        bad_points = 0
        focus_refusals = 0
        retry_after_refusal = False
        repeat_warned = False
        noted_cycles = set()
        key_refused = None  # the (key, field) the previous answer was held back for
        wait_screen = None  # the screen when the model began waiting
        still_noted = None  # the NOTHING_CHANGED note, while it stands for the next answer
        behind_noted = None  # the LISTED_AGAIN note, likewise
        held = {}  # len(self.trace): clicks by point held there for a look again
        verify_done = None  # why a done must pass the goal check (set by a note), cleared by a step
        key_notes = 0
        denied_at = None  # len(self.trace) when the goal check last said "not achieved"
        while True:
            try:
                answer = await self.model()
            finally:
                self.check_plan()  # an Esc while the model was asked is the person's stop (Codex)
            if still_noted is not None:
                if still_noted in self.history:
                    self.history.remove(still_noted)  # the note was for that one answer (Codex)
                still_noted = None
            if behind_noted is not None:
                if behind_noted in self.history:
                    self.history.remove(behind_noted)
                behind_noted = None
            if answer["done"] and verify_done:
                # Done after "the screen is the same", or right after a held click, with no step
                # run since: the goal check decides, on the screen as it is now (Codex).
                await self.refresh(self.model_include())
                if not await self.goal_achieved(verify_done):
                    raise CoreError("NO_PROGRESS")
                return
            if answer["done"]:
                if denied_at is not None and denied_at == len(self.trace) and not await self.goal_achieved():
                    # The goal check said "not achieved" and no step has been carried out since (a
                    # refused one does not count): ask it again rather than take the model's word.
                    raise CoreError("NO_PROGRESS")
                return
            if not answer["action"]:
                # Not done and nothing to do yet: usually a sheet or dialog still opening (seen with
                # Preview's Export sheet). Look again a moment later, at most twice in a row.
                key_refused = None  # a wait is an answer too: the key exemption was for the next one
                waits += 1
                note = answer.get("observation")
                log_event("model_waiting", run_id=self.result["run_id"], observation=note)
                if waits > 2:
                    # shotcut-trim-sonnet-7, arm C learning: the export had started (the task was
                    # done) and the model kept waiting for the job; the run failed and no skill was
                    # learned. As at the repeat guard, the goal check decides before giving up.
                    await self.refresh(self.model_include())  # judge the screen as it is now (Codex)
                    achieved = await self.goal_achieved(WAITED)
                    if achieved:
                        return
                    raise CoreError("INVALID_MODEL_ACTION")
                if waits == 1:
                    # Tell the model the next screenshot is current. Without this it kept waiting
                    # for a click that had simply missed (a context-menu item in arm A).
                    self.history.append(LOOKED_AGAIN)
                    wait_screen = self.obs
                await asyncio.sleep(0.7)
                await self.refresh(self.model_include())
                if waits == 2 and wait_screen is not None and screen_still(wait_screen, self.obs):
                    # shotcut-trim-sonnet-7 and -8: after Trim Clip Out, which Shotcut shows nowhere
                    # ("Total Duration" still read 10 s), the model waited three times and the run
                    # failed. Say so, about the very screen it gets next (Codex).
                    still_noted = NOTHING_CHANGED
                    self.history.append(still_noted)
                    verify_done = STILL_DONE
                continue
            waits = 0
            proposed = answer  # as the model gave it, before the consent rule
            if self.options["arm"] != PURE:
                answer = self.consent_guard(answer, self.obs)
            await self.focus_for_gate(answer)
            # Arm A's tree serves the safety gate only, so it never decides this note. The note is
            # advice: told once, a model that presses the same key into the same field right away
            # means it (a shortcut recorder field takes a bare key on purpose; Codex). Each new
            # key and field gets its own note, up to KEY_NOTES_MAX, apart from the retry budget.
            typed = self.options["arm"] != PURE and key_into_field(answer, self.obs, self.caret_field)
            if typed and key_refused and typed == key_refused[0]:
                # About to honor the exemption: look again, the field may have changed meanwhile.
                await self.refresh(self.model_include())
                tree = self.obs.get("ax_tree_json")
                again = tree and key_into_field(answer, self.obs, self.caret_field)
                roots = {n.get("role") for n in (tree or {}).get("nodes") or []}
                windowed = bool(roots & {"AXWindow", "AXSheet"})
                cut = tree and tree.get("truncated")
                if not windowed or (cut and not (again and keyboard_field(self.obs))):
                    # Where the key would go is unknown: no window read, or a cut tree without a
                    # focused field to show it (Codex).
                    raise CoreError("INVALID_MODEL_HOTKEY")
                typed = again
            if typed:
                pair = (typed, field_identity_now(self.obs, self.caret_field))
                if pair != key_refused:
                    key_refused = pair
                    key_notes += 1
                    if key_notes > KEY_NOTES_MAX:
                        raise CoreError("INVALID_MODEL_HOTKEY")
                    log_event(
                        "key_into_field_refused", run_id=self.result["run_id"], key=typed[0], field=typed[1]
                    )
                    self.history.append(KEY_INTO_FIELD_NOTE.format(key=typed[0], field=typed[1]))
                    continue
                log_event("key_into_field_sent", run_id=self.result["run_id"], key=typed[0], field=typed[1])
            key_refused = None  # the exemption is for the very next answer only
            hotkey_note = None
            try:
                if answer["action"] == "scroll" and not (answer.get("dx") or answer.get("dy")):
                    raise CoreError("INVALID_MODEL_SCROLL")  # the daemon refuses a scroll of no distance
                if answer["action"] == "type" and not has_text(answer):
                    # full-haiku-38, App Shortcuts, arm C learning: "type" with nothing, in the
                    # shortcut field. The run ended MISSING_TEXT and both replays had no skill.
                    raise CoreError("INVALID_MODEL_TYPE")
                if leaving := leaves_app(answer):
                    hotkey_note = LEAVES_APP_NOTE.format(combo=leaving[0], what=leaving[1])
                    raise CoreError("INVALID_MODEL_HOTKEY")
                pure = self.options["arm"] == PURE
                aimed = None if pure else menu_scroll_target(answer, self.obs)
                target = aimed or model_target(answer, self.obs, pure)
            except CoreError as exc:
                # A point outside the window or in mixed units (x a fraction, y in pixels) is never
                # clipped to an edge and clicked. Ask once more before giving up.
                if str(exc) not in ASK_AGAIN or bad_points >= 1:
                    raise
                bad_points += 1
                log_event(
                    "invalid_point_retry",
                    run_id=self.result["run_id"],
                    reason=str(exc),
                    x=answer.get("x"),
                    y=answer.get("y"),
                    ax_id=answer.get("ax_id"),
                )
                if str(exc) == "INVALID_MODEL_SCROLL":
                    self.history.append(SCROLL_WITHOUT_DISTANCE)
                elif str(exc) == "INVALID_MODEL_TYPE":
                    self.history.append(TYPE_WITHOUT_TEXT)
                elif str(exc) == "INVALID_MODEL_HOTKEY":
                    self.history.append(hotkey_note)
                continue
            points = self.click_points(answer, target)
            if (
                self.options["arm"] != PURE
                and answer["action"] in CLICK_ACTIONS
                and (
                    (target.signal == "vlm" and not trusted_control(answer, target.node))
                    # the consent rule may decide otherwise now, or its rewrite may be stale (Codex)
                    or picks_accept(proposed, self.obs)
                    # an answer after a hold, by number too: its look may already be old (Codex)
                    or len(self.trace) in held
                )
                and (trigger := await self.look_was_behind(proposed, points)) is not None
            ):
                # The click is not sent. Asked again on a full fresh look; a done next must pass
                # the goal check. A third time the look is behind, the run stops rather than send
                # a click no look has confirmed (Codex).
                if held.get(len(self.trace), 0) >= HOLDS_PER_STEP:
                    raise CoreError("LOOK_BEHIND")
                held[len(self.trace)] = held.get(len(self.trace), 0) + 1
                log_event("look_behind", run_id=self.result["run_id"], label=answer.get("label"))
                seen = self.obs
                await self.refresh(self.model_include())
                for _ in range(BEHIND_READS - 1):
                    # The full look must not be older than the read that held the click (Codex: it
                    # came back with the old pane, and the next answer chose from that).
                    if self.moved_on(trigger, seen, points, proposed):
                        break
                    await asyncio.sleep(BEHIND_STEP_S)
                    await self.refresh(self.model_include())
                else:
                    if not self.moved_on(trigger, seen, points, proposed):
                        raise CoreError("LOOK_BEHIND")
                self.check_plan()
                behind_noted = LISTED_AGAIN
                self.history.append(behind_noted)
                verify_done = HELD_DONE
                continue
            if self.options["arm"] != PURE and answer["action"] == "click" and not target.node:
                if control := coordinate_control(target, self.obs):
                    target.node = control
                    if control["role"] in TOGGLES:
                        target.x, target.y = center(control["frame"])
            if answer is not proposed and answer.get("dismiss") and target.node is not None:
                hit = element_at(self.obs, target.x, target.y)
                if hit is None or not same_element(hit, target.node):
                    # The consent rule's refusal must be what its click hits (Codex: a smaller Allow
                    # over Reject's center). Never a click that may grant what the rule refused.
                    raise CoreError("CONSENT_REFUSAL_COVERED")
            index = len(self.result["steps"]) + 1
            step = answer | {"step_id": f"s{index}"}
            before = self.obs
            move = self.model_move(step, target, before, index, answer["risk_level"])
            previous = self.trace[-1] if self.trace else None
            # After a look again, the last step's hash is of a screen older than this look, and the
            # screen has changed since that step: neither the hash nor the repeat guard applies
            # (Codex).
            fresh_look = len(self.trace) in held
            # Not a repeat when the look again shows other controls than the last step began with,
            # in the page, sheet or dialog that holds the target (the next page's own "Next"); a
            # countdown ticking, or another tab's title, is not that (Codex).
            changed = fresh_look and (
                previous is None
                or owner_state(previous.observation, previous.target.node) != owner_state(before, target.node)
            )
            entry = Trace(
                move.step,
                before,
                target,
                before_hash=previous.post_hash if previous and not fresh_look else None,
            )
            if not retry_after_refusal and not changed and (reason := self.repeat_reason(entry)):
                log_event(
                    "repeat_blocked", run_id=self.result["run_id"], step_id=step["step_id"], reason=reason
                )
                if await self.goal_achieved():
                    return
                denied_at = len(self.trace)
                if repeat_warned:
                    raise CoreError("NO_PROGRESS")
                # check-2, Finder: Cmd+C twice. The copy does not show, the guard stopped the run,
                # and the model never opened Archive. Say so once, then stop at the next repeat.
                repeat_warned = True
                self.history.append(repeat_note(answer))
                continue
            # Advisory only (Codex, fifth review): Shift+Down then Cmd+C, twice, grows a selection
            # the tree does not show. The model is told once per cycle; the step budget bounds it.
            cycle = self.cycle_length(entry)
            noted = None
            if cycle and (key := repr([t.signature() for t in self.trace[-cycle:]])) not in noted_cycles:
                noted = key, cycle_note(self.trace[-cycle:])
            retry_after_refusal = False
            try:
                entry.post_hash = await self.execute(move, "vlm", target.signal)
                verify_done = None  # a step ran since the note
            except CoreError as exc:
                if str(exc) != "FOCUS_CHANGED" or step["action"] != "type":
                    raise
                focus_refusals += 1
                if focus_refusals >= 2:
                    raise
                self.history.append("Typing was refused. Nothing was typed. Click the text field first.")
                retry_after_refusal = True
                await self.refresh(self.model_include())
                continue
            entry.after = self.obs
            self.trace.append(entry)
            if noted:
                noted_cycles.add(noted[0])
                self.history.append(noted[1])
                log_event("cycle_noted", run_id=self.result["run_id"], step_id=step["step_id"], length=cycle)
            # The warning is for a repeat right after a repeat. fix38-check-1, Preview resize arm B:
            # Cmd+A twice in the Width field (skipped, noted) and, four steps later, Cmd+A twice in
            # the Export sheet ended the run, though it had moved on in between.
            repeat_warned = False
            if not answer["dismiss"]:
                self.progress += 1

    async def perform(self, initial=None, interactive=False):
        if self.session is None or self.session.lost.is_set():
            raise CoreError("NO_DAEMON")
        await self.session.halo("thinking")
        include = ["ax_tree"] if self.options["arm"] == COMPILED else self.model_include()
        first = initial or await self.session.observe(include)
        if (wanted := self.options.get("bundle_id")) and first.get("bundle_id") != wanted:
            # Another app came forward after setup. Wait briefly; never show it to the model.
            deadline = time.monotonic() + APP_WAIT_S
            while first.get("bundle_id") != wanted and time.monotonic() < deadline:
                await asyncio.sleep(0.25)
                first = await self.session.observe(include)
            if first.get("bundle_id") != wanted:
                log_event(
                    "wrong_app", run_id=self.result["run_id"], expected=wanted, found=first.get("bundle_id")
                )
                raise CoreError("WRONG_APP")
        self.observe(first)
        if tracker := getattr(self.session, "stuck", None):
            now = time.monotonic()
            episode = tracker.recent(self.bundle, now)
            self.track_overlap(episode)
            if interactive and episode:
                self.pending_stuck = episode.context(now)
        o = self.options
        self.memory = self.store.recall(self.bundle, o["prompt"]) if memory_enabled() else []
        if o["arm"] == COMPILED:
            explicit = bool(o.get("skill_id"))
            item = self.store.lookup(self.bundle, o.get("skill_id") or o["task_id"], explicit)
            if not item and not explicit and (interactive or o.get("match_skill")):
                item = self.store.match(self.bundle, o["prompt"], self.obs.get("window_title"))
                if item:
                    values = bind_parameters(item[0], item[1].get("defaults", {}), o["prompt"])
                    log_event(
                        "skill_match",
                        run_id=self.result["run_id"],
                        skill_id=item[0]["skill_id"],
                        parameters=values,
                    )
                    if values is None:
                        # Similar wording, but a value we cannot place: replaying the old value
                        # would do the wrong thing, so learn this request from scratch.
                        item = None
                    else:
                        o["parameters"] = values | (o.get("parameters") or {})
            if item:
                self.skill_origin = item[0].get("page_origin")
                self.replaying_skill = True
                self.result["skill_id"] = item[0]["skill_id"]
                if initial:
                    await self.refresh(["ax_tree"])
                await self.settle_tree(["ax_tree"], wait_for_page=True)
                await SkillExecutor(self, *item).replay()
                return
            if explicit:
                raise CoreError("SKILL_NOT_FOUND")
            include = self.model_include()
            if not (self.obs.get("window_b64") and self.obs.get("crop_b64")):
                # A sparse first AX look already counts toward the three tries.
                # Its retry can collect the images needed for the cold run too.
                if (initial and initial.get("ax_tree_json") is None) or not sparse(self.obs):
                    await self.refresh(include)
        # Chrome builds a page's tree a few seconds after it opens: without this wait the first
        # model call saw no page controls (24 of 27 first calls in fixes-haiku-20) and clicked
        # by coordinates, so the compiled skill learned that step without a selector.
        await self.settle_tree(include, wait_for_page=True)
        o["unseen_workflow"] = self.store.lookup(self.bundle, o["task_id"]) is None
        await self.model_loop()
        if o["arm"] == COMPILED and self.trace:
            skill, defaults = compile_trace(o["task_id"], o["prompt"], self.trace, o.get("parameters"))
            skill["skill_id"] = self.store.available_skill_id(skill["skill_id"])
            context = {"defaults": defaults, "dialogs": {}, "dismiss_if_present": {}}
            if (self.obs.get("ax_tree_json") or {}).get("nodes"):
                context["end_dialogs"] = list(dialogs(self.obs))
            entries = compress(self.trace)
            for i, (step, entry) in enumerate(zip(skill["steps"], entries, strict=True)):
                before = dialogs(entry.observation)
                key = step["step_id"]
                context["dialogs"][key] = list(before)
                pointer = {}
                if step["action"] in POINTER:
                    following = entries[i + 1] if i + 1 < len(entries) else None
                    pointer = learn_pointer(context, key, step, entry, following)
                learn_typing(context, key, entry)
                node = entry.target.node
                selector = step.get("ax_selector") or pointer
                if step["action"] == "click" and selector.get("role"):
                    # Use the last observation before the next action, including model waits.
                    settled = entries[i + 1].observation if i + 1 < len(entries) else self.obs
                    actual = toggle_state(match_ax(selector, settled))
                    if actual is not None and (
                        selector["role"] in TOGGLES or (node and actual != toggle_state(node))
                    ):
                        context.setdefault("toggle_states", {})[key] = actual
                if node and node["role"] == "AXTextArea" and node.get("frame"):
                    word = (entry.target.x, entry.target.y) != center(node["frame"])
                    context.setdefault("text_area_points", {})[key] = word
                    if word:
                        context.setdefault("text_area_offsets", {})[key] = text_offset(entry.target, node)
                if entry.action.get("dismiss") and entry.after:
                    disappeared = before - dialogs(entry.after)
                    if disappeared:
                        context["dismiss_if_present"][key] = list(disappeared)
            self.store.save(skill, o["task_id"], context)
            self.result.update(compiled=True, skill_id=skill["skill_id"])

    def track_overlap(self, episode):
        if episode and (episode.end is None or episode.end >= self.start):
            self.overlapping_stuck = episode

    def finish(self, error=None):
        self.result.update(ok=error is None, error=error)
        self.usage["total_latency_ms"] = (time.monotonic() - self.start) * 1000
        self.usage["price_unknown"] = self.price_unknown
        RunResult.model_validate(self.result)
        self.store.log_run(self.result, self.bundle, self.price_unknown)
        if self.bundle and memory_enabled():
            if self.overlapping_stuck:
                self.stuck_line = self.overlapping_stuck.memory_line(
                    self.options["prompt"], self.result["steps"], self.result["ok"]
                )
            quirks = self.stuck_line or ""
            if self.usage["heals"]:
                quirks += " Repaired a changed interface."
            self.store.episode(
                self.bundle,
                self.obs.get("window_title"),
                self.options["prompt"],
                quirks.strip(),
                error or "Completed " + ", ".join(s["label"] for s in self.result["steps"]),
            )
        return self.result
