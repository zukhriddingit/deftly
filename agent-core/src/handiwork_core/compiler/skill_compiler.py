import hashlib
import re
import time
from dataclasses import dataclass
from difflib import SequenceMatcher

import imagehash
from PIL import ImageChops

from handiwork_core.compiler.skill_schema import Skill
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import (
    DIALOG_SUBROLES,
    INTERACTIVE,
    POINTER,
    Target,
    ancestors,
    anchor,
    center,
    control_risk,
    decode_image,
    deletes_text,
    enclosing_control,
    fractions,
    held_by_control,
    nodes,
    padded_flat,
    parent_chain,
    pixels,
    risk_for,
    selector_candidates,
    spin_box_field,
    spin_box_owner_matches,
    stable_identifier,
    table,
    visible_nodes,
    window,
)
from handiwork_core.observation import named, native_window


@dataclass
class Trace:
    action: dict
    observation: dict
    target: Target
    after: dict | None = None
    recorded: dict | None = None
    before_hash: str | None = None
    post_hash: str | None = None
    goal_achieved: bool = False

    @property
    def unchanged(self):
        if self.before_hash and self.post_hash:
            return self.before_hash == self.post_hash
        return None

    def observed_noop(self):
        if self.unchanged is not None:
            return self.unchanged
        return self.after is not None and self.observation == self.after

    def signature(self):
        a, obs = self.action, self.observation
        node = self.target.node
        if node is None and a["action"] not in POINTER:
            node = next((n for n in nodes(obs) if n.get("focused") and n["role"] != "AXWindow"), None)
        identity = (self.target.x, self.target.y)
        if node:
            # AX mark numbers and element values can change between observations.
            selector = {"role": node["role"]}
            for key in ("identifier", "title", "description"):
                if node.get(key):
                    selector[key] = node[key]
                    break
            ties = selector_candidates(selector, obs)
            identity = (selector, ties.index(node) if node in ties else node.get("idx"))
            if node["role"] == "AXTextArea" and a["action"] in POINTER:
                identity += (self.target.x, self.target.y)
        return (
            obs.get("bundle_id"),
            obs.get("window_title"),
            identity,
            a["action"],
            a.get("text"),
            a.get("key"),
            sorted(a.get("modifiers") or []),
            a.get("dx"),
            a.get("dy"),
        )


def selector_for(node, obs):
    selector = {k: node[k] for k in ("role", "identifier", "subrole", "title", "description") if node.get(k)}
    if node.get("focus_added"):
        selector["focus_added"] = True  # matched only among added nodes (selector_candidates)
    chain = ancestors(node, obs)
    if chain:
        selector.update(
            ancestor_roles=[p["role"] for p in chain], ancestor_titles=[p.get("title") for p in chain]
        )
    ties = selector_candidates(selector, obs)
    selector["index"] = ties.index(node) if node in ties else 0
    return selector


def signals(entry):
    obs, target, record = entry.observation, entry.target, entry.recorded or {}
    selector = record.get("ax_selector")
    if not selector and target.node:
        selector = selector_for(target.node, obs)
    relative = phash = None
    if target.x is not None and target.y is not None and obs.get("window_frame"):
        frame = window(obs)
        nx, ny = fractions(frame, target.x, target.y)
        # AX may include the menu bar outside the captured window.
        if 0 <= nx <= 1 and 0 <= ny <= 1:
            relative = [nx, ny]
            image = decode_image(obs.get("window_b64"))
            point = pixels(frame, image.size, target.x, target.y) if image is not None else None
            # A flat patch at the image's edge would store the crop's black padding as an "edge".
            if point and not padded_flat(image, *point):
                phash = anchor(image, *point)
    crop = decode_image(record.get("anchor_crop_b64"))
    if crop is not None:
        phash = str(imagehash.phash(crop))
    return dict(ax_selector=selector, relative_window_xy=relative, visual_anchor_phash=phash)


SINGLE_LINE_INPUTS = {"AXTextField", "AXComboBox", "AXSearchField"}
TEXT_INPUTS = SINGLE_LINE_INPUTS | {"AXTextArea"}
TOGGLES = {"AXCheckBox", "AXRadioButton", "AXSwitch"}
POINTER_CONTROLS = INTERACTIVE | TOGGLES | TEXT_INPUTS


def toggle_state(node):
    if not node or node["role"] in TEXT_INPUTS:
        return None
    role = node["role"]
    if role in TOGGLES | INTERACTIVE:
        value = str(node.get("value")).strip().casefold()
        if value in {"1", "on", "true", "checked", "yes"}:
            return True
        if value in {"0", "off", "false", "unchecked", "no"}:
            return False
        if value in {"2", "mixed"}:
            return "mixed"
    if isinstance(node.get("selected"), bool):
        return node["selected"]
    return None


def coordinate_control(target, obs, label_roles=TOGGLES):
    """Resolve an unmarked control or its uniquely associated label on the same row."""
    if target.signal != "vlm" or (target.node and target.node["role"] not in {"AXStaticText", "AXGroup"}):
        return target.node
    visible = visible_nodes(obs)
    covering = [n for n in visible if inside(n["frame"], target.x, target.y)]
    direct = [n for n in covering if n["role"] in TOGGLES | TEXT_INPUTS or toggle_state(n) is not None]
    if direct:
        return direct[0] if len(direct) == 1 else None
    matches = []
    for control in visible:
        if control["role"] not in label_roles:
            continue
        name = (control.get("title") or control.get("description") or "").strip().casefold()
        if not name:
            continue
        frame = control["frame"]
        for label in covering:
            if label["role"] not in {"AXStaticText", "AXGroup"}:
                continue
            names = {str(label.get(k) or "").strip().casefold() for k in ("title", "description", "value")}
            if name not in names:
                continue
            # Label and control must share a row (or the named group must contain the control).
            box = label["frame"]
            gap = max(box["x"] - frame["x"] - frame["w"], frame["x"] - box["x"] - box["w"], 0)
            row_radius = max(frame["h"] / 2, min(box["h"] / 2, 14))
            same_row = abs(target.y - center(frame)[1]) <= row_radius and box["h"] <= max(40, 2 * frame["h"])
            container = control.get("parent")
            related = container is not None and (
                label.get("parent") == container
                or label in ancestors(control, obs)
                or any(n.get("idx") == container for n in ancestors(label, obs))
            )
            if related and same_row and gap <= max(24, frame["h"] * 2):
                matches.append(control)
                break
    return matches[0] if len(matches) == 1 else None


def in_web_area(node, parents):
    """Selectors keep five ancestors, but the page can be arbitrarily deep."""
    seen = set()
    while node:
        if node["role"] == "AXWebArea":
            return True
        parent = node.get("parent")
        if parent in seen or (parent not in (None, -1) and parent not in parents):
            return None  # A broken parent chain cannot establish either side.
        seen.add(parent)
        node = parents.get(parent)
    return False


def toggle_name(label):
    words = re.findall(r"\w+", (label or "").casefold())
    if words[-1:] in (["checkbox"], ["switch"]):
        words.pop()
    # A common rename is a change of number in the final noun.
    if words and len(words[-1]) > 3 and words[-1].endswith("s") and not words[-1].endswith("ss"):
        words[-1] = words[-1][:-1]
    return words


def row_caption(node, obs):
    """The text on a control's row, left of it: System Settings names its switches this way."""
    frame = node.get("frame")
    if not frame:
        return None
    middle = frame["y"] + frame["h"] / 2
    captions = [
        n
        for n in nodes(obs)
        if n["role"] == "AXStaticText"
        and n.get("parent") == node.get("parent")
        and n.get("frame")
        and n["frame"]["y"] <= middle <= n["frame"]["y"] + n["frame"]["h"]
        and n["frame"]["x"] + n["frame"]["w"] <= frame["x"]
    ]
    nearest = max(captions, key=lambda n: n["frame"]["x"] + n["frame"]["w"], default=None)
    return nearest and str(nearest.get("value") or nearest.get("title") or "").strip()


def of_the_clicked_window(entry, node):
    """`node`, found in the look after a click, belongs to the clicked window: their window numbers,
    where both are known, agree, or the node sits in a sheet or dialog of the look, which may carry
    a number of its own (fix-1's hot-corner sheet). Codex, round 31: a control at the point in the
    app's next window was learned for the click."""
    before, after = entry.observation.get("window_number"), entry.after.get("window_number")
    if before is None or after is None or before == after:
        return True
    chain = ancestor_chain(node, entry.after)
    return any(p["role"] == "AXSheet" or p.get("subrole") in DIALOG_SUBROLES for p in chain)


def observed_toggle_after(entry):
    """A partial or stale tree may first expose the clicked checkbox after dispatch."""
    if not entry.after or not all(
        entry.observation.get(k) == entry.after.get(k) for k in ("bundle_id", "window_frame", "window_title")
    ):
        return None
    target = entry.target
    later = coordinate_control(Target(target.x, target.y, None, target.signal), entry.after)
    if later and later["role"] in TOGGLES and of_the_clicked_window(entry, later):
        name = toggle_name(later.get("title") or later.get("description") or row_caption(later, entry.after))
        if name and name == toggle_name(entry.action.get("label")):
            return later
    return None


def observed_control_after(entry):
    """A click answered from the screenshot while the tree still showed the window behind a new
    sheet takes the control the next read finds at its point, when the click's label reads that
    control's name and no other control there.

    fix-1, hot corner: the read after "Hot Corners…" still held the Desktop & Dock pane, so the
    model clicked "Bottom-right hot corner dropdown" by its place. The step compiled with no
    control, replayed by its picture, and missed in Dark mode. The next read showed the sheet,
    with the pop-up "Bottom Right Hot Corner" (and its open menu's current item) at that point.
    """
    a, t = entry.action, entry.target
    if (
        a["action"] != "click"
        or t.signal != "vlm"
        or not entry.after
        or not a.get("label")
        or entry.observation.get("bundle_id") != entry.after.get("bundle_id")
    ):
        return None
    if any(
        n["role"] in CONTENT_TARGETS | {"AXStaticText"}
        and inside(n.get("frame"), t.x, t.y)
        and text_reads_label(a["label"], text_of(n))
        for n in visible_nodes(entry.observation)
    ):
        # The tree was current: it showed the text the click landed on, so a control at the point
        # afterwards is the click's result, not its target. full-haiku-35, VS Code: the Quick Open
        # row "target_module.py" opened the file, whose editor tab then sat under the point.
        # Only text, rows, cells and icons count: a window or group named "Export" around the point
        # says nothing about what was under it.
        return None
    named = [
        n
        for n in visible_nodes(entry.after)
        if n["role"] in POINTER_CONTROLS
        and inside(n.get("frame"), t.x, t.y)
        and (name := n.get("title") or n.get("description"))
        and reads(a["label"], name)
    ]
    return named[0] if len(named) == 1 and of_the_clicked_window(entry, named[0]) else None


CLICK_ACTIONS = {"click", "double_click"}


def text_reads_label(label, text):
    """The text at a click point reads its label: word for word, or with every separator gone.
    fix38-check-3, VS Code: the Quick Open row is one run-together text
    ("target_module.pysrc/app/corefile results") for the label "target_module.py src/app/core"."""
    if reads(label, text):
        return True
    if len(re.findall(r"\w+", label or "")) < 2:
        return False  # one word ("Export") still needs a whole word: "Exported yesterday" is not it
    short = re.sub(r"[\W_]+", "", (label or "").casefold())
    return len(short) >= 6 and short in re.sub(r"[\W_]+", "", (text or "").casefold())


def reads(label, name):
    """One text contains the other, word for word."""
    left, right = (re.findall(r"\w+", (text or "").casefold()) for text in (label, name))
    short, long = sorted((left, right), key=len)
    return bool(short) and any(long[i : i + len(short)] == short for i in range(len(long) - len(short) + 1))


def label_names(label, node):
    """The model's label reads this control's name. A text input passes: a click into it is
    labeled by the text it lands on."""
    name = node.get("title") or node.get("description")
    if node["role"] in TEXT_INPUTS or not name or not label:
        return True
    return reads(label, name)


def retargeted_miss(first, retry):
    """full-haiku-32, VS Code edit JSON: the learning run double-clicked "west" above the editor,
    on the breadcrumb bar, and hit no control. Its next click, "west in survey.json text area",
    landed in the editor and the run went on from there. The miss compiled to a step with no
    selector, which a moved replay could not repair."""
    if not (
        first.action["action"] in CLICK_ACTIONS
        and retry.action["action"] in CLICK_ACTIONS
        and first.target.signal == "vlm"
        and first.target.node is None
        and retry.target.node is not None
        and not first.action.get("postcondition_ax_contains")
        and reads(first.action.get("label"), retry.action.get("label"))
        # A same-label retry keeps the miss and lends it the retry's selector (the legacy pairing):
        # the first click may have hit a control that its sparse tree did not show yet.
        and (first.action.get("label") or "").casefold() != (retry.action.get("label") or "").casefold()
        and same_look(first.observation, retry.observation)
    ):
        return False
    return not inside(retry.target.node.get("frame"), first.target.x, first.target.y)


def wrong_mark_click(first, retry):
    """fixes-haiku-31, exporter: the model answered "Save" with the number of the File name field
    beside it. Nothing changed, and its next answer clicked the Save button by its own number."""
    label = first.action.get("label")
    node, again = first.target.node, retry.target.node
    return bool(
        first.action["action"] == retry.action["action"] == "click"
        and first.target.signal == retry.target.signal == "ax"
        and node
        and again
        and label
        and retry.action.get("label") == label
        and not first.action.get("postcondition_ax_contains")
        and not reads(label, node.get("title") or node.get("description"))
        and reads(label, again.get("title") or again.get("description"))
        and same_look(first.observation, retry.observation)
        and first.observed_noop()
    )


def beside_toggle(target, node):
    box = node["frame"]
    gap = max(box["x"] - target.x, target.x - box["x"] - box["w"], 0)
    return box["y"] <= target.y < box["y"] + box["h"] and 0 < gap <= min(32, box["h"])


def pointer_side(node, obs, target):
    if node:
        return in_web_area(node, {n["idx"]: n for n in nodes(obs) if "idx" in n})
    if any(n["role"] == "AXWebArea" and inside(n.get("frame"), target.x, target.y) for n in nodes(obs)):
        return True
    if native_window(obs):
        # fixes-haiku-27, Finder rename: a learned click that missed the icon had no side, so the
        # dark replay's repair onto the icon was refused although Finder shows no page at all.
        return False
    return None


LABEL_STOP_WORDS = {
    "the", "and", "for", "with", "into", "from", "this", "that", "first", "second", "third", "word", "click",
    "select",
}


def label_words(label):
    """The words that say what a step is about, for comparing two labels."""
    return {w for w in re.findall(r"\w+", (label or "").casefold()) if len(w) >= 3} - LABEL_STOP_WORDS


def selection_evidence(entry):
    """New text that names what a click on content selected ("Selected shape-blue").

    A click that hit no control replays by its picture, and the picture fingerprint ignores
    color: the canvas replay selected the orange rectangle for the blue one and reported success.
    """
    if not entry.after or entry.target.node is not None:
        return None
    words = label_words(entry.action.get("label"))
    found = {
        text
        for n in nodes(entry.after)
        if n["role"] == "AXStaticText"
        for text in (n.get("title"), n.get("value"))
        if isinstance(text, str)
        and text.strip()
        and len(text) <= 80
        and words & label_words(text)
        and not contains(entry.observation, text)
    }
    return found.pop() if len(found) == 1 else None


# Things a click selects that are not controls: Finder's file icons, table cells and rows.
CONTENT_TARGETS = {"AXImage", "AXCell", "AXRow"}
CONTENT_KINDS = {"icon", "file", "folder", "item", "row", "cell"}


def named_pointer_candidates(target, label, obs):
    for node in visible_nodes(obs):
        role = node["role"]
        name = node.get("title") or node.get("description") or ""
        at_point = inside(node["frame"], target.x, target.y)
        if role in TOGGLES:
            if toggle_name(name) == toggle_name(label) and (at_point or beside_toggle(target, node)):
                yield node
        elif role in INTERACTIVE | TEXT_INPUTS and at_point and name.casefold() == label.casefold():
            yield node


def named_content(entry):
    """The one named icon, cell or row under a coordinate click whose name is the step's label.

    A coordinate answer binds only to marked controls, so a click on a Finder icon (an AXImage
    named "draft.txt") compiled with no selector: its replay relied on the image fingerprint,
    which a dark appearance defeats, and a repair had nothing to check its answer against.
    """
    target, label = entry.target, (entry.action.get("label") or "").strip().casefold()
    if target.node is not None or target.x is None or not label:
        return None
    # The model often names the kind too: "draft.txt icon" for the icon named "draft.txt".
    words = label.rsplit(" ", 1)
    names = {label, words[0]} if len(words) == 2 and words[1] in CONTENT_KINDS else {label}
    matches = [
        n
        for n in visible_nodes(entry.observation)
        if n["role"] in CONTENT_TARGETS
        and inside(n.get("frame"), target.x, target.y)
        and (n.get("title") or n.get("description") or "").strip().casefold() in names
    ]
    return matches[0] if len(matches) == 1 else None


def text_of(node):
    value = node.get("value")
    return (node.get("title") or node.get("description") or (value if isinstance(value, str) else "")).strip()


def identified_text(entry):
    """The one native text with an identifier under a coordinate click that reads the step's label.

    A System Settings sidebar row is an unnamed AXRow; only its AXStaticText reads "Desktop &
    Dock", and it carries the pane's identifier (com.apple.Desktop-Settings.extension). Without
    it the click compiled with no selector: a dark appearance defeated its image fingerprint,
    and the repair had no stored kind to check the model's answer against.
    """
    target, label = entry.target, (entry.action.get("label") or "").strip().casefold()
    if entry.action["action"] != "click" or target.node is not None or target.x is None or not label:
        return None
    obs = entry.observation
    parents = {n["idx"]: n for n in nodes(obs) if "idx" in n}
    matches = [
        n
        for n in visible_nodes(obs)
        if n["role"] == "AXStaticText"
        and n.get("identifier")
        and inside(n.get("frame"), target.x, target.y)
        and text_of(n).casefold() == label
        and not in_web_area(n, parents)
    ]
    return matches[0] if len(matches) == 1 else None


def learned_pointer(entry, selector, following=None):
    """Recover pointer identity from the learning run, including a confirmed AX retry."""
    obs, target = entry.observation, entry.target
    side = pointer_side(target.node, obs, target)
    if side is None and selector and len(found := selector_candidates(selector, obs)) == 1:
        # A coordinate click bound to a node after the fact (a sidebar text) takes that node's
        # side. Five stored ancestors rarely reach the window, so the selector cannot tell.
        side = pointer_side(found[0], obs, target)
    label = entry.action.get("label")
    if not selector and entry.action["action"] == "click" and label:
        # Prefer direct evidence at the recorded point. A control may first appear
        # in AX immediately after dispatch.
        for snapshot in (obs, entry.after):
            if not snapshot or not same_look(obs, snapshot):
                break
            matches = list(named_pointer_candidates(target, label, snapshot))
            if matches:
                if len(matches) == 1:
                    node = matches[0]
                    observed_side = pointer_side(node, snapshot, target)
                    if side is None or observed_side == side:
                        selector, side = node, observed_side
                break
        if (
            not selector
            and following
            and following.action["action"] == "click"
            and following.action.get("label") == label
            and following.target.signal == "ax"
            and following.target.node
            and same_look(obs, following.observation)
        ):
            node = following.target.node
            retry_side = pointer_side(node, following.observation, following.target)
            if side is None or retry_side == side:
                selector, side = node, retry_side
    guard = {
        k: selector[k] for k in ("role", "identifier", "title", "description") if (selector or {}).get(k)
    }
    if side is not None:
        guard["page"] = side
    elif "AXWebArea" in ((selector or {}).get("ancestor_roles") or []):
        guard["page"] = True
    return guard


# A typed line break is a Return press (the daemon sends the key), which a single-line field does
# not keep: "00:00:04.000\n" commits the value 00:00:04.000.
LINE_BREAKS = "\r\n\x03"


def single_line_holds(value, text):
    """A single-line field's value is the typed text, or the text without the line breaks at its end
    (runner.field_holds, as the replay checks it)."""
    if not isinstance(text, str):
        return False
    return value == text or (text.rstrip(LINE_BREAKS) != text and value == text.rstrip(LINE_BREAKS))


REPEATED_CONTAINERS = {"AXRow", "AXCell", "AXTable", "AXOutline", "AXList", "AXGrid"}
IDENTITY_KEYS = ("identifier", "role", "subrole", "title", "description")


WINDOW_KEYS = ("bundle_id", "window_title", "window_frame", "window_number")


def tree_frame(obs):
    """The window's frame as its tree gives it (the AX frame), when it has a size; else the look's
    own. A look with a screenshot reports the captured frame, a point off the tree's (Codex, round
    27); a toolkit may report a zero-size AX frame (round 28)."""
    frame = (obs.get("ax_tree_json") or {}).get("window_frame")
    if frame and frame.get("w", 0) > 0 and frame.get("h", 0) > 0:
        return frame
    return obs.get("window_frame")


def window_scope(obs, keys):
    """The app and window `obs` shows, for `keys`, its frame from the tree (`tree_frame`)."""
    return {k: tree_frame(obs) if k == "window_frame" else obs.get(k) for k in keys}


WINDOW_ROLES = {"AXWindow", "AXWebArea", "AXSheet", "AXApplication"}  # their titles track documents


def named_owners(roles, titles):
    """The titles of the named ancestors below the nearest page, sheet or window, nearest first."""
    names = []
    for role, title in zip(roles, titles, strict=False):
        if role in WINDOW_ROLES:
            break
        if title:
            names.append(title)
    return names


def owner_chain(node, obs):
    """The node's ancestors below the nearest page, sheet, dialog or window. Above it, groups are
    named for the document (VS Code's "ports.txt" around its web area: Codex, round 30)."""
    chain = []
    for p in ancestor_chain(node, obs):
        if p["role"] in WINDOW_ROLES or p.get("subrole") in DIALOG_SUBROLES:
            break
        chain.append(p)
    return chain


def field_owner_names(field, obs):
    """The named owners of the field (`owner_chain`), nearest first."""
    return [t for p in owner_chain(field, obs) if (t := p.get("title"))]


def field_boundary(field, obs):
    """The field's nearest page, sheet, dialog or window: its role and subrole, and a sheet's or
    dialog's own name (a page's or window's names its document). With the dialog gone, a page's
    field of the same name sits under another (Codex, round 31: "Edit shipping")."""
    for p in ancestor_chain(field, obs):
        if p["role"] in WINDOW_ROLES or p.get("subrole") in DIALOG_SUBROLES:
            dialog = p["role"] == "AXSheet" or p.get("subrole") in DIALOG_SUBROLES
            return [p["role"], p.get("subrole"), (p.get("title") or p.get("description")) if dialog else None]
    return None


def field_ancestry(field, obs):
    """The stable identifiers of the field's owners (`owner_chain`): an unnamed group identified as
    shipping-address tells its Name from billing-address's (Codex, round 30)."""
    return [i for p in owner_chain(field, obs) if (i := stable_identifier(p.get("identifier")))]


# One window by its raw look: app, title, frame as captured, and number. For two looks read the
# same way (a picture and its tree, a look and the next); `same_window` compares the tree's frame.
LOOK_KEYS = ("bundle_id", "window_title", "window_frame", "window_number")


def same_look(a, b):
    """The two looks are of one window (LOOK_KEYS): another window with the same app, title and
    frame differs by its number (Codex, round 30: window A's tree on window B's picture)."""
    return all(a.get(k) == b.get(k) for k in LOOK_KEYS)


def same_window(a, b):
    """The two looks show one window: the same app, title, frame (the tree's: `tree_frame`) and
    window number. One canonical comparison for learning, waits and readback (Codex, round 29: a
    capture's border made learning refuse what the replay accepts)."""
    return window_scope(a, WINDOW_KEYS) == window_scope(b, WINDOW_KEYS)


def chain_names(node, obs):
    """The roles and names of every ancestor, nearest first: unnamed groups titled Shipping and
    Billing tell two Name fields apart where no identifier does (Codex, round 27)."""
    return [(p["role"], p.get("title") or p.get("description")) for p in ancestor_chain(node, obs)]


def only_match(node, obs):
    """`node` is the one element its selector finds in `obs`, its index aside (Codex, round 27: a
    prefilled copy that appeared after the typing was learned as index 1)."""
    bare = {k: v for k, v in selector_for(node, obs).items() if k != "index"}
    return selector_candidates(bare, obs) == [node]


def kept_field(before_node, before, after_node, after):
    """The field after the typing is the one before it, whose value the typing changed: the same
    element (`same_identity`), the only one of its kind after the typing (the callers found it the
    only one before), under the same ancestors (by stable identifier, role and name), in the same
    window, with a value read before (an unread value is no evidence of a change: Codex, round
    27)."""
    return (
        same_identity(before_node, after_node)
        and before_node.get("value") is not None
        and before_node.get("value") != after_node.get("value")
        and only_match(after_node, after)
        and ancestor_ids(before_node, before) == ancestor_ids(after_node, after)
        and chain_names(before_node, before) == chain_names(after_node, after)
        and same_window(before, after)
    )


def same_identity(a, b):
    """The same element by what AX says it is (`skill_executor.same_element`), absent equal to empty.

    Codex: before the typing the focus was an AXTextField "Query" with identifier articleFind;
    after it, an AXSearchField "Query" with no identifier held the text. A unique title stops the
    candidates narrowing before subrole and identifier, so learning took the replacement for the
    field that was typed into."""
    if a is None or b is None:
        return False
    return all((a.get(k) or None) == (b.get(k) or None) for k in IDENTITY_KEYS)


def ancestor_chain(node, obs):
    """Every ancestor of the node, nearest first. (A stored selector keeps only five.)"""
    by_index = {n.get("idx"): n for n in nodes(obs)}
    chain = []
    while (node := by_index.get(node.get("parent", -1))) is not None and len(chain) < 64:
        chain.append(node)
    return chain


def ancestor_ids(node, obs):
    """The stable identifiers of the node's ancestors, nearest first."""
    return [i for p in ancestor_chain(node, obs) if (i := stable_identifier(p.get("identifier")))]


def named_by_identifier(selector, before, after):
    """The learned field's context when a stable identifier named it alone, or None. Only such a
    field's late focus may be taken by a replay (SkillExecutor.focus_named_field).

    Exactly one element carried the identifier before the typing and after it, in whole trees,
    and before it that element had the focus: it took the keys (Codex: a copy that showed the
    typed value is another field). It sits in no repeated container: rows share identifiers, even
    when one row is shown (Codex). The context is the stable identifiers of its ancestors, the
    same before and after: an editor reused for Shipping and Billing differs only there (Codex)."""
    stored = stable_identifier(selector.get("identifier"))
    if not stored or not before or not after:
        return None
    if any((obs.get("ax_tree_json") or {}).get("truncated") for obs in (before, after)):
        return None  # a cut tree may leave out the field's twin (Codex)
    if not same_window(before, after):
        return None  # the look after is of another window (Codex, fourteenth round)
    took = [n for n in nodes(before) if n.get("identifier") == stored]
    shown = [n for n in nodes(after) if n.get("identifier") == stored]
    if len(took) != 1 or len(shown) != 1 or not took[0].get("focused"):
        return None
    if any(p["role"] in REPEATED_CONTAINERS for p in ancestor_chain(took[0], before)):
        return None
    context = ancestor_ids(took[0], before)
    return context if ancestor_ids(shown[0], after) == context else None


def search_field_context(selector, before, after):
    """The learned field's context when it is a search field with no stable identifier that took
    the keys, or None. Besides a named field (`named_by_identifier`), only such a field's late
    focus may be waited for (SkillExecutor.focus_named_field).

    full-haiku-45, Notes search: the learning run clicked Search and typed into the search field
    that opened, which has no identifier. A replay looked right after the click, before the field
    had the focus, and stopped with FOCUS_CHANGED (full-haiku-42's replay had looked a moment
    later). The field is the selector's only match, before the typing (where it had the focus) and
    after it, in whole trees of one window, in no repeated container, under the same stable
    ancestor identifiers."""
    if selector.get("subrole") != "AXSearchField" or stable_identifier(selector.get("identifier")):
        return None  # a field with an identifier is named by it, or by nothing (`named_by_identifier`)
    if not before or not after:
        return None
    if any((obs.get("ax_tree_json") or {}).get("truncated") for obs in (before, after)):
        return None
    if not same_window(before, after):
        return None

    def field(obs):
        # The only field the selector finds: with no name or identifier, an index would tell
        # apart only twins, and one twin could stand in for the other at replay (Fable review).
        group = selector_candidates(selector, obs)
        return group[0] if len(group) == 1 else None

    took, shown = field(before), field(after)
    if took is None or shown is None or not took.get("focused"):
        return None
    if not same_identity(took, shown) or took.get("subrole") != "AXSearchField":
        return None  # the field that had the keys is not the one showing them (same_identity)
    if any(p["role"] in REPEATED_CONTAINERS for p in ancestor_chain(took, before)):
        return None
    context = ancestor_ids(took, before)
    return context if ancestor_ids(shown, after) == context else None


def whole_field_selector(entry):
    """Recognize a full-field edit only when its AX result supplies the evidence."""
    if entry.action["action"] != "type" or not entry.after:
        return None
    text = entry.action.get("text")
    if not isinstance(text, str) or not text.rstrip(LINE_BREAKS):
        return None  # only a Return: no value was written (Codex: an empty field passed for one)
    if not any(n.get("role") in {"AXWindow", "AXSheet"} for n in nodes(entry.observation)):
        return None  # no window read before typing: nothing says which field took the text (Codex)
    prior = next((n for n in nodes(entry.observation) if n.get("focused") and n["role"] in TEXT_INPUTS), None)
    # A Qt spin box reports the focus itself; its one text field takes the keys (Shotcut's player
    # position; Codex: the replay then skipped select-all and typed after the old value).
    prior = prior or spin_box_field(entry.observation)
    if prior is None and (entry.observation.get("ax_tree_json") or {}).get("truncated"):
        return None  # a cut tree may have left out the focused field (Codex)
    if prior is None and any(
        n.get("focused") and n.get("role") == "AXIncrementor" for n in nodes(entry.observation)
    ):
        return None  # a focused spin box whose field cannot be told: no evidence which one (Codex)
    if prior:
        if prior["role"] not in SINGLE_LINE_INPUTS:
            return None
        selector = selector_for(prior, entry.observation)
        matches = selector_candidates(selector, entry.after)
        index = selector["index"]
        field = matches[index] if index < len(matches) else None
        if field is not None and not spin_box_owner_matches(selector, field, entry.after):
            return None  # another spin box's field took its place (Codex: Duration for Current position)
        if field is not None and not same_identity(field, prior):
            return None  # another element holds the text (same_identity)
        if field is not None and (
            field_owner_names(prior, entry.observation) != field_owner_names(field, entry.after)
            or ancestor_ids(prior, entry.observation) != ancestor_ids(field, entry.after)
        ):
            return None  # Billing's Name shows the text Shipping's took (Codex, round 29)
    else:
        if (entry.after.get("ax_tree_json") or {}).get("truncated"):
            return None  # a cut tree may have left out the field itself, so "the only one" says nothing
        field = next((n for n in nodes(entry.after) if n.get("focused") and n["role"] in TEXT_INPUTS), None)
        if field is not None:
            # With no focus read before the typing, the field must be found there, the same
            # element under the same owners in the same window, and its value must have changed;
            # else nothing says it is the one that took the keys (Codex, rounds 25 and 26: a field
            # that already held the text, and Billing's Name for Shipping's).
            earlier = selector_candidates(selector_for(field, entry.after), entry.observation)
            if len(earlier) != 1 or not kept_field(earlier[0], entry.observation, field, entry.after):
                return None
        if field is None:
            # Some trees omit the focus flag. Require one identifiable field whose value
            # actually changed to the typed text, so unrelated equal values do not count.
            changed = []
            for node in nodes(entry.after):
                if node["role"] not in SINGLE_LINE_INPUTS or not single_line_holds(
                    node.get("value"), entry.action["text"]
                ):
                    continue
                candidates = selector_candidates(selector_for(node, entry.after), entry.observation)
                if (
                    len(candidates) == 1
                    and candidates[0].get("value") not in (None, node["value"])
                    and kept_field(candidates[0], entry.observation, node, entry.after)  # Codex, 25 and 26
                ):
                    changed.append(node)
            if len(changed) == 1:
                field = changed[0]
    if field and field["role"] in SINGLE_LINE_INPUTS and single_line_holds(field.get("value"), text):
        return selector_for(field, entry.after)
    return None


def typing_recipient(entry):
    """The selector of the single-line field that had the focus before a typing step, when another
    field shows the typed text afterwards: whole-field learning rejects it (`whole_field_selector`),
    yet the keys went where the focus was. Its replay types only into that field, with no select-all
    (Codex, round 30: with no field learned, Billing's Name took the keys when it had the focus).
    None when nothing shows the text (an unreadable value, a box cleared on Return): the typing is
    then replayed as learned, into the focus."""
    if entry.action["action"] != "type" or not entry.after:
        return None
    text = entry.action.get("text")
    if not isinstance(text, str) or not text.rstrip(LINE_BREAKS):
        return None
    prior = next((n for n in nodes(entry.observation) if n.get("focused") and n["role"] in TEXT_INPUTS), None)
    prior = prior or spin_box_field(entry.observation)
    if prior is None or prior["role"] not in SINGLE_LINE_INPUTS:
        return None
    if not any(
        n["role"] in SINGLE_LINE_INPUTS and single_line_holds(n.get("value"), text)
        for n in nodes(entry.after)
    ):
        return None
    return selector_for(prior, entry.observation)


def inside(frame, x, y):
    return (
        frame
        and x is not None
        and y is not None
        and frame["x"] <= x < frame["x"] + frame["w"]
        and frame["y"] <= y < frame["y"] + frame["h"]
    )


TEXT_SIZE_TOLERANCE = 1.0  # points: a text area this close to its learned size shows the same text


TEXT_DIGEST_CAP = 200  # the daemon sends at most this many characters of a value (runner.VALUE_CAP)


def text_digest(node):
    """A short digest of a text area's whole text, or None when the tree gave none or may have cut it."""
    value = (node or {}).get("value")
    if not isinstance(value, str) or not value or len(value) >= TEXT_DIGEST_CAP:
        return None
    return hashlib.sha1(value.encode()).hexdigest()[:16]


def text_offset(target, node):
    """Where a word was clicked inside its text area: the offset from the area's top-left corner,
    with the area's size and a digest of its text then (the word's evidence)."""
    frame = node["frame"]
    return {
        "dx": round(target.x - frame["x"], 1),
        "dy": round(target.y - frame["y"], 1),
        "w": frame["w"],
        "h": frame["h"],
        "text": text_digest(node),
    }


def word_evidence(offset):
    """A stored word offset with its text's digest, as a dict; None without a digest. The first
    stored format was a list [dx, dy, w, h, digest] (Codex, eighth review)."""
    if isinstance(offset, list) and len(offset) == 5:
        offset = dict(zip(("dx", "dy", "w", "h", "text"), offset, strict=True))
    return offset if isinstance(offset, dict) and offset.get("text") else None


def offset_point(offset, node):
    """The learned word position in the live text area, or None unless it shows the same text at
    the same size (Codex, sixth review: a same-size area with other text put another word there)."""
    frame = (node or {}).get("frame")
    offset = word_evidence(offset)
    if not offset or not frame:
        return None
    if text_digest(node) != offset["text"]:
        return None
    if max(abs(frame["w"] - offset["w"]), abs(frame["h"] - offset["h"])) > TEXT_SIZE_TOLERANCE:
        return None
    return frame["x"] + offset["dx"], frame["y"] + offset["dy"]


def same_label(left, right):
    """Two labels for one control: the model writes "Clock Options..." for "Clock Options…"."""
    def norm(text):
        return " ".join((text or "").replace("...", "…").split()).casefold()

    return bool(norm(left)) and norm(left) == norm(right)


def missed_content_click(first, retry):
    """A click by its point that hit no control and changed nothing on screen, redone at another
    point with the same label by a click that selected what the label names.

    full-haiku-43, canvas duplicate shape, arm C: the learning run clicked "Blue rectangle" off
    the shape (still "Nothing selected") and again on it ("Selected shape-blue"). The skill kept
    both clicks. The moved replay's repair of the first one selected the shape, so the repair of
    the second proposed Duplicate and was refused (HEAL_ACTION_CHANGED).
    """
    if not (
        first.action["action"] in CLICK_ACTIONS
        and retry.action["action"] == first.action["action"]
        and first.target.node is None
        and not first.action.get("postcondition_ax_contains")
        and same_label(first.action.get("label"), retry.action.get("label"))
        and same_look(first.observation, retry.observation)
    ):
        return False
    points = (first.target.x, first.target.y, retry.target.x, retry.target.y)
    if None in points:
        return False  # a recorded step known by its selector alone (Codex)
    # Another point, not a second press on the first one (two clicks may be meant: a
    # double-click by hand).
    if max(abs(points[0] - points[2]), abs(points[1] - points[3])) < 4:
        return False
    if first.unchanged is False or first.after is None:
        return False  # its tree hash says it changed something, or nothing was seen after it
    # The miss left the screen exactly as it was, right after it and up to the retry: tree and
    # every pixel (a two-point drawing tool's first click may show only faintly; Codex). The
    # retry, a click on no control, then put up text saying it selected what the label names.
    looks = (first.observation, first.after, retry.observation)
    state = screen_state(first.observation)
    evidence = selection_evidence(retry)
    return (
        state is not None
        and all(screen_state(look) == state for look in looks[1:])
        and all(marked(look) == marked(first.observation) for look in looks[1:])
        and all(same_pixels(first.observation, look) for look in looks[1:])
        and affirms_selection(evidence)
        # The words it shares with the label say which thing, not only what kind ("Selected red
        # rectangle" for "Blue rectangle" shares only "rectangle"; Codex).
        and bool((label_words(evidence) & label_words(retry.action.get("label"))) - KIND_WORDS)
    )


KIND_WORDS = {
    "shape", "rectangle", "circle", "square", "ellipse", "oval", "triangle", "line", "item", "object",
    "element", "box", "row", "cell", "file", "folder", "icon", "image", "text", "layer",
}


def marked(obs):
    """What each node can do and has, beyond its text and place: focused, enabled, its actions. A
    click can change these and nothing else in the tree or the picture (Codex: Duplicate became
    enabled)."""
    return {
        (n.get("role"), n.get("title"), n.get("description"), n.get("identifier"), bool(n.get("focused")),
         n.get("enabled", True), tuple(n.get("actions") or ()))
        for n in nodes(obs)
    }


NOT_SELECTED = re.compile(r"\b(no|not|nothing|none|unavailable|cannot|can't|failed|error|unable)\b", re.I)


def affirms_selection(text):
    """Text that reports a selection ("Selected shape-blue"), not one that asks for it ("… must be
    selected first") or says it failed (Codex)."""
    return bool(text) and re.match(r"\s*selected\b", text, re.I) is not None and not NOT_SELECTED.search(text)


def same_pixels(before, after):
    """Two window images with every pixel the same. False when either cannot be read."""
    first, second = decode_image(before.get("window_b64")), decode_image(after.get("window_b64"))
    if first is None or second is None or first.size != second.size:
        return False
    return ImageChops.difference(first.convert("RGB"), second.convert("RGB")).getbbox() is None


def missed_button_click(first, retry):
    """A coordinate miss followed by a named AX retry of the same visible button.

    demo-rec-3, Settings clock: the tree read right after clicking "Menu Bar" still held the
    General pane, with no title, so the model clicked "Clock Options..." by its place in the
    screenshot, 13 points above the button. Nothing happened; its next answer clicked the
    button by number. The miss compiled to a step with no control, which Dark mode could not
    repair. A miss in a tree with no title counts as the same window.
    """
    if not (
        first.action["action"] == retry.action["action"] == "click"
        and first.target.signal == "vlm"
        and first.target.node is None
        and retry.target.signal == "ax"
        and retry.target.node
        and retry.target.node["role"] == "AXButton"
        and same_label(first.action.get("label"), retry.action.get("label"))
        and not first.action.get("postcondition_ax_contains")
        and all(first.observation.get(k) == retry.observation.get(k) for k in ("bundle_id", "window_frame"))
        and first.observation.get("window_title") in (None, "", retry.observation.get("window_title"))
    ):
        return False
    frame = retry.target.node["frame"]
    # An AX retry of the same button in a stable window can correct a miss beside it.
    # Never erase a click that hit another control or the button itself.
    already_visible = any(
        n["role"] == "AXButton"
        and n.get("frame") == frame
        and same_label(n.get("title") or n.get("description"), first.action["label"])
        for n in nodes(first.observation)
    )
    # The tree after the miss shows no control at its point: it hit nothing that could act.
    hit_nothing = not any(
        n["role"] in POINTER_CONTROLS and inside(n.get("frame"), first.target.x, first.target.y)
        for n in visible_nodes(retry.observation)
    )
    return (already_visible or first.observed_noop() or hit_nothing) and not inside(
        frame, first.target.x, first.target.y
    )


TEXT_CONTENT = {"AXStaticText", "AXTextArea"}
# AXMenu: a long pop-up menu scrolls too (Keyboard Shortcuts' Application menu, fix-1).
SCROLL_CONTAINERS = {"AXOutline", "AXTable", "AXList", "AXBrowser", "AXScrollArea", "AXMenu"}


def smallest_under(obs, x, y, roles):
    boxes = [n for n in visible_nodes(obs) if n["role"] in roles and inside(n.get("frame"), x, y)]
    if not boxes:
        return None
    return min(
        boxes,
        key=lambda n: (n["frame"]["w"] * n["frame"]["h"], not (n.get("title") or n.get("description"))),
    )


def scroll_container(entry):
    """The list a learned scroll moved: the smallest scrollable container under its point.

    A scroll stored only by its picture fails once the list has moved (the rows under the
    pointer are what scrolling changes), so a Settings replay healed its sidebar scroll.
    """
    t = entry.target
    if entry.action["action"] != "scroll" or t.x is None or t.y is None:
        return None
    return smallest_under(entry.observation, t.x, t.y, SCROLL_CONTAINERS)


def superseded_selection(first, second):
    """Two word selections in a row in the same text: the second replaces the first.

    A learning run double-clicked beside "shipped", then on it. Replayed, the first step
    selected "shipped" and the second could no longer find what it had selected.
    """
    a, b = first.action, second.action
    if not (a["action"] == b["action"] == "double_click") or a.get("modifiers") or b.get("modifiers"):
        return False
    if any(t.node is not None and t.node["role"] != "AXTextArea" for t in (first.target, second.target)):
        return False
    if any(t.x is None or t.y is None for t in (first.target, second.target)):
        return False
    if any(first.observation.get(k) != second.observation.get(k) for k in ("bundle_id", "window_frame")):
        return False
    one = smallest_under(first.observation, first.target.x, first.target.y, TEXT_CONTENT)
    two = smallest_under(second.observation, second.target.x, second.target.y, TEXT_CONTENT)
    return bool(one and two and (one["role"], one["frame"]) == (two["role"], two["frame"]))


def compress(entries):
    kept = []
    previous = None
    for item in entries:
        a = item.action
        if a["action"] in {"hover", "move", "mouse_move", "cursor_move"} or a.get("dead_click"):
            continue
        if a["action"] == "undo" or (
            a["action"] == "hotkey" and (a.get("key") or "").lower() == "z" and a.get("modifiers") == ["cmd"]
        ):
            if kept and kept[-1].action["action"] == "type":
                kept.pop()
                previous = kept[-1] if kept else None
                continue
            if a["action"] == "undo":
                continue
        if previous and kept and kept[-1] is previous and (
            missed_button_click(previous, item)
            or wrong_mark_click(previous, item)
            or retargeted_miss(previous, item)
            or missed_content_click(previous, item)
            or superseded_selection(previous, item)
        ):
            kept.pop()
            previous = kept[-1] if kept else None
        # The same action among other controls of its page is not a repeat (the next wizard
        # page's own "Next", taken after a look again showed the page had changed); a countdown
        # ticking, or another tab's title, does not make it another page (Codex).
        repeat = (
            previous
            and item.signature() == previous.signature()
            and owner_state(item.observation, item.target.node)
            == owner_state(previous.observation, previous.target.node)
        )
        if not (repeat and (previous.observed_noop() or item.observed_noop())):
            kept.append(item)
        previous = item
        if item.goal_achieved:
            break
    return drop_retried_attempts(kept)


def controls_state(obs):
    """The window and the controls a step could act on, by what they are; not text that changes
    by itself (a countdown) or focus."""
    shown = frozenset(
        (n["role"], n.get("subrole"), n.get("title"), n.get("description"), n.get("identifier"))
        for n in table(obs).values()
    )
    return obs.get("bundle_id"), obs.get("window_title"), shown


OWNER_ROLES = {"AXWebArea", "AXSheet"}


def owner_state(obs, node):
    """The controls of the page, sheet or dialog that holds `node`, by what they are; the whole
    window's (`controls_state`) when there is none or no node. A browser tab's title changing
    outside the page is not the page advancing (Codex)."""
    by_index = {n["idx"]: n for n in nodes(obs) if "idx" in n}
    owner = node and next(
        (
            p
            for p in parent_chain(node, by_index)
            if p["role"] in OWNER_ROLES or "dialog" in str(p.get("subrole") or "").lower()
        ),
        None,
    )
    if not owner:
        return controls_state(obs)
    shown = frozenset(
        (n["role"], n.get("subrole"), n.get("title"), n.get("description"), n.get("identifier"))
        for n in table(obs).values()
        if any(p is owner for p in parent_chain(n, by_index))
    )
    # The owner's own identity too: two dialogs one after the other, "Approve report A" and
    # "Approve report B", each with its Approve, are two approvals (Codex).
    who = tuple(owner.get(k) for k in ("role", "subrole", "title", "description", "identifier"))
    return obs.get("bundle_id"), who, shown


def in_view(obs):
    """The nodes a screen shows: all but those lying wholly outside a scroll area around them.

    full-haiku-45, Finder rename, learning: the sidebar's icons scrolled below its bottom edge
    changed size from one read to the next (11, 15 or 17 points high), so ten Returns that only
    took the file name in and out of editing never showed the same screen twice, and the cycle
    rule never told the model. Only a scroll area clips here, and only what it shows none of: a
    document taller than its scroll area, or a sheet hanging past its window, still counts
    (Fable review)."""
    by_index = {n["idx"]: n for n in nodes(obs) if "idx" in n}

    def clipped(node):
        frame = node.get("frame")
        return bool(frame) and any(
            p["role"] == "AXScrollArea" and (clip := p.get("frame")) and clip["w"] > 0 and clip["h"] > 0
            and not overlaps(frame, clip)
            for p in parent_chain(node, by_index)
        )

    return [n for n in nodes(obs) if not clipped(n)]


def overlaps(a, b):
    """Two frames share some area."""
    return (
        a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"]
        and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]
    )


def screen_state(obs):
    """What a screen shows, without keyboard focus (a closed palette hands focus elsewhere)."""
    shown = tuple(
        (
            n.get("role"),
            n.get("subrole"),
            n.get("title"),
            n.get("description"),
            str(n.get("value")),
            tuple(sorted((n.get("frame") or {}).items())),
        )
        for n in in_view(obs)
    )
    # Not the observation's window_frame: that is the frame of the captured image, which for one
    # alert is its window-list bounds (1 point of border) and, while it fades in, its AX frame
    # (full-haiku-40, Preview resize: the same alert alternated, so the loop OK, Return was never
    # one cycle). The tree's own window node carries the window's position.
    framed = any(
        n.get("parent", -1) == -1 and n.get("role") in ("AXWindow", "AXSheet") and n.get("frame")
        for n in nodes(obs)
    )
    if shown and not framed:
        # A tree with no framed window (only the menu bar) says nothing of where the window is:
        # then the captured frame does, within 2 points on every edge (its 1-point border aside;
        # Codex, tenth and eleventh reviews: rounding to a grid split frames on a grid line).
        shown += (NearFrame.of(obs.get("window_frame")),)
    return (obs.get("bundle_id"), obs.get("window_title"), shown) if shown else None


class NearFrame:
    """A captured window frame, equal to another within FRAME_TOLERANCE points on every edge."""

    def __init__(self, edges):
        self.edges = edges

    @classmethod
    def of(cls, frame):
        frame = frame or {}
        return cls(tuple(float(frame.get(k) or 0) for k in ("x", "y", "w", "h")))

    def __eq__(self, other):
        return isinstance(other, NearFrame) and all(
            abs(a - b) <= FRAME_TOLERANCE for a, b in zip(self.edges, other.edges, strict=True)
        )

    def __hash__(self):
        return 0  # equal frames must hash alike; near frames are not ordered or bucketed

    def __repr__(self):
        return f"NearFrame{self.edges}"


FRAME_TOLERANCE = 2.0


def attempt_key(entry):
    a = entry.action
    return (
        a["action"],
        (a.get("label") or "").strip().casefold(),
        a.get("text"),
        a.get("key"),
        tuple(sorted(a.get("modifiers") or [])),
    )


def drop_retried_attempts(entries):
    """Drop a first attempt that missed, ended on the screen it began on, and was redone step for step.

    full-haiku-35, VS Code quick open: the learning run opened Quick Open, typed the file name and
    clicked below the result, which closed the palette with no file open. The screen was the
    starting one again (only focus differed), and the model did the same three steps once more,
    this time on the row. The skill kept both attempts: its replay redid the miss by its picture.
    """
    entries = list(entries)
    states = [screen_state(e.observation) for e in entries]
    if not any(states):
        return entries  # Watch-Once recordings carry no trees: nothing to compare.
    keys = [attempt_key(e) for e in entries]
    start = 0
    while start < len(entries):
        if size := retried_size(entries, states, keys, start):
            # The retry now starts here; check it again.
            del entries[start : start + size], states[start : start + size], keys[start : start + size]
        else:
            start += 1
    return entries


def landed_on_label(entry):
    """True when a click landed on text or a control that reads its label. False only when it
    landed on nothing that does while something reading the label was on screen elsewhere (the
    click missed it). None when it cannot tell: not a pointer click, an unnamed control, or
    nothing on screen that reads the label."""
    a, t = entry.action, entry.target
    if a["action"] not in POINTER - {"scroll"} or t.x is None or t.y is None or not a.get("label"):
        return None
    label = a["label"]
    if t.node is not None:
        name = text_of(t.node)
        if not name:
            return None  # e.g. a button known only by its identifier: maybe exactly the target
        if reads(label, name):
            return True
    shown = [
        n for n in visible_nodes(entry.observation) if n["role"] != "AXWindow" and reads(label, text_of(n))
    ]
    if any(inside(n.get("frame"), t.x, t.y) for n in shown):
        return True
    return False if shown else None


def retried_size(entries, states, keys, start):
    """The length of the attempt at `start` that the next steps redo from the same screen, or 0.

    Only attempts of two or more steps (a single repeated action stays with compress's own rule),
    and only with evidence of the miss: one of the attempt's clicks landed on nothing that reads
    its label, and the retry's matching click did. Every other step of the attempt must have
    changed the screen, so that its return to the first screen shows those effects were undone:
    a step with no visible effect (a canvas, the clipboard, a save) may have done real work.
    """
    first = states[start]
    if first is None:
        return 0
    for size in range(2, (len(entries) - start) // 2 + 1):
        later = start + size
        if states[later] != first or keys[start:later] != keys[later : later + size]:
            continue
        a, b = entries[start].before_hash, entries[later].before_hash
        if a and b and a != b:
            continue  # The daemon's hashes (role, title, identifier, frame) disagree.
        pairs = zip(entries[start:later], entries[later : later + size], strict=True)
        misses = {
            i
            for i, (miss, retry) in enumerate(pairs)
            if landed_on_label(miss) is False and landed_on_label(retry)
        }
        if misses and all(
            None not in (states[start + i], states[start + i + 1])  # a missing read shows nothing
            and states[start + i + 1] != states[start + i]
            for i in range(size)
            if i not in misses
        ):
            return size
    return 0


def compile_trace(task_id, prompt, entries, parameters=None, source="vlm_trace"):
    entries = compress(entries)
    if not entries:
        raise CoreError("EMPTY_TRACE")
    obs = entries[0].observation
    defaults = {}
    steps = []
    for i, entry in enumerate(entries, 1):
        if entry.observation["bundle_id"] != obs["bundle_id"]:
            raise CoreError("CROSS_APP_SKILL")
        a = entry.action
        step = {
            k: a[k]
            for k in (
                "action",
                "label",
                "key",
                "modifiers",
                "dx",
                "dy",
                "postcondition_ax_contains",
                "wait_ms",
            )
            if a.get(k) is not None
        }
        # A Delete key that edited text where it was learned is rated as it was then (Codex).
        risk = risk_for(a | {"key": None}, entry.target.node) if deletes_text(a, entry.observation) else None
        # A scroll is never rated by the item under the pointer, as at replay (move_for).
        node = None if a["action"] == "scroll" else entry.target.node
        step.update(step_id=f"s{i}", risk_level=risk or risk_for(a, node))
        if i > 1:
            step["depends_on"] = [f"s{i - 1}"]
        if a["action"] in POINTER:
            step.update(signals(entry))
            if (
                entry.target.signal == "vlm"
                and entry.target.node
                and not (entry.recorded or {}).get("ax_selector")
                and not label_names(a.get("label"), entry.target.node)
            ):
                # full-haiku-30, Dock: the tree still showed the General pane when the model
                # clicked the auto-hide switch by position, so the step compiled to Storage.
                step["ax_selector"] = None
            area = (step["ax_selector"] or {}).get("role") in SCROLL_CONTAINERS | {"AXWebArea"}
            placed = step.get("relative_window_xy") or scroll_container(entry)
            if a["action"] == "scroll" and not area and placed:
                # A scroll's selector is the area it moves, not the button or row that was under
                # the pointer: replayed, that row may be gone or elsewhere (third Gemini review).
                step["ax_selector"] = None
            if not step["ax_selector"] and (box := scroll_container(entry)):
                step["ax_selector"] = selector_for(box, entry.observation)
            if (
                a["action"] == "click"
                and not step["ax_selector"]
                and (toggle := observed_toggle_after(entry))
            ):
                step["ax_selector"] = selector_for(toggle, entry.after)
            later = None if step["ax_selector"] else observed_control_after(entry)
            if later:
                step["ax_selector"] = selector_for(later, entry.after)
            if (
                a["action"] == "click"
                and not step["ax_selector"]
                and entry.after
                and i < len(entries)
                and entries[i].action["action"] == "type"
            ):
                # Chrome may publish the field after the click without publishing its focus flag.
                same_window = same_look(entry.observation, entry.after)
                label = (a.get("label") or "").casefold().removesuffix(" field").strip()
                web = any(n["role"] == "AXWebArea" for n in nodes(entry.after))
                fields = [
                    n
                    for n in visible_nodes(entry.after)
                    if n["role"] in TEXT_INPUTS
                    and (
                        n.get("focused")
                        or (label and label == (n.get("title") or n.get("description") or "").casefold())
                    )
                    and inside(n.get("frame"), entry.target.x, entry.target.y)
                    and (not web or any(p["role"] == "AXWebArea" for p in ancestors(n, entry.after)))
                ]
                if same_window and len(fields) == 1:
                    step["ax_selector"] = selector_for(fields[0], entry.after)
            if not step["ax_selector"] and (content := named_content(entry)):
                step["ax_selector"] = selector_for(content, entry.observation)
            if not step["ax_selector"] and (text := identified_text(entry)):
                step["ax_selector"] = selector_for(text, entry.observation) | {"value": text_of(text)}
            if not any(step.get(k) is not None for k in ("relative_window_xy", "ax_selector")):
                raise CoreError("MISSING_RECORDED_TARGET")
        if a["action"] == "type":
            value = a.get("text")
            if value is None:
                raise CoreError("MISSING_TEXT")
            # The value is the parameter; a line break after it is the Return that commits it, kept
            # in the step (Codex: "00:00:04.000\n" made a parameter "text" that an explicit
            # position never reached, and a value bound from the prompt lost the Return).
            core = value.rstrip(LINE_BREAKS)
            tail = value[len(core) :] if core else ""
            # An exact match first. Only a step that ends in a Return matches a supplied value with
            # or without its own line break; the break stays in the step either way (Codex:
            # rebinding dropped the commit, and a stripped match added a Return never recorded).
            name = next((k for k, v in (parameters or {}).items() if v == value), None)
            if name is None and tail:
                strings = {k: v for k, v in (parameters or {}).items() if isinstance(v, str)}
                name = next((k for k, v in strings.items() if v.rstrip(LINE_BREAKS) == core), None)
            if not core:
                step["text"] = value  # only line breaks: a key press, nothing to parameterize
            else:
                if name is None:
                    name = "text"
                    suffix = 1
                    while name in defaults or name in (parameters or {}):
                        suffix += 1
                        name = f"text_{suffix}"
                defaults[name] = core
                step["text"] = "{{" + name + "}}" + tail
        # A newly revealed *next target* is an observable postcondition of this click.
        if i < len(entries) and entry.after and not step.get("postcondition_ax_contains"):
            label = (entries[i].target.node or {}).get("title")
            if label and not contains(entry.observation, label) and contains(entry.after, label):
                step["postcondition_ax_contains"] = label
        if (
            a["action"] in POINTER
            and not step.get("ax_selector")
            and not step.get("postcondition_ax_contains")
            and (evidence := selection_evidence(entry))
        ):
            step["postcondition_ax_contains"] = evidence
        if i == len(entries) and entry.after and not step.get("postcondition_ax_contains"):
            new_status = [
                n["title"]
                for n in nodes(entry.after)
                if n["role"] == "AXStaticText"
                and n.get("title")
                and not contains(entry.observation, n["title"])
            ]
            if len(new_status) == 1 and not any(
                value and value in new_status[0] for value in defaults.values()
            ):
                step["postcondition_ax_contains"] = new_status[0]
        steps.append(step)
    now = int(time.time() * 1000)
    skill_id = re.sub("[^a-z0-9_]+", "_", task_id.lower()).strip("_") or "recording"
    document = dict(
        skill_id=skill_id,
        version=1,
        name=prompt,
        bundle_id=obs["bundle_id"],
        window_context=obs.get("window_title"),
        source=source,
        intent_triggers=[prompt],
        parameters=list(defaults),
        steps=steps,
        stats=dict(runs=0, heals=0, avg_ms=0),
        created_ts=now,
        updated_ts=now,
    )
    if origin := obs.get("page_origin"):
        document["page_origin"] = origin
    return Skill.model_validate(document).root, defaults


def contains(obs, label):
    return any(
        label.casefold() in str(n.get(k) or "").casefold()
        for n in (obs.get("ax_tree_json") or {}).get("nodes", [])
        for k in ("title", "description", "value")
    )


RECORDED_LABEL_MAX = 80
# Roles whose words are in their value, not their title (AXSelectorBuilder.valueIsLabelRoles).
WORDS_IN_VALUE = {"AXStaticText", "AXHeading"}
def recorded_control(selector):
    """The control a recorded part sits in (enclosing_control), from its selector's ancestors: the
    daemon keeps a part whose words its control's name does not cover."""
    roles = selector.get("ancestor_roles") or []
    titles = selector.get("ancestor_titles") or []
    return enclosing_control((role, titles[i] if i < len(titles) else None) for i, role in enumerate(roles))


def compile_recording(name, records):
    # The daemon records the control a click used, not the text or group that macOS hit-testing
    # returned in its place (RecordedTarget in the daemon).
    entries = []
    for item in sorted(records, key=lambda r: r["seq"]):
        node = named(item.get("ax_node"))
        if selector := item.get("ax_selector"):
            selector = named(selector)
            if node and not selector.get("title") and node.get("title"):
                selector = selector | {"title": node["title"]}
            item = item | {"ax_selector": selector}
        x, y = item.get("x"), item.get("y")
        if (x is None or y is None) and node and node.get("frame"):
            x, y = center(node["frame"])
        label = (node or {}).get("title") or (item.get("ax_selector") or {}).get("title")
        said = []
        clicked = item["action_type"] in CLICK_ACTIONS | {"right_click"}
        if item["action_type"] == "scroll":
            # A scroll moves its area, not the item under the pointer: never named by it (move_for).
            label = None
        elif clicked and (node or {}).get("role") in WORDS_IN_VALUE:
            # The words clicked (a System Settings sidebar item): the plan names the step by them,
            # and a click on "Delete account" waits for Space. Only clicks, and only text: a
            # field's value, or what was typed, can be private.
            value = node.get("value") or (item.get("ax_selector") or {}).get("value")
            words = " ".join(str(value or "").split())
            label = label or words[:RECORDED_LABEL_MAX] or None
            said.append(words)
        held = clicked and held_by_control(node)
        control = recorded_control(item.get("ax_selector") or {}) if held else None
        action = item | {"action": item["action_type"], "label": label or item["action_type"]}
        if (any(said) and risk_for({"action": "click", "label": " ".join(said)}) == "destructive") or (
            control_risk(control) == "destructive"
        ):
            # Judged on all of the words, not the shortened label, and on the control they sit in
            # by its own name and role ("Toggle Replace" keeps its exemption).
            action["risk_level"] = "destructive"
        entries.append(Trace(action, item, Target(x, y, node), recorded=item))
    return compile_trace(name, name, entries, source="watch_once")


def bind_text(step, values):
    if step["action"] != "type":
        return step

    template = step.get("text") or ""

    def substitute(match):
        if match[1] not in values:
            raise CoreError(f"MISSING_PARAMETER {match[1]}")
        value = values[match[1]]
        if isinstance(value, str) and template[match.end() : match.end() + 1] in tuple(LINE_BREAKS):
            # The step keeps the Return that commits the value: a value given with its own line
            # break does not press it twice.
            value = value.rstrip(LINE_BREAKS)
        return value

    return step | {"text": re.sub(r"\{\{([^{}]+)\}\}", substitute, template)}


PUNCT = ".,;:!?"


def _tokens(text):
    raw = re.findall(r"\S+", text or "")
    return raw, [t.strip(PUNCT + "\"'").casefold() for t in raw]


def bind_parameters(skill, defaults, prompt):
    """Parameter values for a new request, read by lining it up with the wording the skill was
    learned from. "named handiwork_reports" in the trigger and "named qp_folder" in the request
    bind folder=qp_folder. Returns None when a value cannot be placed, so the caller does the
    task with the model instead of replaying a wrong value."""
    if not defaults:
        return {}
    p_raw, p_norm = _tokens(prompt)
    for trigger in skill.get("intent_triggers") or []:
        t_raw, t_norm = _tokens(trigger)
        blocks = SequenceMatcher(None, t_norm, p_norm, autojunk=False).get_opcodes()
        values = {}
        for name, default in defaults.items():
            _, v_norm = _tokens(str(default))
            span = next(
                (
                    i
                    for i in range(len(t_norm) - len(v_norm) + 1)
                    if v_norm and t_norm[i : i + len(v_norm)] == v_norm
                ),
                None,
            )
            if span is None:
                # The value was never in the wording, so the request cannot change it.
                values[name] = default
                continue
            end = span + len(v_norm)
            pieces, ok = [], True
            for tag, i1, i2, j1, j2 in blocks:
                if tag == "insert" and i1 in (span, end):
                    ok = False  # a word added right at the value's edge may belong to it
                    break
                if i2 <= span:
                    continue
                if i1 >= end:
                    break
                if tag == "equal":
                    lo, hi = max(i1, span), min(i2, end)
                    pieces.append((j1 + lo - i1, j1 + hi - i1, True))
                elif span <= i1 and i2 <= end and (tag != "insert" or span < i1 < end):
                    pieces.append((j1, j2, False))
                elif tag == "insert":
                    continue  # a word added just outside the value is not part of it
                else:
                    ok = False  # a change straddles the value's edge: cannot place it
                    break
            if not ok or not pieces:
                break
            j_start, j_end = pieces[0][0], pieces[-1][1]
            if all(same for _, _, same in pieces) and p_raw[j_start:j_end] == t_raw[span:end]:
                values[name] = default
                continue
            if j_end <= j_start:
                break
            new_value = " ".join(p_raw[j_start:j_end])
            if str(default)[-1:] not in PUNCT:
                new_value = new_value.rstrip(PUNCT)
            values[name] = new_value.strip("\"'")
        else:
            return values
    return None
