"""AX numbering, image marks and projection between pixels and global points."""

import base64
import io
import re
from collections import deque
from dataclasses import dataclass

import imagehash
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont

from handiwork_core.contracts import CoreError

INTERACTIVE = {
    "AXButton",
    "AXMenuItem",
    "AXMenuBarItem",
    "AXTextField",
    "AXTextArea",
    "AXCheckBox",
    "AXRadioButton",
    "AXPopUpButton",
    "AXLink",
    "AXTab",
    # fix-2, App Shortcuts: with no number for the arrow beside "Preview", the model clicked
    # where it guessed the arrow was and hit the Add button under the list.
    "AXDisclosureTriangle",
    # Codex: an editable combo box had no number, so what typing would replace in it (its
    # selected text) never reached the model. The core already treats it as a text input.
    "AXComboBox",
}
POINTER = {"click", "double_click", "right_click", "scroll"}
DESTRUCTIVE = re.compile(
    r"\b(delet\w*|trash|eras\w*|remov\w*|discard\w*|send\w*|sent|submit|pay\w*|purchas\w*|buy|"
    r"overwrit\w*|replac\w*|"
    # "Empty Trash" empties something; "empty area" is only a place to click.
    r"empt(?:y|ies|ied|ying)\s+(?:the\s+)?(?:trash|bin|recycl\w*|cache\w*|folder|mailbox|junk|spam|deleted\w*|cart)|"
    r"reformat\w*|format(?: the| a)? (?:disk|drive|volume)|rm|unlink|rmdir)\b",
    re.I,
)
# What hit-testing returns in place of the control that holds it, the controls, and the plain
# wrappers that may sit between (RecordedTarget.parts, .controls and .maxWrappers in the daemon).
PART_ROLES = {"AXStaticText", "AXImage", "AXHeading"}
CONTROL_ROLES = {
    "AXButton",
    "AXMenuItem",
    "AXMenuBarItem",
    "AXCheckBox",
    "AXRadioButton",
    "AXPopUpButton",
    "AXLink",
    "AXTab",
    "AXDisclosureTriangle",
    "AXSwitch",
}
PART_WRAPPERS = 3


def enclosing_control(above):
    """The control a part sits in, as a node {"role", "title"[, "description"]}, from (role, name)
    pairs nearest first, or (role, name, node) with the ancestor itself: its parent, or the first
    control above up to three unnamed AXGroups. None when there is none, or it has no name and no
    identifier. "Confirm" inside a button named "Delete draft" is a click on Delete draft (Gemini
    reviews); its role lets risk_for keep its exemptions (Toggle Replace). An unnamed icon button
    with the id delete_account counts by that id (ninth Gemini review)."""
    for entry in list(above)[: PART_WRAPPERS + 1]:
        role, name = entry[0], entry[1]
        if role in CONTROL_ROLES:
            node = entry[2] if len(entry) > 2 else None
            return as_control(role, name, node) if name or (node or {}).get("identifier") else None
        if role != "AXGroup" or name:
            return None
    return None


def as_control(role, name, node=None):
    """A control as risk_for judges one clicked directly: with the ancestor at hand, its title and
    description apart, so a description ending in "..." does not exempt a title "Replace All"
    (seventh Gemini review); otherwise by its one name."""
    if node is None:
        return {"role": role, "title": name}
    title, description = (str(node.get(k) or "").strip() for k in ("title", "description"))
    # Its identifier too: a button "OK" with the id delete_account (eighth Gemini review).
    return {"role": role, "title": title, "description": description, "identifier": node.get("identifier")}


def held_by_control(node):
    """A clicked node that says what it does only through the control it sits in: text, an image
    or a heading, or an unnamed wrapper (the padding of a card inside a link; fourth Gemini
    review)."""
    role = (node or {}).get("role")
    unnamed = not full_name(node or {})  # blank names count as none (seventh Gemini review)
    return role in PART_ROLES or (role == "AXGroup" and unnamed)


def control_risk(control):
    """risk_for of a click on an enclosing control, judged by its attributes and role, each on its
    own: its title and description joined into one label would lose a Replace exemption that one of
    them earns ("Toggle Replace" described "Show find"; ninth Gemini review)."""
    return risk_for({"action": "click"}, control) if control else "safe"


TEXT_EDITORS = {"AXTextField", "AXTextArea", "AXSearchField", "AXSecureTextField"}


def word_tokens(text):
    """The words of `text`, lowercased: its runs of letters and digits (the daemon's tokens)."""
    return re.findall(r"[^\W_]+", str(text or "").lower())


def covers(name, node):
    """Whether a control's name says everything `node` says: every word of its title, description
    and value is a word of the name (the daemon's RecordedTarget.covers)."""
    said = " ".join(str(node.get(k) or "") for k in ("title", "description", "value"))
    return set(word_tokens(said)) <= set(word_tokens(name))


EDITOR_REACH = 8


def full_name(node):
    """A node's title and description, each trimmed, blank ones and a description that repeats the
    title left out (the daemon's fullName): a control named "OK" may be described "Delete account"
    (sixth Gemini review)."""
    title, description = (str(node.get(k) or "").strip() for k in ("title", "description"))
    if description.casefold() == title.casefold():
        description = ""
    return " ".join(t for t in (title, description) if t)


def judged_as(hit, above):
    """What a click on `hit` activates, as a node, from (role, name) pairs of its ancestors nearest
    first (the daemon's RecordedTarget.judged); None when it is judged as itself. Text, an image or
    an unnamed group goes up to the nearest control or text editor above it: in a text editor, with
    no control nearer, it is a click in that editor, whose text is what was typed (a "Delete
    attachment" button in a message body is still that button; sixth Gemini review). Inside a
    named control whose name covers its words it is a click on that control, judged by the
    control's name and role: text "Toggle Replace" inside the button "Toggle Replace" keeps that
    button's exemption (fifth Gemini review)."""
    above = list(above)
    unnamed_group = hit.get("role") == "AXGroup" and held_by_control(hit)
    if hit.get("role") in {"AXStaticText", "AXImage"} or unnamed_group:
        for entry in above[:EDITOR_REACH]:
            role, name = entry[0], entry[1]
            if role in CONTROL_ROLES:
                break
            if role in TEXT_EDITORS:
                return {"role": role, "title": name or ""}
    control = enclosing_control(above[: PART_WRAPPERS + 1]) if held_by_control(hit) else None
    return control if control and covers(full_name(control), hit) else None


def nodes(obs):
    return (obs.get("ax_tree_json") or {}).get("nodes", [])


def visible_nodes(obs):
    return [
        n
        for n in nodes(obs)
        if n.get("enabled", True) and n.get("frame") and n["frame"]["w"] > 0 and n["frame"]["h"] > 0
    ]


def modifier_count(node):
    """Shift, Option and Control in a menu item's shortcut, or None when the daemon sent none."""
    mask = node.get("menu_modifiers")
    return None if mask is None else bin(mask & 0b111).count("1")


def holds_command(node):
    """The item's shortcut includes Command (bit 8 of the AX modifier mask means "no Command")."""
    mask = node.get("menu_modifiers")
    return mask is not None and not mask & 8


def menu_alternates(obs):
    """Menu items macOS shows only while a modifier key is held ("Move Item Here" under Option).
    Accessibility lists each one at the exact frame of the item it replaces, so a click at that
    point picks the visible item instead. Of the items at one place, the visible one has the
    fewest shortcut modifiers, then no Command: System Settings' hot corner menu lists
    " Lock Screen" beside "⌘ Lock Screen" and fourteen more. Without shortcuts the first listed
    counts as visible, which is Finder's order but not TextEdit's: it lists Save As…
    (Option-Shift-Cmd-S) before Duplicate. Disabled items count as the visible one too.
    A nameless item at the same place never wins: that menu also listed a separator at the
    frame of each item after it, which hid Lock Screen (demo-rec-3)."""
    places = {}
    for n in nodes(obs):
        if n["role"] == "AXMenuItem" and n.get("frame"):
            f = n["frame"]
            places.setdefault((n.get("parent"), f["x"], f["y"], f["w"], f["h"]), []).append(n)
    hidden = set()
    for group in places.values():
        if len(group) < 2:
            continue
        named = [n for n in group if (n.get("title") or n.get("description") or "").strip()] or group
        visible = named[0]
        counts = [modifier_count(n) for n in named]
        if None not in counts:
            ranks = [(count, holds_command(n)) for count, n in zip(counts, named, strict=True)]
            if ranks.count(min(ranks)) == 1:
                visible = named[ranks.index(min(ranks))]
        hidden.update(id(n) for n in group if n is not visible)
    return [n for n in nodes(obs) if id(n) in hidden]


MODIFIER_NAMES = ((4, "Control"), (2, "Option"), (1, "Shift"))


def menu_shortcut(node):
    """A menu item's shortcut as people write it, such as Option+Shift+Cmd+S, or None."""
    key, mask = node.get("menu_key"), node.get("menu_modifiers")
    if not key or mask is None:
        return None
    names = [name for bit, name in MODIFIER_NAMES if mask & bit]
    if not mask & 8:
        names.append("Cmd")
    return "+".join([*names, key.upper() if len(key) == 1 else key])


LISTS = {"AXList", "AXOutline", "AXTable"}
TYPED_ROLES = {"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"}


def option_focus(field, obs):
    """A combobox keeps keyboard focus in its input while AX reports the highlighted option of the
    list the input controls (VS Code's Quick Open). Count that only for a list named like the field."""
    name = (field.get("title") or field.get("description") or "").strip()
    focused = [n for n in nodes(obs) if n.get("focused") and n.get("role") != "AXWindow"]
    if not name or len(focused) != 1 or focused[0]["role"] in TYPED_ROLES:
        return False
    return any(
        n["role"] in LISTS and (n.get("title") or n.get("description") or "").strip() == name
        for n in ancestors(focused[0], obs)
    )


def spin_box_field(obs):
    """The text field inside the focused spin box, or None.

    A Qt spin box (QAbstractSpinBox: Shotcut's player position) reports keyboard focus on itself,
    an AXIncrementor, while the text field inside it takes the keys. shotcut-trim-sonnet-6: the
    replays clicked that field and stopped with FOCUS_CHANGED, because the field never reported
    focus; the learning runs had typed into it (the daemon reads the spin box as editable).
    """
    focused = [n for n in nodes(obs) if n.get("focused") and n.get("role") != "AXWindow"]
    if len(focused) != 1 or focused[0]["role"] != "AXIncrementor":
        return None
    box = focused[0].get("idx")
    if box is None:
        return None  # no index: every parentless field would pass for its child (Codex)
    inside = [n for n in nodes(obs) if n.get("parent") == box and n["role"] == "AXTextField"]
    if len(inside) != 1 or not subtree_complete(focused[0], obs):
        return None
    return inside[0]


def subtree_complete(node, obs):
    """Whether the tree lists all of a node's descendants: only when it was not cut. The daemon's
    walker reads a node's siblings before its children, so even a later node outside the box can
    follow a cut among the box's own children (Codex). Shotcut's trees are well under the limit."""
    return not (obs.get("ax_tree_json") or {}).get("truncated")


def spin_box_owner_matches(selector, field, obs):
    """A selector learned on the text field of a spin box matches only a field of a spin box with
    the same name, however the field reports focus (Codex: the Duration box's field, reporting
    focus itself, passed for the Current position field)."""
    roles = (selector or {}).get("ancestor_roles") or []
    if not roles or roles[0] != "AXIncrementor":
        return True
    titles = selector.get("ancestor_titles") or [None]
    parent = field.get("parent")
    box = next((n for n in nodes(obs) if parent is not None and n.get("idx") == parent), None)
    return bool(box) and box.get("role") == "AXIncrementor" and (titles[0] or "") == (box.get("title") or "")


def owned_spin_box_field(selector, obs):
    """The focused spin box's field, when the selector was learned on the field of a spin box of
    the same name (Codex: a selector learned under "Current position" matched the field of
    "Duration" once the first box was gone, and the replay typed over the duration)."""
    field = spin_box_field(obs)
    roles = (selector or {}).get("ancestor_roles") or []
    if field is None or not roles or roles[0] != "AXIncrementor":
        return None
    titles = selector.get("ancestor_titles") or [None]
    box = next((n for n in nodes(obs) if n.get("idx") == field.get("parent")), {})
    return field if (titles[0] or "") == (box.get("title") or "") else None


# Where a key with no modifier is typed as text rather than taken as a shortcut.
KEY_FIELDS = TYPED_ROLES | {"AXSecureTextField"}


def option_owner(obs):
    """The text box that keeps the keys while AX reports the highlighted option of its list as
    focused (VS Code's Quick Open), when exactly one is named like that list."""
    owners = [n for n in nodes(obs) if n.get("role") in TYPED_ROLES and option_focus(n, obs)]
    return owners[0] if len(owners) == 1 else None


def keyboard_field(obs):
    """The text input that receives typed keys: a focused text input, a focused spin box's, or the
    text box of a combobox whose highlighted option reports focus. A focused spin box whose field
    cannot be told (a cut tree) is itself the answer: keys go into it, whichever its field (Codex)."""
    field = next(
        (n for n in nodes(obs) if n.get("focused") and n.get("role") in KEY_FIELDS),
        None,
    )
    if field or (field := spin_box_field(obs) or option_owner(obs)):
        return field
    focused = [n for n in nodes(obs) if n.get("focused") and n.get("role") != "AXWindow"]
    return focused[0] if len(focused) == 1 and focused[0]["role"] == "AXIncrementor" else None


# Line feed, carriage return, and ETX (the keypad Enter character, which AppKit takes as a
# newline too): the daemon presses Return for each.
NEWLINES = ("\n", "\r", "\x03")

# Control characters a model may send as a key's name (Codex: a hotkey "\r" passed both Return
# checks as an unknown name, and the daemon posted the character, which Cocoa takes as a newline).
CONTROL_KEYS = {
    "\r": "return", "\n": "return", "\r\n": "return", "\x03": "return", "\t": "tab", "\x1b": "escape",
}


def canonical_key(key):
    """A key's wire name: control characters and a literal space become the named key."""
    if not isinstance(key, str):
        return key
    if key in CONTROL_KEYS:
        return CONTROL_KEYS[key]
    return "space" if key == " " else key


def presses_return(step):
    """A hotkey that presses Return however its key is spelled, or Ctrl+M or Ctrl+J, with or
    without Shift: a carriage return and a line feed, on which a shell runs its command line (zsh
    and bash bind both to accept-line; Codex)."""
    if step.get("action") != "hotkey":
        return False
    key = (canonical_key(step.get("key")) or "").casefold()
    mods = {"ctrl" if m.casefold() == "control" else m.casefold() for m in step.get("modifiers") or []}
    return key in {"return", "enter"} or ("ctrl" in mods and mods <= {"ctrl", "shift"} and key in {"m", "j"})


def types_return(step):
    """A type step whose text holds a line break: the daemon presses Return for it."""
    text = step.get("text")
    return step.get("action") == "type" and isinstance(text, str) and any(c in text for c in NEWLINES)


def numbered(node):
    """Controls, plus named items a window opens: Finder's file and folder icons are AXImage
    nodes that offer AXOpen, while its decorative sidebar images offer no action."""
    if node["role"] in INTERACTIVE:
        return True
    return (
        node["role"] == "AXImage"
        and "AXOpen" in (node.get("actions") or [])
        and bool(node.get("title") or node.get("description"))
    )


# Containers that clip what they hold: a control outside one of these is not on screen even
# though accessibility still reports it (a long Settings pane, a pop-up menu longer than the screen).
CLIPPING = {"AXScrollArea", "AXMenu", "AXSheet", "AXWindow"}


def out_of_view(node, by_index):
    """Where the node's center lies outside a clipping container it sits in ("above", "below",
    "left", "right"), or None when it is in view. The menu bar is always in view."""
    if node["role"] == "AXMenuBarItem":
        return None
    f = node["frame"]
    cx, cy = f["x"] + f["w"] / 2, f["y"] + f["h"] / 2
    current, hops = node, 0
    while (parent := by_index.get(current.get("parent", -1))) is not None and hops < 64:
        clip = parent.get("frame")
        if parent["role"] in CLIPPING and clip and clip["w"] > 0 and clip["h"] > 0:
            if cy > clip["y"] + clip["h"] + 1:
                return "below"
            if cy < clip["y"] - 1:
                return "above"
            if cx > clip["x"] + clip["w"] + 1:
                return "right"
            if cx < clip["x"] - 1:
                return "left"
            if parent["role"] == "AXMenu":
                break  # a menu floats above its window (Chrome's app menu hangs below it)
        current, hops = parent, hops + 1
    return None


ROW_LISTS = {"AXOutline", "AXTable", "AXList"}
ROW_TEXTS = {"AXStaticText", "AXUnknown", "AXHeading"}


def label_text(node):
    """A node's name, or for a text its words: a Settings sidebar row reads "Menu Bar" only in its value."""
    text = node.get("title") or node.get("description")
    if not text and node["role"] == "AXStaticText":
        text = node.get("value")
    return str(text or "").strip()


def row_labels(obs, by_index=None):
    """The text of each list row that holds no control of its own, one per row.

    System Settings' sidebars are rows of text, the sidebar of its Keyboard Shortcuts sheet too
    ("Application shortcuts"). With no number the model guessed a row's place from the screenshot
    and clicked the row above it eleven times (adv-3, App Shortcuts). A row with a field, checkbox
    or button keeps that control's number instead (Finder's list view names files in a field).
    """
    if by_index is None:
        by_index = {n.get("idx"): n for n in nodes(obs)}

    def row_of(node, hops):
        current = node
        for _ in range(hops):
            parent = by_index.get(current.get("parent", -1))
            if parent is None:
                return None
            if parent["role"] == "AXRow":
                holder = by_index.get(parent.get("parent", -1))
                return parent if holder and holder["role"] in ROW_LISTS else None
            if parent["role"] not in {"AXCell", "AXGroup"}:
                return None
            current = parent
        return None

    controlled = {id(row) for n in nodes(obs) if numbered(n) and (row := row_of(n, 4))}
    labels = {}
    for n in visible_nodes(obs):
        if n["role"] in ROW_TEXTS and label_text(n) and (row := row_of(n, 3)) and id(row) not in controlled:
            labels.setdefault(id(row), n)
    return {id(n) for n in labels.values()}


def row_text(node, obs, by_index=None):
    """The words of the list row a control sits in: the arrow beside "Preview" in Keyboard
    Shortcuts' App Shortcuts list is named only NSOutlineViewDisclosureButtonKey."""
    if by_index is None:
        by_index = {n.get("idx"): n for n in nodes(obs)}
    row, current = None, node
    for _ in range(3):
        parent = by_index.get(current.get("parent", -1))
        if parent is None or parent["role"] not in {"AXCell", "AXGroup", "AXRow"}:
            break
        if parent["role"] == "AXRow":
            row = parent
            break
        current = parent
    if row is None:
        return ""
    for n in nodes(obs):
        if n is node or n["role"] not in ROW_TEXTS or not label_text(n):
            continue
        current, hops = n, 0
        while (parent := by_index.get(current.get("parent", -1))) is not None and hops < 3:
            if parent is row:
                return label_text(n)
            current, hops = parent, hops + 1
    return ""


def out_of_view_controls(obs, by_index=None, labels=None):
    """Every numbered control scrolled out of view, with the direction to scroll: (node, side)."""
    if by_index is None:
        by_index = {n.get("idx"): n for n in nodes(obs)}
    if labels is None:
        labels = row_labels(obs, by_index)
    return [
        (n, side)
        for n in visible_nodes(obs)
        if (numbered(n) or id(n) in labels) and (side := out_of_view(n, by_index))
    ]


def scrolled_away(obs):
    """The out-of-view controls that have a name to tell the model."""
    return [(n, side) for n, side in out_of_view_controls(obs) if label_text(n)]


def table(obs, *, reveal=False):
    by_index = {n.get("idx"): n for n in nodes(obs)}
    labels = row_labels(obs, by_index)
    hidden = {id(n) for n in menu_alternates(obs)}
    # Unnamed ones too: Settings' show-recents checkbox has only an identifier, and one at y=-90 kept
    # its number (demo-rec-2), so the model clicked above the pane.
    hidden |= {id(n) for n, _ in out_of_view_controls(obs, by_index, labels)}
    controls = [n for n in visible_nodes(obs) if (numbered(n) or id(n) in labels) and id(n) not in hidden]
    if reveal:
        controls.extend(
            n for n in visible_nodes(obs)
            if (n["role"] == "AXMenuButton" or collapsed_row(n)) and not out_of_view(n, by_index)
        )
    return dict(enumerate(controls, 1))


def collapsed_row(node):
    return node["role"] == "AXRow" and (
        node.get("expanded") is False or "AXExpand" in (node.get("actions") or [])
    )


def ancestors(node, obs, by_index=None):
    if by_index is None:
        by_index = {n.get("idx"): n for n in nodes(obs)}
    chain = []
    while len(chain) < 5 and (parent := by_index.get(node.get("parent", -1))):
        chain.append(parent)
        node = parent
    return chain


def center(frame):
    return frame["x"] + frame["w"] / 2, frame["y"] + frame["h"] / 2


def window(obs):
    frame = obs.get("window_frame")
    if not frame or not frame["w"] or not frame["h"]:
        raise CoreError("MISSING_WINDOW_FRAME")
    return frame


def fractions(frame, x, y):
    return (x - frame["x"]) / frame["w"], (y - frame["y"]) / frame["h"]


def global_point(frame, nx, ny):
    return frame["x"] + nx * frame["w"], frame["y"] + ny * frame["h"]


def pixels(frame, size, x, y):
    nx, ny = fractions(frame, x, y)
    return round(nx * size[0]), round(ny * size[1])


def decode_image(data):
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(base64.b64decode(data, validate=True))) as image:
            return image.convert("RGB")
    except (ValueError, OSError, Image.DecompressionBombError):
        return None


BEFORE_WIDTH = 640  # pixels: the goal check's start image is shown at most this wide
BEFORE_BANNER = 30  # pixels of banner above it
BEFORE_LABEL = "BEFORE THE FIRST ACTION - not the current screen"
BEFORE_COLOR = (150, 0, 0)


def before_image(data):
    """The run's first window image as the goal check gets it: at most BEFORE_WIDTH wide, under a
    dark red banner that says what it is. None when the image cannot be read.

    fix47-check-1, VS Code edit JSON, arm B: told only that "the last image" was the start, the
    check read "west" off it and called the saved "east" not achieved, twice; in TextEdit, arm A,
    it took the two images the other way round. The image now says what it is, whatever the order.
    """
    image = decode_image(data)
    if image is None:
        return None
    if image.width > BEFORE_WIDTH:
        image = image.resize((BEFORE_WIDTH, max(1, round(image.height * BEFORE_WIDTH / image.width))))
    out = Image.new("RGB", (image.width, image.height + BEFORE_BANNER), BEFORE_COLOR)
    out.paste(image, (0, BEFORE_BANNER))
    ImageDraw.Draw(out).text((8, 5), BEFORE_LABEL, fill="white", font=ImageFont.load_default(size=18))
    buf = io.BytesIO()
    out.save(buf, format="JPEG", quality=85)
    return ("image/jpeg", base64.b64encode(buf.getvalue()).decode())


CHANGE_CELL = 24  # pixels: the grid on which the changed region is found
CHANGE_LEVEL = 40  # gray levels of difference that count as a change (JPEG noise stays below)
CHANGE_MIN = 6  # changed pixels that make a cell changed
CHANGE_REACH = 2  # changed cells this many apart belong to one region (a shape's old and new place)
CHANGE_MAX_SHARE = 0.5  # a region over this share of the window is a new screen: no close-up
CHANGE_PAD = 16  # pixels around the region
CHANGE_BAND = 30  # pixels of label band above the two crops


def changed_region(start, now):
    """(x0, y0, x1, y1) of the one region of `now` that differs most from `start`, in pixels: the
    changed cells on a CHANGE_CELL grid, those CHANGE_REACH apart joined, the group with the most
    changed pixels. None when the two differ in size, nothing changed, or the change covers most of
    the window."""
    if start.size != now.size:
        return None
    gray = ImageChops.difference(start.convert("RGB"), now.convert("RGB")).convert("L")
    diff = np.asarray(gray) > CHANGE_LEVEL
    h, w = diff.shape
    rows, cols = -(-h // CHANGE_CELL), -(-w // CHANGE_CELL)
    grid = np.zeros((rows * CHANGE_CELL, cols * CHANGE_CELL), bool)
    grid[:h, :w] = diff
    counts = grid.reshape(rows, CHANGE_CELL, cols, CHANGE_CELL).sum(axis=(1, 3))
    hot = counts >= CHANGE_MIN
    seen = np.zeros_like(hot)
    best = None
    for r0, c0 in zip(*np.nonzero(hot), strict=True):
        if seen[r0, c0]:
            continue
        seen[r0, c0] = True
        cells, queue = [], deque([(r0, c0)])
        while queue:
            r, c = queue.popleft()
            cells.append((r, c))
            for rr in range(max(0, r - CHANGE_REACH), min(rows, r + CHANGE_REACH + 1)):
                for cc in range(max(0, c - CHANGE_REACH), min(cols, c + CHANGE_REACH + 1)):
                    if hot[rr, cc] and not seen[rr, cc]:
                        seen[rr, cc] = True
                        queue.append((rr, cc))
        weight = sum(int(counts[r, c]) for r, c in cells)
        if best is None or weight > best[0]:
            best = (weight, cells)
    if best is None:
        return None
    rs, cs = [r for r, _ in best[1]], [c for _, c in best[1]]
    x0, y0 = min(cs) * CHANGE_CELL, min(rs) * CHANGE_CELL
    x1, y1 = min(w, (max(cs) + 1) * CHANGE_CELL), min(h, (max(rs) + 1) * CHANGE_CELL)
    if (x1 - x0) * (y1 - y0) > CHANGE_MAX_SHARE * w * h:
        return None
    return (int(max(0, x0 - CHANGE_PAD)), int(max(0, y0 - CHANGE_PAD)),
            int(min(w, x1 + CHANGE_PAD)), int(min(h, y1 + CHANGE_PAD)))


def change_image(start_data, now_data):
    """The region of the window that changed most since the first action, as it was (left, under
    BEFORE) and as it is (right, under NOW), enlarged up to 4x; None without one (`changed_region`).

    full-haiku-49, Preview rotate, arm C: with the whole start image beside the current one, the
    goal check read a small red rectangle turned from landscape to portrait as "in the same
    position as before" and refused twice; the run compiled nothing."""
    start, now = decode_image(start_data), decode_image(now_data)
    if start is None or now is None:
        return None
    box = changed_region(start, now)
    if box is None:
        return None
    a, b = start.convert("RGB").crop(box), now.convert("RGB").crop(box)
    scale = max(1, min(4, 240 // max(a.width, a.height)))
    a, b = (im.resize((im.width * scale, im.height * scale)) for im in (a, b))
    gap = 16
    out = Image.new("RGB", (a.width * 2 + gap, a.height + CHANGE_BAND), "white")
    draw = ImageDraw.Draw(out)
    draw.rectangle((0, 0, a.width - 1, CHANGE_BAND - 1), fill=BEFORE_COLOR)
    draw.rectangle((a.width + gap, 0, out.width - 1, CHANGE_BAND - 1), fill=(0, 100, 0))
    font = ImageFont.load_default(size=18)
    draw.text((6, 5), "BEFORE", fill="white", font=font)
    draw.text((a.width + gap + 6, 5), "NOW", fill="white", font=font)
    out.paste(a, (0, CHANGE_BAND))
    out.paste(b, (a.width + gap, CHANGE_BAND))
    buf = io.BytesIO()
    out.save(buf, format="JPEG", quality=90)
    return ("image/jpeg", base64.b64encode(buf.getvalue()).decode())


FLAT_PATCH_LEVELS = 8  # gray levels: a patch spanning fewer is one color (JPEG noise included)


def padded_flat(image, px, py):
    """The 128-pixel patch at (px, py) runs past the image, and its pixels inside the image are one
    color. The crop pads the outside with black, so such a patch hashes like an edge (Codex, third
    and fourth reviews of the full-haiku-38 fixes). A patch inside the image is judged by its hash."""
    box = (max(0, px - 64), max(0, py - 64), min(image.width, px + 64), min(image.height, py + 64))
    if box == (px - 64, py - 64, px + 64, py + 64):
        return False
    if box[2] <= box[0] or box[3] <= box[1]:
        return True
    low, high = image.crop(box).convert("L").getextrema()
    return high - low < FLAT_PATCH_LEVELS


def anchor(image, px, py):
    crop = image.crop((px - 64, py - 64, px + 64, py + 64))
    return str(imagehash.phash(crop))


def holds_point(r, x, y):
    """The frame holds the point as the daemon's `CGRect.contains` does: its left and top edges
    count, its right and bottom edges do not.

    fix47-check-2, VS Code quick open, arm B: a click at (0.5, 0.0) fell on the window's top edge,
    y 30. Counting edges in, the core gave it to the "Window" menu-bar title (y 0 to 30) and sent
    that title's frame as the step's box. The daemon found the point outside the box, refused the
    preview, and the run ended USER_ABORT. Two frames that meet at an edge share no point.
    """
    return r["x"] <= x < r["x"] + r["w"] and r["y"] <= y < r["y"] + r["h"]


def element_at(obs, x, y):
    if x is None or y is None:
        return None
    hits = [n for n in table(obs).values() if holds_point(n["frame"], x, y)]
    return min(hits, key=lambda n: n["frame"]["w"] * n["frame"]["h"], default=None)


def mark_boxes(image, elements, frame):
    """Outline visible controls and place each tag in the nearest free row/column."""
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=14)
    occupied = []
    tags = []
    for i, node in elements.items():
        box = node["frame"]
        x, y = pixels(frame, image.size, box["x"], box["y"])
        right, bottom = pixels(frame, image.size, box["x"] + box["w"], box["y"] + box["h"])
        if right <= 0 or bottom <= 0 or x >= image.width or y >= image.height:
            continue
        draw.rectangle((x, y, right, bottom), outline="#ff4070", width=2)
        label = f"[{i}]"
        width, height = int(font.getlength(label)) + 6, 19
        if width > image.width or height > image.height:
            continue
        left = min(max(0, x), image.width - width)
        top = min(max(0, y - height), image.height - height)
        # Prefer a tag adjacent to the target; a packed toolbar may need extra rows.
        xs = sorted({left, *range(0, image.width - width + 1, width)}, key=lambda v: abs(v - left))
        ys = sorted({top, *range(0, image.height - height + 1, height)}, key=lambda v: abs(v - top))
        for ty in ys:
            for tx in xs:
                if all(tx + width <= a or tx >= c or ty + height <= b or ty >= d for a, b, c, d in occupied):
                    occupied.append((tx, ty, tx + width, ty + height))
                    tags.append((tx, ty, tx + width - 1, ty + height - 1, label))
                    break
            else:
                continue
            break
    for x, y, right, bottom, label in tags:
        draw.rectangle((x, y, right, bottom), fill="#101625")
        draw.text((x + 3, y + 1), label, font=font, fill="white")
    return occupied


def model_view(obs, pure=False, *, reveal=False):
    data = obs.get("window_b64")
    mime = obs.get("image_media_type", "image/jpeg")
    if pure:
        if not data:
            raise CoreError("MISSING_WINDOW_IMAGE")
        return "", [(mime, data)]
    elements = table(obs, reveal=reveal)
    rows = [
        f"[{i}] {n['role']} "
        + " | ".join(str(n[k]) for k in ("title", "identifier", "description", "value") if n.get(k))
        for i, n in elements.items()
    ]
    images = []
    if (image := decode_image(data)) is not None and obs.get("window_frame"):
        mark_boxes(image, elements, window(obs))
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=87)
        images.append(("image/jpeg", base64.b64encode(buf.getvalue()).decode()))
    elif data:
        images.append((mime, data))
    if obs.get("crop_b64"):
        images.append((mime, obs["crop_b64"]))
    return "\n".join(rows), images


def risk_for(step, node=None):
    node = node or {}
    title = (node.get("title") or node.get("description") or "").rstrip()
    # The identifier may be a list: a control's and the part of it clicked, judged apart (ninth
    # Gemini review: joined, "toggleReplace glyph" lost the Toggle Replace exemption).
    ids = node.get("identifier")
    ids = list(ids) if isinstance(ids, (list, tuple)) else [ids]
    details = [step.get("label"), title, *ids, node.get("description")]
    text = node.get("role") in {"AXStaticText", "AXHeading"}
    if text and step["action"] in {"click", "double_click", "right_click"}:
        # Clicked text says what it does in its value ("Remove account" in a row named "Row 1");
        # only text: a field's value is what was typed (second Gemini review).
        details.append(node.get("value"))
    details = [re.sub(r"([a-z])([A-Z])", r"\1 \2", str(v)).replace("_", " ") for v in details if v]
    # The exemptions below go by attribute: an exempt title does not clear "Replace All" from the
    # description, the identifier or the step's label (eighth Gemini review).
    # A native Replace… menu command opens a dialog. Keep the risk floor and all
    # other consequential keywords (e.g. Delete…), even on a dialog opener.
    if (
        step["action"] == "click"
        and node.get("role") == "AXMenuItem"
        and title.endswith(("…", "..."))
        and re.search(r"\breplace\b", title, re.I)
    ):
        opener = ("…", "...")
        details = [
            re.sub(r"\breplace\b", "", v, flags=re.I) if v.rstrip().endswith(opener) else v
            for v in details
        ]
    if (
        step["action"] == "click"
        and node.get("role") in {"AXButton", "AXCheckBox", "AXDisclosureTriangle"}
        and title.strip().casefold() == "toggle replace"
    ):
        # full-haiku-40, VS Code: "Toggle Replace" only shows the find widget's replace field, and
        # the learning run timed out waiting for Space. Only that exact control, named so by AX,
        # and only that phrase, whole: another "replace" in the label (Replace All) still counts
        # (Codex), and so does "Toggle Replace All" (eighth Gemini review).
        details = ["toggle" if re.fullmatch(r"\W*toggle\s+replace\W*", v, re.I) else v for v in details]
    words = " ".join(details)
    key = step.get("key")
    if isinstance(key, str) and key.strip().casefold() == "backspace":
        # The same physical key as Delete (Cmd+Backspace in Finder is Move to Trash).
        key = "delete"
    inputs = " ".join(str(v) for v in (step.get("text"), key) if v)
    words += " " + re.sub(r"([a-z])([A-Z])", r"\1 \2", inputs).replace("_", " ")
    if step.get("risk_level") == "destructive" or DESTRUCTIVE.search(words):
        return "destructive"
    if step.get("risk_level") == "caution" or step["action"] in {"type", "hotkey", "right_click"}:
        return "caution"
    return "safe"


@dataclass
class Target:
    x: float | None = None
    y: float | None = None
    node: dict | None = None
    signal: str | None = None

    @property
    def bbox(self):
        return self.node["frame"] if self.node else None


# "I agree" and "Block" are a cookie banner's and a browser permission prompt's own words (Codex,
# round 30).
CONSENT_ACCEPT = re.compile(
    r"^\s*(?:i\s+)?(accept|allow|agree|enable)\b|\b(accept|allow) (all|cookies)\b", re.I
)
CONSENT_LEAST = re.compile(
    r"\b(reject|decline|deny|refuse|block|not now|don.?t allow|never allow|only (strictly )?necessary|"
    r"(strictly )?necessary only|essential only|only essential)\b",
    re.I,
)


# What makes an accept/refuse pair a privacy or permission choice rather than the task itself
# ("Accept invitation" next to "Decline invitation" is the user's own decision to make).
CONSENT_CONTEXT = re.compile(
    r"\b(cookies?|consent\w*|privacy|tracking|track\s+you\w*|personal\s+data|your\s+data|"
    r"data\s+(?:sharing|collection)|personali[sz]\w*|advertis\w*|ads|analytics|diagnostics?|usage\s+data|"
    r"non.?essential|(?:only|strictly)\s+necessary|(?:necessary|essential)\s+only|only\s+essential|"
    r"permissions?|would\s+like\s+to\s+(?:access\s+your|use\s+your|send\s+you\s+notifications|track\s+you)|"
    r"access\s+(?:to\s+)?your|to\s+use\s+your|send\s+you\s+notifications)\b",
    re.I,
)
# Words that ask for consent, for a prompt's own text (a button's label may use CONSENT_CONTEXT):
# not "privacy", "analytics" or "ads" alone, which also name meetings and teams (Codex, round 28:
# an invitation headed "Analytics team standup" had its Accept turned into Decline).
# A request, not a topic: "Quarterly usage data review" or "Cookie decorating workshop" asks nothing
# (Codex, rounds 29 and 30). Words between may be hyphenated or listed ("first- and third-party").
WORDS = r"(?:[\w/-]+[\s,]+)"
CONSENT_ASK = re.compile(
    rf"\b((?:we|site|website|app|this|partners)\s+{WORDS}{{0,3}}(?:use|uses|store|stores|set|sets)\s+"
    rf"{WORDS}{{0,4}}cookies|"
    rf"(?:us(?:e|es|ing)|accept\w*|allow\w*|reject\w*|manag(?:e|es|ing)|stor(?:e|es|ing)|set(?:s|ting)?)\s+"
    rf"{WORDS}{{0,2}}cookies|"
    r"cookies?\s+(?:policy|settings|preferences|consent|notice|banner)|"
    r"(?:store|access)\w*\s+(?:and/or\s+access\s+)?information\s+on\s+(?:a|your)\s+device|"
    r"consent\w*|track\s+you\w*|"
    # A verb, not a noun that starts like one ("Quarterly user data review": Codex, round 31).
    rf"(?:shar(?:e|es|ed|ing)|collect(?:s|ed|ing)?|send(?:s|ing)?|sell(?:s|ing)?|process(?:es|ed|ing)?|"
    rf"us(?:e|es|ed|ing)|stor(?:e|es|ed|ing)|access(?:es|ed|ing)?|track(?:s|ed|ing)?)\s+{WORDS}{{0,3}}data\b|"
    r"data\s+(?:that\s+)?we\s+(?:collect|share|process|use|store)|"
    r"non.?essential|(?:only|strictly)\s+necessary|(?:necessary|essential)\s+only|only\s+essential|"
    # Asking for a permission, not "Jane would like to send you a message" (Codex, round 31).
    r"would\s+like\s+to\s+(?:access\s+your|use\s+your|send\s+you\s+notifications|track\s+you)|"
    # A browser's permission prompt ("example.com wants to: Show notifications"), not a chat's "Jane
    # wants to send you a message".
    r"wants?\s+to:?\s+(?:show\s+notifications|send\s+(?:you\s+)?notifications|know\s+your\s+location|"
    r"use\s+your|access\s+your|track\s+you)|"
    r"access\s+(?:to\s+)?your|to\s+use\s+your|send\s+you\s+notifications)\b",
    re.I,
)
TEXT_KEYS = ("title", "description", "value")
# Past its accept or refuse words, a plain choice's label says only what a privacy or permission
# prompt is about, or filler ("Reject all and save my preferences", "Not now"). Anything else names
# another decision ("Decline invitation to Privacy Workshop"; Codex, rounds 24 and 25).
CHOICE_REST = (
    r"all|everything|optional|non.?essential|essential|necessary|strictly|only|cookies?|tracking|"
    r"analytics|ads|advertising|personali[sz]ed|personali[sz]ation|notifications?|location|camera|"
    r"microphone|your|data|preferences|choices|selection|settings|and|or|to|close|continue|exit|"
    r"dismiss|save|my|me|for\s+now|later|thanks|thank\s+you|the|these|this|site|website|app|"
    # Permission prompts' own grants ("Allow Once", "Allow While Using App"; Codex, round 26).
    r"once|while|using|visiting|time|on|every|visits?|always"
)
PLAIN_REST = re.compile(rf"^[\W_]*(?:(?:{CHOICE_REST})\b[\W_]*)*$", re.I)
DIALOG_SUBROLES = {"AXDialog", "AXSystemDialog", "AXApplicationDialog", "AXApplicationAlertDialog"}
PROMPT_CONTROLS = 12  # numbered controls a prompt holds at most; a page section holds more


def label_of(node):
    return node.get("title") or node.get("description") or ""


def node_text(node):
    return " ".join(str(node[k]) for k in TEXT_KEYS if node.get(k))


def consent_context(chosen, refusal, obs):
    """Whether the accept and refuse buttons sit in a privacy or permission prompt.

    The two labels can say so themselves ("Reject non-essential", "Accept all cookies").
    Otherwise look at the text of their closest shared container (a cookie banner or permission
    alert), or of the whole screen when the tree carries no parent links.
    """
    if CONSENT_CONTEXT.search(f"{label_of(chosen)} {label_of(refusal)}"):
        return True
    all_nodes = nodes(obs)
    by_index = {n["idx"]: n for n in all_nodes if "idx" in n}

    def chain(node):
        out, seen = [], set()
        while (parent := by_index.get(node.get("parent", -1))) is not None and parent["idx"] not in seen:
            seen.add(parent["idx"])
            out.append(parent)
            node = parent
        return out

    above = chain(chosen)
    shared = next((p for p in above if any(p is q for q in chain(refusal))), None)
    if shared is None:
        if by_index and (chosen.get("parent") is not None or refusal.get("parent") is not None):
            return False
        scope = all_nodes
    else:
        scope = [shared] + [n for n in all_nodes if any(p is shared for p in chain(n))]
    return any(CONSENT_CONTEXT.search(node_text(n)) for n in scope)


CONSENT_CLICKS = {"click", "double_click"}  # both press the left button: either can accept (Codex)


def consent_choice(answer, obs):
    """The numbered control a left click lands on: by its number, or the one under its point when
    the point lies inside the window."""
    if answer.get("action") not in CONSENT_CLICKS:
        return None
    marks = table(obs)
    if answer.get("ax_id") is not None:
        return marks.get(answer["ax_id"])
    # A click by its point is held to the same rule, by the numbered control under it (Codex,
    # seventeenth round: "Accept all cookies" clicked by its place went through).
    x, y = answer.get("x"), answer.get("y")
    frame = obs.get("window_frame")
    if x is None or y is None or not (0 <= x <= 1 and 0 <= y <= 1):
        return None
    if not frame or not frame.get("w") or not frame.get("h"):
        return None  # as model_target: no point without a window to place it in (Codex)
    return element_at(obs, *global_point(frame, x, y))


def accepts(node):
    """An accept-style button ("Accept all", "Allow")."""
    return bool(node) and CONSENT_ACCEPT.search(label_of(node)) is not None


def picks_accept(answer, obs):
    """The answer clicks an accept-style button."""
    return accepts(consent_choice(answer, obs))


def parent_chain(node, by_index):
    out, seen = [], set()
    while (parent := by_index.get(node.get("parent", -1))) is not None and parent["idx"] not in seen:
        seen.add(parent["idx"])
        out.append(parent)
        node = parent
    return out


def descendants(container, all_nodes, by_index):
    return [n for n in all_nodes if any(p is container for p in parent_chain(n, by_index))]


def plain_choice(node, words):
    """Past the accept or refuse `words`, the label says nothing but CHOICE_REST: the choice of a
    privacy or permission prompt, not another decision ("Decline invitation")."""
    return PLAIN_REST.match(words.sub(" ", label_of(node))) is not None


def plain_refusal(node):
    return plain_choice(node, CONSENT_LEAST)


def plain_accept(node):
    return plain_choice(node, CONSENT_ACCEPT)


def prompt_boundary(container):
    """The whole page or a plain window: it holds more than one prompt, so it is never one
    (Codex: a privacy-policy link elsewhere in the page made "Accept invitation" a consent grant)."""
    role = container.get("role")
    return role in {"AXWebArea", "AXApplication"} or (
        role == "AXWindow" and container.get("subrole") not in DIALOG_SUBROLES
    )


def is_dialog(container):
    """A sheet, or a dialog (a window or a web dialog): a prompt of its own, which nothing outside
    it belongs to (Codex: a meeting's Decline outside a cookie dialog was clicked for it)."""
    return container.get("role") == "AXSheet" or container.get("subrole") in DIALOG_SUBROLES


CONTROL_WORDS = {"AXButton", "AXLink"}  # their words are their own, not their container's


def owner(node, by_index):
    """The dialog, sheet, page or window `node` belongs to: the nearest one around it. Two buttons
    with different owners are never one prompt (Codex, round 26: a sibling invitation dialog, and
    a page embedded in a dialog)."""
    return next((p for p in parent_chain(node, by_index) if is_dialog(p) or prompt_boundary(p)), None)


def decides(node):
    """An accept or refuse control: a choice of a decision of its own."""
    label = label_of(node)
    return bool(CONSENT_ACCEPT.search(label) or CONSENT_LEAST.search(label))


def own_text(container, all_nodes, by_index, *, skip=()):
    """The container's own words: its title, description or value and the texts inside it, but not
    the words of a link, a button, another dialog or page inside it, nor of the parts in `skip`."""
    def own(n):
        for p in parent_chain(n, by_index):
            if p is container:
                return True
            if p["role"] in CONTROL_WORDS or is_dialog(p) or prompt_boundary(p) or any(p is k for k in skip):
                return False
        return False

    texts = [
        n for n in descendants(container, all_nodes, by_index)
        if n["role"] not in CONTROL_WORDS and not is_dialog(n) and not prompt_boundary(n)
        and not any(n is k for k in skip) and own(n)
    ]
    return " ".join(node_text(n) for n in [container, *texts])


def asks_consent(container, chosen, all_nodes, by_index, numbered):
    """The container's own words ask for consent (CONSENT_ASK). In a dialog or sheet, all of its
    words (Codex, round 29: a body holding the refusal hid the dialog's notice). In a page's
    container, not those of any part inside it, off `chosen`'s own path, that holds a decision of
    its own (a sibling cookie banner beside a meeting card: Codex, rounds 27 to 29)."""
    skip = ()
    if not is_dialog(container):
        path = {id(p) for p in parent_chain(chosen, by_index)} | {id(chosen)}
        holders = {id(p): p for n in numbered if decides(n) for p in [n, *parent_chain(n, by_index)]}
        inside = {id(n) for n in descendants(container, all_nodes, by_index)}
        skip = [p for k, p in holders.items() if k in inside and k not in path]
    return bool(CONSENT_ASK.search(own_text(container, all_nodes, by_index, skip=skip)))


def controls_in(container, numbered, all_nodes, by_index):
    held = descendants(container, all_nodes, by_index)
    return sum(1 for n in numbered if any(n is h for h in held))


def plain_refusals(obs):
    """(number, node) of the numbered plain refusals (`plain_refusal`)."""
    return [
        (ax_id, node)
        for ax_id, node in table(obs).items()
        if node["role"] in CONTROL_WORDS and CONSENT_LEAST.search(label_of(node)) and plain_refusal(node)
    ]


def labels_say(chosen, refusal):
    return bool(CONSENT_CONTEXT.search(f"{label_of(chosen)} {label_of(refusal)}"))


def nearest(chosen, found, by_index):
    """`found` ((number, node) pairs), those sharing the smallest container with `chosen` first,
    then in tree order."""
    depth = {id(p): i for i, p in enumerate(parent_chain(chosen, by_index))}

    def shared(pair):
        return next((depth[id(p)] for p in parent_chain(pair[1], by_index) if id(p) in depth), len(depth))

    return sorted(found, key=shared)


def alone_with(container, chosen, refusals, numbered, by_index):
    """`container` holds no choice but `chosen` and the given refusals."""
    held = {id(n) for _, n in refusals} | {id(chosen)}
    return not any(
        decides(n) and id(n) not in held and any(p is container for p in parent_chain(n, by_index))
        for n in numbered
    )


def split_banner_refusal(chosen, prompt, home, refusals, numbered, all_nodes, by_index):
    """A banner whose notice and grant share one group (`prompt`) and whose refusal sits in the
    group beside it: that refusal, only when its own label says so ("Reject all cookies") and the
    two groups hold no other choice (Codex, round 31). Never a bare "Reject" of the section around
    the banner (round 30)."""
    parent = by_index.get(prompt.get("parent"))
    if (
        parent is None or parent is home or prompt_boundary(parent)
        or controls_in(parent, numbered, all_nodes, by_index) > PROMPT_CONTROLS
    ):
        return None
    beside = [
        (i, n) for i, n in refusals
        if CONSENT_CONTEXT.search(label_of(n)) and any(p is parent for p in parent_chain(n, by_index))
    ]
    if not beside or not alone_with(parent, chosen, beside, numbered, by_index):
        return None
    return nearest(chosen, beside, by_index)[0]


def refusal_for(chosen, obs):
    """(number, node) of the least-sharing option of the prompt the accept-style `chosen` grants
    consent in, or None, only where the layout leaves no doubt (Codex, rounds 24 to 30: every
    looser rule turned some page's meeting or invitation into a decline). Both choices plain:
    - **in a dialog or sheet**, which is one prompt: a refusal in the same dialog, when the dialog's
      own words ask for consent or the pair's labels say so; the nearest one;
    - **on a page or in a plain window**: the prompt is the smallest container around `chosen`, at
      a prompt's size (at most PROMPT_CONTROLS numbered controls), whose own words ask for consent
      (`asks_consent`); its nearest refusal, however its buttons are wrapped. Outside it, only a
      refusal whose own label says so, in the group beside it (`split_banner_refusal`), never a
      bare Reject of the section around a banner (Codex, rounds 30 and 31). Below that, a
      container whose only choices are `chosen` and plain refusals is one too when a label says
      so: the refusal's own, through any wrappers, or the accept's own for a refusal beside it;
      straight in the page, the accept's own label must, and only a refusal beside it counts
      (round 28).
    Anywhere else the model's own answer stands: it was told to choose the least sharing option.
    A tree with no parent links is one container."""
    if not plain_accept(chosen):
        return None
    refusals = plain_refusals(obs)
    if not refusals:
        return None
    all_nodes = nodes(obs)
    by_index = {n["idx"]: n for n in all_nodes if "idx" in n}
    if not by_index or (chosen.get("parent") is None and all(n.get("parent") is None for _, n in refusals)):
        return next(((i, n) for i, n in refusals if consent_context(chosen, n, obs)), None)
    numbered = list(table(obs).values())
    home = owner(chosen, by_index)
    refusals = [(i, n) for i, n in refusals if owner(n, by_index) is home]
    if home is not None and is_dialog(home):
        if not refusals:
            return None
        prompt = asks_consent(home, chosen, all_nodes, by_index, numbered)
        for container in parent_chain(chosen, by_index):  # nearest first, the dialog last
            held = [
                (i, n) for i, n in refusals
                if any(p is container for p in parent_chain(n, by_index))
                and (prompt or labels_say(chosen, n))
            ]
            if held:
                return held[0]
            if container is home:
                return None
        return None
    chain = parent_chain(chosen, by_index)
    for container in chain:
        if container is home or controls_in(container, numbered, all_nodes, by_index) > PROMPT_CONTROLS:
            break
        inside = [(i, n) for i, n in refusals if any(p is container for p in parent_chain(n, by_index))]
        if asks_consent(container, chosen, all_nodes, by_index, numbered):
            if inside:
                return nearest(chosen, inside, by_index)[0]
            return split_banner_refusal(chosen, container, home, refusals, numbered, all_nodes, by_index)
        # A label may say it: a refusal's own ("Reject all cookies", "Only necessary") through any
        # wrappers; the accept's own ("Accept all cookies") only for a refusal beside it, never a
        # bare "Decline" in a card of its own (Codex, round 31).
        labeled = [
            (i, n) for i, n in inside
            if CONSENT_CONTEXT.search(label_of(n))
            or (n.get("parent") == chosen.get("parent") and CONSENT_CONTEXT.search(label_of(chosen)))
        ]
        if labeled and alone_with(container, chosen, inside, numbered, by_index):
            return nearest(chosen, labeled, by_index)[0]
    if chain and chain[0] is home and CONSENT_CONTEXT.search(label_of(chosen)):
        beside = [(i, n) for i, n in refusals if n.get("parent") == chosen.get("parent")]
        return beside[0] if beside else None
    return None


def consent_prompt(node, obs):
    """An accept-style button that grants consent, for the repair guard (which only refuses): a
    plain accept whose own label reads as a privacy or permission choice ("Accept all cookies");
    or, in a dialog or sheet, whose dialog's own words ask for consent, or whose label with one of
    that dialog's plain refusals says so; or, elsewhere, a container around it of a prompt's size
    (at most PROMPT_CONTROLS numbered controls), however deep (Codex, round 21), whose own words ask
    for consent. Never "Enable Wi-Fi" or "Accept invitation" (Codex)."""
    if not accepts(node) or not plain_accept(node):
        return False
    if CONSENT_CONTEXT.search(label_of(node)):
        return True
    if refusal_for(node, obs) is not None:
        return True  # the click path's own evidence (Codex, round 30: "Accept all" beside "Only necessary")
    all_nodes = nodes(obs)
    by_index = {n["idx"]: n for n in all_nodes if "idx" in n}
    numbered = list(table(obs).values())
    home = owner(node, by_index)
    if home is not None and is_dialog(home):
        return asks_consent(home, node, all_nodes, by_index, numbered) or any(
            owner(r, by_index) is home and labels_say(node, r) for _, r in plain_refusals(obs)
        )
    for container in parent_chain(node, by_index):
        if controls_in(container, numbered, all_nodes, by_index) > PROMPT_CONTROLS:
            return False
        if asks_consent(container, node, all_nodes, by_index, numbered):
            return True
        if container is home:
            return False
    return False


def least_sharing(answer, obs):
    """Enforce the consent rule in code: a small model often picks "Accept all" anyway.

    If the model chose an accept-style button in a privacy or permission prompt and the same
    prompt lists a least-sharing option (Reject, Decline, Only necessary, Not now...), click that
    one instead, once, and mark it a dismissal.
    """
    chosen = consent_choice(answer, obs)
    if not chosen or not CONSENT_ACCEPT.search(label_of(chosen)):
        return answer
    found = refusal_for(chosen, obs)
    if found is None:
        return answer
    ax_id, node = found
    return answer | {
        "action": "click", "ax_id": ax_id, "x": None, "y": None, "label": label_of(node), "dismiss": True,
    }


def open_menu(obs):
    """The innermost open menu that shows a numbered item, or None."""
    by_index = {n.get("idx"): n for n in nodes(obs)}
    menus = [
        menu
        for n in table(obs).values()
        if n["role"] == "AXMenuItem"
        and (menu := by_index.get(n.get("parent", -1))) is not None
        and menu["role"] == "AXMenu"
        and menu.get("frame")
    ]
    return max(menus, key=lambda m: (m.get("depth") or 0, m.get("idx") or 0), default=None)


def menu_scroll_target(answer, obs):
    """Aim a scroll at the open menu when the model's point misses it or is missing.

    adv-3 and fix-1, Keyboard Shortcuts: Preview sat below the end of the Application menu, which
    runs past the bottom of the screen. The model scrolled at the middle of the sheet, beside the
    menu, then answered scrolls with no point at all. A scroll outside an open menu moves nothing.
    """
    if answer.get("action") != "scroll" or answer.get("ax_id") is not None:
        return None
    menu = open_menu(obs)
    if menu is None:
        return None
    f = menu["frame"]
    x, y = answer.get("x"), answer.get("y")
    if x is not None and y is not None and 0 <= x <= 1 and 0 <= y <= 1 and obs.get("window_frame"):
        gx, gy = global_point(window(obs), x, y)
        if f["x"] <= gx <= f["x"] + f["w"] and f["y"] <= gy <= f["y"] + f["h"]:
            return None
    return Target(*center(f), None, "vlm")


def clip(f, frame):
    """The part of `f` inside `frame`, or None."""
    x0, y0 = max(f["x"], frame["x"]), max(f["y"], frame["y"])
    x1 = min(f["x"] + f["w"], frame["x"] + frame["w"])
    y1 = min(f["y"] + f["h"], frame["y"] + frame["h"])
    return {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0} if x1 > x0 and y1 > y0 else None


def within(node, ancestor, by_idx):
    """`node` is `ancestor` (an idx) or below it in the tree."""
    seen = set()
    while node is not None and node.get("idx") not in seen:
        if node.get("idx") == ancestor:
            return True
        seen.add(node.get("idx"))
        node = by_idx.get(node.get("parent", -1))
    return False


def inside_rect(r, x, y):
    return r["x"] <= x <= r["x"] + r["w"] and r["y"] <= y <= r["y"] + r["h"]


def default_scroll_target(obs, pure=False, near=None):
    """Where a scroll with neither a point nor a number goes: the window's largest scroll area.

    full-haiku-38, Settings hot corner, arm B: Haiku answered "scroll, dy 300" with no point and
    no number, twice, and the run ended INVALID_MODEL_POINT. Desktop & Dock's content is the larger
    of the window's two scroll areas (the sidebar is the other). Arm A has no tree: the window's
    center. Only the part of an area inside the window counts, so the point is always on it.
    With `near` (a repair revealing a stored step: where its target was), the smallest area that
    holds that point wins, so a sidebar row is revealed by scrolling the sidebar.
    """
    frame = window(obs)
    shown = [] if pure else visible_nodes(obs)
    # An open sheet or popover takes the scroll, and only its own scroll areas count: never the
    # pane behind it, whose frame may overlap the sheet's (Codex, second review).
    # One outside the window (an off-screen popover) cannot take it (Codex, third review).
    covers = [n for n in shown if n["role"] in {"AXSheet", "AXPopover"} and clip(n["frame"], frame)]
    if covers:
        by_idx = {n.get("idx"): n for n in nodes(obs)}
        cover = covers[-1]
        frame = clip(cover["frame"], frame)
        shown = [n for n in shown if within(n, cover.get("idx"), by_idx)]
    areas = [c for n in shown if n["role"] == "AXScrollArea" and (c := clip(n["frame"], frame))]
    holding = [a for a in areas if near and inside_rect(a, *near)]
    if holding:
        best = min(holding, key=lambda a: a["w"] * a["h"])
    else:
        best = max(areas, key=lambda a: a["w"] * a["h"], default=None)
    return Target(*center(best or frame), None, "vlm")


def model_target(answer, obs, pure=False, near=None):
    if answer["action"] not in POINTER:
        return Target()
    ax_id = answer.get("ax_id")
    x, y = answer.get("x"), answer.get("y")
    if answer["action"] == "scroll" and (ax_id is None or pure) and x is None and y is None:
        return default_scroll_target(obs, pure, near)
    if ax_id is not None and not pure:
        node = table(obs).get(ax_id)
        if node is None:
            raise CoreError("UNKNOWN_AX_ID")
        if node["role"] == "AXTextArea" and x is not None and y is not None and 0 <= x <= 1 and 0 <= y <= 1:
            # full-haiku-32, TextEdit: "double-click amber" came with the text area's number and a
            # point on the word. The area's center lies below the line and selects nothing.
            gx, gy = global_point(window(obs), x, y)
            if holds_point(node["frame"], gx, gy):  # the daemon refuses a point outside its box
                return Target(gx, gy, node, "ax")
        return Target(*center(node["frame"]), node, "ax")
    if x is None or y is None or not (0 <= x <= 1 and 0 <= y <= 1):
        raise CoreError("INVALID_MODEL_POINT")
    gx, gy = global_point(window(obs), x, y)
    return Target(gx, gy, element_at(obs, gx, gy), "vlm")


@dataclass
class Move:
    step: dict
    target: Target
    preview: dict


DELETE_KEYS = {"backspace", "delete", "forward_delete", "forwarddelete"}
# Where Delete edits text. Not a combo box (a recipient picker's Backspace removes a token; Codex).
TEXT_FIELDS = {"AXTextField", "AXTextArea", "AXSearchField", "AXSecureTextField"}


def deletes_text(step, obs, future=False):
    """A plain Delete or Backspace that edits text: the focused element is a text field. A later
    step of a compiled plan is judged by the daemon against the live focus when it runs."""
    if step["action"] != "hotkey" or (step.get("key") or "").casefold() not in DELETE_KEYS:
        return False
    if step.get("modifiers"):
        return False  # Cmd+Backspace is Move to Trash in Finder
    if future:
        return True
    focused = next((n for n in nodes(obs) if n.get("focused") and n.get("role") != "AXWindow"), None)
    return bool(focused) and focused.get("role") in TEXT_FIELDS




def return_in_destructive_dialog(focused, obs):
    """Return in a sheet or dialog presses its default button, which the tree does not name (Codex:
    "draft\\n" typed into the name field of a sheet whose default button is Delete). Pick the higher
    level: the sheet or dialog around the focus, or any shown when nothing in it reports focus,
    holds a button that would delete, send or overwrite. The daemon also reads the default button
    itself."""

    by_index = {n.get("idx"): n for n in nodes(obs)}

    def dialog(n):
        # As the contract and the replay's dialogs() see one: a sheet, a dialog or an alert by role
        # or subrole (a web <dialog> is an AXGroup with subrole AXApplicationDialog; Codex).
        kind = f"{n.get('role') or ''}{n.get('subrole') or ''}".lower()
        return any(k in kind for k in ("sheet", "dialog", "alert"))

    def chain(n):
        """The node and every node above it (no depth limit: a sheet's controls sit deep)."""
        seen = []
        while n is not None and len(seen) < 64:
            seen.append(n)
            parent = n.get("parent")
            n = by_index.get(parent) if parent is not None else None
        return seen

    # Every dialog shown, the focused one's and any other: with dialogs stacked, or AX still naming
    # a field behind one as focused, Return may reach any of them (Codex). The higher level.
    containers = [n for n in nodes(obs) if dialog(n)]
    for box in containers:
        # The dialog's own name ("Discard changes?") says what its default does (Codex).
        if DESTRUCTIVE.search(f"{box.get('title') or ''} {box.get('description') or ''}"):
            return True
        # Every node, not only those a pointer could target: a warning needs no frame (Codex).
        for n in nodes(obs):
            if not any(p is box for p in chain(n)):
                continue
            if n.get("role") == "AXButton" and risk_for({"action": "click"}, n) == "destructive":
                return True
            # A generic OK whose consequence is in the message ("This will permanently delete…";
            # Codex).
            words = f"{n.get('title') or ''} {n.get('value') or ''} {n.get('description') or ''}"
            if n.get("role") == "AXStaticText" and DESTRUCTIVE.search(words):
                return True
    return False


def move_for(step, target, obs, index, *, future=False):
    if step["action"] == "hotkey" and step.get("key") != canonical_key(step.get("key")):
        # A stored or recorded "\r" is sent, judged and retried as "return" (Codex).
        step = step | {"key": canonical_key(step.get("key"))}
    x, y = target.x, target.y
    hit = target.node or element_at(obs, x, y)
    # Return/Enter can submit a form, send a message, or execute a terminal command. A line break in
    # typed text is the same key press (the daemon sends Return for it), so it is judged the same.
    if presses_return(step) or types_return(step):
        focused = next((n for n in nodes(obs) if n.get("focused") and n.get("role") != "AXWindow"), {})
        app = (obs.get("app_name") or obs["bundle_id"]).casefold()
        if (
            (not future and obs.get("ax_tree_json") is None)
            or "cmd" in (step.get("modifiers") or [])
            or any(name in app for name in ("terminal", "iterm", "imessage", "messages", "ichat"))
            or (not future and DESTRUCTIVE.search(f"{focused.get('title', '')} {focused.get('value', '')}"))
            or (not future and return_in_destructive_dialog(focused, obs))
        ):
            step = step | {"risk_level": "destructive"}
    if step["action"] == "scroll":
        # A scroll moves its area, not the item under the pointer: never take that item's name or
        # risk (a scroll over Chrome's "Delete browsing data…" once waited for Space).
        level = risk_for(step, None)
        label = step.get("label") or "scroll"
    elif deletes_text(step, obs, future):
        # fix40-check-1, VS Code: a plain Backspace removed two stray characters in the focused
        # editor and waited for Space. In a focused text field the key edits text, like typing over
        # a selection; anywhere else (a Finder list, a mail list) it still deletes the item.
        level = risk_for(step | {"key": None}, hit)
        label = step.get("label") or step["action"]
    else:
        clicked = step["action"] in {"click", "double_click", "right_click"}
        above = []
        if hit and clicked:
            above = [(a.get("role"), full_name(a), a) for a in ancestors(hit, obs)]
        activated = judged_as(hit, above) if hit and clicked else None
        if activated:
            # A click on the control or editor it activates (fifth Gemini review); the hit's own
            # identifier still counts.
            ids = [activated.get("identifier"), hit.get("identifier")]
            level = risk_for(step, activated | {"identifier": ids})
        elif control := (enclosing_control(above) if hit and clicked and held_by_control(hit) else None):
            # A part is judged by the control it sits in too: an icon inside "Remove item" on a
            # drifted page, or in a model run (third Gemini review). The step's label names that
            # control, so it is judged with the control's role, and the part by its own words: a
            # step "Toggle Replace" on the toggle's icon keeps the toggle's exemption, and a step
            # "Replace All" there does not (tenth Gemini review).
            level = risk_for(step | {"label": None}, hit)
            if risk_for(step, control) == "destructive":
                level = "destructive"
        else:
            level = risk_for(step, hit)
        label = step.get("label") or (hit or {}).get("title") or step["action"]
    preview = dict(
        step_id=step["step_id"],
        index=index,
        action=step["action"],
        label=label,
        x=x,
        y=y,
        bbox=target.bbox,
        risk_level=level,
        **{k: step[k] for k in ("text", "key", "modifiers", "dx", "dy") if step.get(k) is not None},
    )
    return Move(step, target, preview)


# Qt Quick names an unnamed item after its QML type and a registration counter that changes from
# one launch to the next ("TextField_QMLTYPE_50", then "_52"). The daemon drops such identifiers;
# one stored by an older build is no identity either. Normalising the counter away instead made
# all of Shotcut's text fields one identifier, and a nameless field passed for another (Codex).
GENERATED_IDENTIFIER = re.compile(r"_QMLTYPE(_\d+)?\b")


def stable_identifier(value):
    """An identifier that names the same control in every launch, or None."""
    return None if not value or GENERATED_IDENTIFIER.search(value) else value


def selector_candidates(selector, obs):
    """The elements a selector may name, in tree order. A node the daemon added from the app's
    focus (`focus_added`) is matched only by a selector learned on one, and never counted for any
    other: an added editor in the first of two unnamed groups made the second group's learned field
    index 1, and the replay selected all in the added one and typed over it (Codex)."""
    if not selector:
        return []
    added = bool(selector.get("focus_added"))
    group = [
        n for n in visible_nodes(obs) if n["role"] == selector["role"] and bool(n.get("focus_added")) == added
    ]
    identity = None
    if selector.get("identifier") and not stable_identifier(selector["identifier"]):
        selector = {k: v for k, v in selector.items() if k != "identifier"}
    identities = [k for k in ("identifier", "title", "description") if selector.get(k)]
    secondary = []
    for i, key in enumerate(identities):
        matches = [n for n in group if n.get(key) == selector[key]]
        if matches:
            group, identity = matches, key
            secondary = identities[i + 1 :]
            break
    if identities and identity is None:
        return []
    parents = {n.get("idx"): n for n in nodes(obs)}
    for key in ("subrole", *secondary, "value", "ancestor_roles", "ancestor_titles"):
        if selector.get(key) is None:
            continue
        if len(group) == 1 and identity:
            break
        if key.startswith("ancestor_"):
            field = "role" if key == "ancestor_roles" else "title"
            group = [
                n
                for n in group
                if [p.get(field) for p in ancestors(n, obs, parents)][: len(selector[key])] == selector[key]
            ]
        else:
            group = [n for n in group if n.get(key) == selector[key]]
    return group
