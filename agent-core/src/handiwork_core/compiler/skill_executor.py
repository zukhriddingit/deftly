"""Deterministic target resolution. A missing target is distinct from a targetless key action."""

import asyncio
import os
import re
import time
import uuid
from itertools import pairwise

import imagehash
from PIL import ImageChops

from handiwork_core.compiler.skill_compiler import (
    LOOK_KEYS,
    SINGLE_LINE_INPUTS,
    TEXT_INPUTS,
    TOGGLES,
    Trace,
    ancestor_ids,
    beside_toggle,
    bind_text,
    contains,
    coordinate_control,
    field_ancestry,
    field_boundary,
    field_owner_names,
    in_web_area,
    inside,
    label_words,
    named_owners,
    offset_point,
    same_look,
    screen_state,
    selector_for,
    signals,
    text_offset,
    toggle_name,
    toggle_state,
    window_scope,
    word_evidence,
)
from handiwork_core.compiler.skill_schema import ordered_steps
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import (
    CONSENT_ACCEPT,
    DELETE_KEYS,
    INTERACTIVE,
    POINTER,
    Target,
    accepts,
    ancestors,
    anchor,
    center,
    collapsed_row,
    consent_prompt,
    decode_image,
    element_at,
    fractions,
    global_point,
    model_target,
    move_for,
    nodes,
    option_focus,
    owned_spin_box_field,
    padded_flat,
    parent_chain,
    pixels,
    presses_return,
    risk_for,
    selector_candidates,
    spin_box_owner_matches,
    stable_identifier,
    table,
    visible_nodes,
    window,
)
from handiwork_core.memory.episodic_store import stamp
from handiwork_core.observation import WEB_APPS


def match_ax(selector, obs):
    group = selector_candidates(selector, obs)
    if not group:
        return None
    if len(group) > 1 and selector.get("index") is None:
        return None
    index = selector.get("index") or 0
    return group[index] if index < len(group) else None


def named_field(selector, ancestry, obs):
    """The live field that a learned stable identifier names, or None.

    It is the only element in a whole tree (not a cut one, which may leave out a twin) with that
    identifier, counted before any narrowing by name (`selector_candidates` once left one of
    two). It has the learned role, subrole, title and description, each exactly as learned, none
    included: a Billing address field that reused the Shipping address field's identifier is
    another field. It sits inside the learned ancestors, under the learned stable ancestor
    identifiers (`ancestry`): an editor reused for Shipping and Billing differs only there.
    (Codex, fifth to eighth rounds.)"""
    stored = stable_identifier(selector.get("identifier"))
    if not stored or (obs.get("ax_tree_json") or {}).get("truncated"):
        return None
    # Every carrier of the identifier is counted, added or walked, before the flag is checked
    # (Codex, round 26: filtering first hid a walked and an added Name that shared it).
    same = [n for n in nodes(obs) if n.get("identifier") == stored]
    if len(same) != 1 or bool(same[0].get("focus_added")) != bool(selector.get("focus_added")) or any(
        (same[0].get(key) or None) != selector.get(key) for key in ("role", "subrole", "title", "description")
    ):
        return None
    chain = ancestors(same[0], obs)
    for key, part in (("ancestor_roles", "role"), ("ancestor_titles", "title")):
        stored = selector.get(key)
        if stored is not None and [p.get(part) for p in chain][: len(stored)] != stored:
            return None
    return same[0] if ancestor_ids(same[0], obs) == ancestry else None


def search_field(selector, ancestry, obs):
    """The live search field a learned one with no stable identifier is (`search_fields`), or
    None: the selector's only match in a whole tree (Fable review: with no name, a twin is told
    apart only by its index), still with no stable identifier, with the learned role, subrole,
    title and description each exactly as learned, inside the learned ancestors and under the
    learned stable ancestor identifiers, as for a named field."""
    if (obs.get("ax_tree_json") or {}).get("truncated"):
        return None
    group = selector_candidates(selector, obs)
    field = group[0] if len(group) == 1 else None
    if field is None or stable_identifier(field.get("identifier")) or any(
        (field.get(key) or None) != selector.get(key) for key in ("role", "subrole", "title", "description")
    ):
        return None
    chain = ancestors(field, obs)
    for key, part in (("ancestor_roles", "role"), ("ancestor_titles", "title")):
        stored = selector.get(key)
        if stored is not None and [p.get(part) for p in chain][: len(stored)] != stored:
            return None
    return field if ancestor_ids(field, obs) == ancestry else None


ELEMENT_KEYS = ("identifier", "role", "subrole", "title", "description")


def same_element(node, other):
    """The same element by what AX says it is, wherever it is now."""
    return node is not None and other is not None and all(node.get(k) == other.get(k) for k in ELEMENT_KEYS)


def folded_field_openers(selector, ancestry, obs):
    """The buttons a narrower layout may have folded a learned named field into.

    chrome-focus-42c, Chrome Settings in the moved (760 pt wide) window: the search box the step
    was learned on was gone, and in its place, in the same toolbar, was a button named "Search
    settings" that opens it. Such a button is numbered for the model, carries exactly the field's
    learned name, and sits where the field was: its stable ancestor identifiers are the field's
    own (`ancestry`), or those without the nearest one, the field's own wrapper. A same-named
    button elsewhere in the toolbar is not taken for it (Codex, tenth round). Only while
    the field itself, by its identifier, is nowhere in a whole tree: a field that is there but has
    no focus is never clicked (Codex's reviews of full-haiku-42's fix)."""
    stored = stable_identifier(selector.get("identifier"))
    name = (selector.get("title") or selector.get("description") or "").strip().casefold()
    if not stored or not name or (obs.get("ax_tree_json") or {}).get("truncated"):
        return []
    if any(n.get("identifier") == stored for n in nodes(obs)):
        return []
    found = []
    for n in table(obs, reveal=True).values():
        ids = ancestor_ids(n, obs)
        if (
            n["role"] == "AXButton"
            and not n.get("hidden")
            and (accessible_name(n) or "").strip().casefold() == name
            and ids
            and ids in (ancestry, ancestry[1:])
        ):
            found.append(n)
    return found


def flat_anchor(step):
    """The stored picture anchor is a flat patch (one color), which every other flat patch matches.

    full-haiku-38, canvas, moved: the anchor was the inside of the blue rectangle, hash
    "8000000000000000", and it "matched" blank canvas, where the replay clicked.
    """
    try:
        reference = imagehash.hex_to_hash(step.get("visual_anchor_phash") or "")
    except (TypeError, ValueError):
        return False
    return reference.hash.size == 64 and int(reference.hash.sum()) < MIN_ANCHOR_BITS


def match_anchor(step, obs, expected):
    image = decode_image(obs.get("window_b64"))
    if image is None:
        return None
    if flat_anchor(step):
        return None
    try:
        reference = imagehash.hex_to_hash(step["visual_anchor_phash"])
    except (TypeError, ValueError):
        return None
    frame = window(obs)
    px, py = pixels(frame, image.size, *expected)
    positions = {(px, py)}
    for n in table(obs).values():
        point = pixels(frame, image.size, *center(n["frame"]))
        if max(abs(point[0] - px), abs(point[1] - py)) <= 256:
            positions.add(point)
    for dx in (-32, -16, 0, 16, 32):
        for dy in (-32, -16, 0, 16, 32):
            positions.add((px + dx, py + dy))
    best = None
    # A sparse anchor (a single edge or rule sets 3 to 5 bits) is a few bits from a flat patch, so
    # it must match closely; and a flat patch is never a match (Codex, second review).
    limit = 2 if int(reference.hash.sum()) < SPARSE_ANCHOR_BITS else 6
    for x, y in sorted(positions, key=lambda p: ((p[0] - px) ** 2 + (p[1] - py) ** 2, p)):
        if not (0 <= x < image.width and 0 <= y < image.height):
            continue
        if reference.hash.size != 64:
            return None
        candidate = imagehash.hex_to_hash(anchor(image, x, y))
        if int(candidate.hash.sum()) < MIN_ANCHOR_BITS or padded_flat(image, x, y):
            continue
        distance = reference - candidate
        if distance <= limit and (best is None or distance < best[0]):
            best = (distance, x, y)
            if distance == 0:
                break
    if best:
        return Target(*global_point(frame, best[1] / image.width, best[2] / image.height), signal="phash")
    return None


PIXEL_NOISE = 24  # gray levels: JPEG noise below this is not a change


def pixels_changed(before, after):
    """Whether two window images differ, or cannot be compared (then assume they do)."""
    first, second = decode_image(before.get("window_b64")), decode_image(after.get("window_b64"))
    if first is None or second is None or first.size != second.size:
        return True
    difference = ImageChops.difference(first.convert("RGB"), second.convert("RGB"))
    # The largest change in any channel: red to green of equal brightness is a change (Codex).
    strongest = ImageChops.lighter(ImageChops.lighter(*difference.split()[:2]), difference.split()[2])
    return strongest.point(lambda v: 255 if v > PIXEL_NOISE else 0).getbbox() is not None


def resolve(step, obs, signals):
    if step["action"] not in POINTER:
        return Target()
    relative = step.get("relative_window_xy")
    if "ax" in signals and (node := match_ax(step.get("ax_selector"), obs)):
        if step["action"] == "scroll" and relative is not None and obs.get("window_frame"):
            # A scroll's selector is the list it scrolls; scroll where the learning run did when
            # that point is still inside the list.
            point = global_point(window(obs), *relative)
            if inside(node["frame"], *point):
                return Target(*point, node, "ax")
        return Target(*center(node["frame"]), node, "ax")
    if relative is not None and obs.get("window_frame"):
        point = global_point(window(obs), *relative)
        if "phash" in signals and step.get("visual_anchor_phash"):
            if target := match_anchor(step, obs, point):
                return target
        if "relative_xy" in signals:
            return Target(*point, signal="relative_xy")
    return None


def dialogs(obs):
    return {
        (n["role"], n.get("subrole"), n.get("title"))
        for n in nodes(obs)
        if any(
            kind in str(n.get("role", "") + (n.get("subrole") or "")).lower()
            for kind in ("sheet", "dialog", "alert")
        )
    }


def keyboard_dismissal_fits(obs, blockers, expected=None):
    """A saved key dismisses exactly these blockers: no other dialog joined them, none replaced
    them, and no two shown dialogs look alike (the key would reach one of them; Codex)."""
    def blocking(n):
        kind = f"{n.get('role') or ''}{n.get('subrole') or ''}".lower()
        return any(k in kind for k in ("sheet", "dialog", "alert"))

    shown = [(n["role"], n.get("subrole"), n.get("title")) for n in nodes(obs) if blocking(n)]
    return len(shown) == len(set(shown)) and set(shown) - (expected or set()) == blockers


def dialog_owners(obs):
    """The sheets, dialogs and alerts on screen, told apart by identifier and frame as well:
    two untitled sheets (Export Options, Import Options) share role and title."""
    return {
        (n["role"], n.get("subrole"), n.get("title"), n.get("identifier"),
         tuple(sorted((n.get("frame") or {}).items())))
        for n in nodes(obs)
        if any(
            kind in str(n.get("role", "") + (n.get("subrole") or "")).lower()
            for kind in ("sheet", "dialog", "alert")
        )
    }


BUTTONS = {"AXButton", "AXPopUpButton", "AXMenuButton"}


def selector_page(selector):
    if "page" in selector:
        return selector["page"]
    roles = selector.get("ancestor_roles") or []
    if "AXWebArea" in roles:
        return True
    if any(role in {"AXWindow", "AXApplication", "AXMenuBar"} for role in roles):
        return False  # The stored chain reaches the root without entering a page.
    return None


def control_kinds(role):
    for kinds in (TEXT_INPUTS, BUTTONS, TOGGLES):
        if role in kinds:
            return kinds
    return {role}


def compatible_target(selector, hit, obs):
    if not hit:
        return False
    role = selector["role"]
    kinds = control_kinds(role)
    if hit["role"] not in kinds:
        return False
    side = selector_page(selector)
    if side is None:
        return True
    parents = {n["idx"]: n for n in nodes(obs) if "idx" in n}
    return in_web_area(hit, parents) == side


def accessible_name(node):
    return (node.get("title") or node.get("description") or "").strip()


def same_name(selector, node):
    """The two carry one accessible name, case, spacing and a trailing colon or asterisk aside."""
    def norm(text):
        return " ".join(text.casefold().rstrip(":* ").split())

    return norm(accessible_name(selector)) == norm(accessible_name(node))


def name_contains(left, right, role):
    if role in TOGGLES:
        left, right = toggle_name(left), toggle_name(right)
    else:
        left, right = (re.findall(r"\w+", text.casefold()) for text in (left, right))
        if role in TEXT_INPUTS:
            for words in (left, right):
                if len(words) > 1 and words[-1] == "field":
                    words.pop()
    if not left or not right:
        return False
    if left == right:
        return True
    short, long = sorted((left, right), key=len)
    return len(" ".join(short)) >= 3 and any(
        long[i : i + len(short)] == short for i in range(len(long) - len(short) + 1)
    )


def field_identity(selector, hit):
    if selector["role"] not in TEXT_INPUTS:
        return True
    expected, actual = accessible_name(selector), accessible_name(hit)
    if not expected and stable_identifier(selector.get("identifier")):
        # With no stored name the identifier is the field's identity: a named field with another
        # identifier is another field (Codex, third review: Description for Project Name). A
        # generated Qt Quick identifier is no identity: a nameless field there has none.
        return selector["identifier"] == hit.get("identifier")
    if not actual:
        return False
    return not expected or name_contains(actual, expected, selector["role"])


def button_identity(selector, hit):
    """A look-alike button with another name is another command: VS Code's empty editor rotates
    its shortcuts in one place. A rename that keeps the stored words, like Save changes to Save,
    still passes."""
    if selector["role"] not in BUTTONS:
        return True
    expected, actual = accessible_name(selector), accessible_name(hit)
    return not expected or not actual or name_contains(actual, expected, hit["role"])


# A learned click on page text, a canvas or a text area hit no control, so it has no selector.
CONTROL_ROLES = (
    INTERACTIVE | TEXT_INPUTS | TOGGLES | BUTTONS
    | {"AXLink", "AXTab", "AXSlider", "AXComboBox", "AXDockItem", "AXIncrementor"}
) - {"AXTextArea"}
CONTENT_ROLES = {"AXImage", "AXStaticText"}
# A repair may answer double_click where the skill clicks (or the reverse); the stored action runs.
CLICK_KINDS = {"click", "double_click"}


def static_text(node):
    value = node.get("value")
    return (node.get("title") or node.get("description") or (value if isinstance(value, str) else "")).strip()


ROW_HEIGHT = 40  # points: one list row, not the list
SELECTOR_WAIT_S = 1.0  # seconds a replay rereads the tree for a missing selector
DIALOG_WAIT_S = 3.0  # the same, while a dialog the step was learned in is not in the tree yet
FOCUS_WAIT_S = 3.0  # seconds a replay waits for a named field to take focus by itself
# After a typing step, the next step's target can be what the typing brought up: Chrome listed the
# setting its search box was given 1.7 to 2.0 s after the keys (chrome-focus-42f).
TYPED_RESULT_WAIT_S = 4.0
MIN_ANCHOR_BITS = 2  # a flat patch sets 1 of its 64 hash bits; a single edge or rule sets 3 to 5
SPARSE_ANCHOR_BITS = 8  # below this an anchor matches only within 2 bits (a patch with texture sets ~32)


# Apps whose page retitles its window while it loads: a wait there is not held to the title.
RETITLED = WEB_APPS | {"com.apple.Safari"}


def scope_keys(obs):
    """A wait is held to the app, the window frame and, outside apps whose page retitles its window,
    the title (Codex, round 27: two documents with one frame and different titles)."""
    # The daemon's window number tells two windows apart wherever titles and frames agree (Codex,
    # round 28: two maximized Chrome windows, "Issue A" and "Issue B").
    if obs.get("bundle_id") in RETITLED:
        return ("bundle_id", "window_frame", "window_number")
    return ("bundle_id", "window_title", "window_frame", "window_number")


def owners_kept(selector, field, obs, learned=None, ancestry=None):
    """The live field sits under the named owners the step was learned under (Codex, round 28: with
    only Billing's Name on screen, a step learned in Shipping selected all in it and typed). Unnamed
    wrappers may come and go; a step learned under none is held to none. `learned` is the whole
    chain recorded at compile time (`field_owner_names`), the section beyond five wrappers included
    (Codex, round 29); without it, the selector's five ancestors. `ancestry`, the owners' stable
    identifiers recorded with it (`field_ancestry`), must match too: unnamed groups identified as
    shipping-address and billing-address (Codex, round 30)."""
    if ancestry is not None and field_ancestry(field, obs) != ancestry:
        return False
    if learned is not None:
        return field_owner_names(field, obs) == learned
    stored = named_owners(selector.get("ancestor_roles") or [], selector.get("ancestor_titles") or [])
    if not stored:
        return True
    chain = ancestors(field, obs)
    return named_owners([p["role"] for p in chain], [p.get("title") for p in chain]) == stored


def clipped_at(node, x, y, by_index):
    """A scroll area around the node does not show the point: what is there is not this node, even
    where its reported frame covers it (Codex, rounds 25 and 26)."""
    return any(
        p["role"] == "AXScrollArea" and p.get("frame") and not inside(p["frame"], x, y)
        for p in parent_chain(node, by_index)
    )


def covering(obs, x, y):
    """The visible nodes the point is on, where their own scroll areas show it."""
    by_index = {n.get("idx"): n for n in nodes(obs)}
    return [n for n in visible_nodes(obs) if inside(n["frame"], x, y) and not clipped_at(n, x, y, by_index)]


def reads_label(obs, x, y, label):
    """The point is on the one visible text that reads exactly the stored label (or on that
    text's row), or on the one row whose own texts do (`label_texts`), and the screen shows it
    there (`shows_at`).

    A VS Code palette row is a pressable group with no name, so the learning run's click on
    "Sort Lines Ascending" has no control to bind. Its text is the evidence that remains. A link
    or button whose own text reads the label is a control, not that text (Fable review: "Sign in"
    inside the link "Sign in with Google").
    """
    texts = label_texts(obs, x, y, label)
    return bool(texts) and shows_at(texts, obs, x, y)


def shows_at(texts, obs, x, y):
    """At the point the screen shows these texts' own row:
    - the point is inside every scroll area around them (Codex: a matching row scrolled wholly out
      of its list's view);
    - no control holds the texts (a link or button whose own text it is);
    - no control or pressable element is drawn above them at the point (Codex: an accessory group
      or image on the row). What is above is a later branch of the tree than the text fragment at
      the point, or than the row's first fragment when the point is on the row's padding (Codex,
      round 27). fix47-check-3, VS Code sort lines, moved: the editor's tab bar, earlier in the
      tree, lies under the command palette's row; its groups take AXPress and its tabs are
      controls."""
    by_index = {n.get("idx"): n for n in nodes(obs)}
    chain = set()
    for text in texts:
        if clipped_at(text, x, y, by_index):
            return False
        chain.add(id(text))
        chain.update(id(p) for p in parent_chain(text, by_index))
    at = [t.get("idx", -1) for t in texts if inside(t["frame"], x, y)]
    base = max(at) if at else min(t.get("idx", -1) for t in texts)
    for n in covering(obs, x, y):
        if id(n) in chain:
            if n["role"] in CONTROL_ROLES:
                return False  # the text is that control's own
            continue
        if n.get("idx", -1) > base and (n["role"] in CONTROL_ROLES or "AXPress" in (n.get("actions") or [])):
            return False
    return True


def label_texts(obs, x, y, label):
    """The one visible text that reads the stored label, when the point is on it or on its row (a
    row-height ancestor holding the point); else the parts of the one row whose own texts do, when
    the point is on that row (`on_parts_row`); else []. Whatever else is under the point."""
    want = (label or "").strip().casefold()
    if not want:
        return []
    exact = [
        n for n in visible_nodes(obs) if n["role"] == "AXStaticText" and static_text(n).casefold() == want
    ]
    if not exact:
        return on_parts_row(obs, x, y, want) or []
    if len(exact) != 1:
        return []
    text = exact[0]
    if inside(text["frame"], x, y):
        return [text]
    # full-haiku-32, sort lines, moved: the answer was on the row's highlight, 2.6 points above
    # its 15-point text. Accept the text's own row, never the list around several rows.
    for row in ancestors(text, obs):
        frame = row.get("frame")
        if not frame or frame["h"] > ROW_HEIGHT:
            return []
        if inside(frame, x, y):
            return [text]
    return []


def label_shown(obs, label):
    """Some visible text reads the stored label exactly, or one row's own texts do, anywhere."""
    want = (label or "").strip().casefold()
    if not want:
        return False
    if any(n["role"] == "AXStaticText" and static_text(n).casefold() == want for n in visible_nodes(obs)):
        return True
    return on_parts_row(obs, None, None, want) is not None


def on_parts_row(obs, x, y, want):
    """The parts of the one row whose own texts, in order and one space apart, read exactly the
    stored label, when the point is on that row; else None (the caller has checked there is no
    control under the point, and checks what the point shows, `shows_at`).

    full-haiku-45, VS Code quick open, moved: the learning run clicked the result row by its point
    ("target_module.py src/app/core"), so the step had no control. The row is one text of a row's
    height ("target_module.pysrc/app/corefile results") over nested groups holding its icon, its
    two parts, "file results" and an "Open to the Side" button. The innermost groups of a row's
    height whose texts with words are exactly those two parts are that row. Only those parts: a
    row for "core_legacy" is another file (Fable review). Every group read so must hold the same
    texts, or the rows are not told apart."""
    shown = visible_nodes(obs)
    visible = {id(n) for n in shown}
    kids = {}
    for n in nodes(obs):  # every node: a hidden wrapper must not cut a row's texts short (Fable)
        kids.setdefault(n.get("parent"), []).append(n)

    def worded(node, seen):
        out = []
        for child in kids.get(node.get("idx"), []):
            if child.get("idx") in seen:
                continue
            seen.add(child.get("idx"))
            if child["role"] == "AXStaticText" and re.search(r"\w", static_text(child)):
                out.append(child)
            out.extend(worded(child, seen))
        return out

    groups = {}
    for row in shown:
        if "idx" not in row or row["frame"]["h"] > ROW_HEIGHT:
            continue
        parts = worded(row, {row["idx"]})
        if any(id(p) not in visible for p in parts):
            continue  # a text the screen may not show: what the row reads is not known
        if " ".join(static_text(p) for p in parts).casefold() == want:
            groups.setdefault(tuple(p["idx"] for p in parts), []).append(row)
    if len(groups) != 1:
        return None
    ((ids, rows),) = groups.items()
    if x is not None and not any(inside(row["frame"], x, y) for row in rows):
        return None  # with no point (`label_shown`), the row anywhere
    by_index = {n.get("idx"): n for n in nodes(obs)}
    return [by_index[i] for i in ids]


def content_repair(selector, target, obs, stored_label, model_label, action, *, on_label=None):
    """Accept a repair of a click that hit no control only onto content of the same kind.

    The learning run clicked text in a page, a canvas or an editor, so there is no control
    identity to compare. The new point must also be on content (no control or link under it),
    on the same side of the page boundary, and the model must name what the step named.
    A pressable row is accepted only when the one text that reads the stored label is under it.
    `on_label` is what learning recorded (`read_labels`): True, a click on the label's own text,
    which must be at the new point; False, a click elsewhere; None, an older skill.
    """
    side = selector_page(selector)
    if selector.get("role") or side is None or not label_words(stored_label) & label_words(model_label):
        return False
    parents = {n["idx"]: n for n in nodes(obs) if "idx" in n}
    if target.signal == "ax":
        # A mark is a control's center: only a plain click into a text area places the caret. Not
        # for a step whose label the screen shows as text: that was a click on the text, a palette
        # command, not on the editor (Codex, round 29: the text-area mark for "Sort Lines Ascending").
        node = target.node
        if not (
            node and node["role"] == "AXTextArea" and action == "click" and in_web_area(node, parents) == side
        ):
            return False
        if on_label:
            return False  # learned on the label's text: never the area (Codex, round 30)
        labeled = {"title": stored_label}
        if not same_name(labeled, node) and any(
            n is not node and n["role"] == "AXTextArea" and same_name(labeled, n) for n in visible_nodes(obs)
        ):
            # Another text area bears the step's label as its own name: this one, named otherwise,
            # is another editor (Codex, round 31: Internal notes for Description).
            return False
        # Without that record, a label the screen shows as text is no area's, unless the area bears
        # that name itself (a "Description" box under its caption: Codex, round 30).
        return (
            on_label is False
            or not label_shown(obs, stored_label)
            or same_name({"title": stored_label}, node)
        )
    under = covering(obs, target.x, target.y)
    if reads_label(obs, target.x, target.y, stored_label):
        return any(n["role"] == "AXWebArea" for n in under) == side
    if on_label:
        return False  # the step's label is not at the new point (Codex, round 30)
    if label_texts(obs, target.x, target.y, stored_label):
        # The stored label's own text is at the point, but the row rule found something else in the
        # way there: a definite no, not a click on content (Codex, round 26: an image that takes
        # AXPress over the row passed this fallback).
        return False
    # fixes-haiku-34, VS Code edit JSON, moved: in screen-reader mode the editor's text area and
    # the groups around it accept AXPress. A click into a text area is still a click on content.
    area = min(
        (n for n in under if n["role"] == "AXTextArea"),
        key=lambda n: n["frame"]["w"] * n["frame"]["h"],
        default=None,
    )
    wrapping = set()
    while area is not None and area.get("idx") not in wrapping:
        wrapping.add(area.get("idx"))
        area = parents.get(area.get("parent"))
    if any(
        n.get("idx") not in wrapping
        and (
            n["role"] in CONTROL_ROLES
            or ("AXPress" in (n.get("actions") or []) and n["role"] not in CONTENT_ROLES)
        )
        for n in under
    ):
        return False
    return any(n["role"] == "AXWebArea" for n in under) == side


def labeled_control(selector, target, obs, stored_label):
    """fixes-haiku-33, Settings Dark, moved: the learned click on "Dark" had no selector (the tree
    still showed the previous pane), so the repair onto the Dark button was refused although
    that button is the one control named exactly what the step was named."""
    want = (stored_label or "").strip().casefold()
    side = selector_page(selector)
    if selector.get("role") or side is None or not want:
        return None
    node = target.node if target.signal == "ax" else element_at(obs, target.x, target.y)
    if not node or node["role"] not in CONTROL_ROLES or accessible_name(node).casefold() != want:
        return None
    same = [
        n for n in visible_nodes(obs) if n["role"] in CONTROL_ROLES and accessible_name(n).casefold() == want
    ]
    parents = {n["idx"]: n for n in nodes(obs) if "idx" in n}
    return node if same == [node] and in_web_area(node, parents) == side else None


def repair_identity(selector, hit, obs, model_label):
    if (
        not selector.get("role")
        or selector_page(selector) is None
        or not compatible_target(selector, hit, obs)
    ):
        return False
    role = selector["role"]
    # A text has no name but what it reads (a System Settings sidebar row).
    name = static_text if role == "AXStaticText" else accessible_name
    expected, actual = name(selector), name(hit)
    stored_id = stable_identifier(selector.get("identifier"))
    if role in TEXT_INPUTS and (not actual or (not expected and stored_id)):
        # A nameless stored field is its identifier, in a repair too (Codex, fourth review).
        return field_identity(selector, hit)
    if not expected or name_contains(actual, expected, role):
        return True
    if not name_contains(actual, model_label or "", role):
        return False
    # The model can name a renamed control, but cannot redirect the click to a
    # neighbor when the original is still visible on the same side.
    return not any(
        other is not hit
        and (
            (stored_id and stored_id == other.get("identifier"))
            or name_contains(name(other), expected, role)
        )
        and compatible_target(selector, other, obs)
        for other in visible_nodes(obs)
    )


def brief_node(node):
    if not node:
        return None
    return {"role": node.get("role"), "subrole": node.get("subrole"), "name": accessible_name(node),
            "identifier": node.get("identifier"), "page": node.get("page")}


RISK_ORDER = ("safe", "caution", "destructive")


def acted_risk(move):
    """The risk a dispatched move ended with: the higher of its preview's and its step's, which the
    run raises when the daemon refused it without Space (Codex: a saved repair kept "caution" for a
    Return that had needed Space)."""
    levels = [move.preview.get("risk_level"), move.step.get("risk_level")]
    return max((v for v in levels if v in RISK_ORDER), key=RISK_ORDER.index, default="caution")


def heal_rejected(run, step, answer, check, selector=None, hit=None, *, error="HEAL_ACTION_CHANGED"):
    """Record why a repair answer was refused before aborting it."""
    from handiwork_core.runner import log_event

    log_event(
        "heal_rejected",
        run_id=(getattr(run, "result", None) or {}).get("run_id"),
        step_id=step.get("step_id"),
        stored_action=step.get("action"),
        stored_label=step.get("label"),
        check=check,
        answer={k: answer.get(k) for k in ("action", "label", "ax_id", "x", "y", "dismiss")},
        selector=selector and {k: selector.get(k) for k in ("role", "subrole", "title", "description",
                                                            "identifier", "page", "ancestor_roles")},
        hit=brief_node(hit),
    )
    raise CoreError(error)


def repair_hit(target, obs, selector=None, *, allow_label=False, model_label=None):
    # A numbered answer identifies one exact node. Never reinterpret a wrong mark as
    # another control at its coordinates. A coordinate answer can hit a button's child.
    if target.signal == "ax" or (target.node and target.node["role"] in INTERACTIVE | TEXT_INPUTS | TOGGLES):
        return target.node
    hits = (n for n in visible_nodes(obs) if inside(n["frame"], target.x, target.y))
    if selector:
        hits = (n for n in hits if selector.get("role") and compatible_target(selector, n, obs))
    direct = min(hits, key=lambda n: n["frame"]["w"] * n["frame"]["h"], default=None)
    if direct or not allow_label or not selector or not selector.get("role"):
        return direct
    role = selector["role"]
    kinds = control_kinds(role)
    label_hit = coordinate_control(target, obs, kinds)
    if label_hit or role not in TOGGLES or not model_label:
        return label_hit
    # The checkbox indicator can lie just outside the accessible name's frame, with
    # no separate AXStaticText under the point. Require independent name/ID evidence.
    if any(
        n["role"] in {"AXStaticText", "AXGroup"}
        and n["frame"]["h"] <= 40
        and inside(n["frame"], target.x, target.y)
        and any(n.get(k) for k in ("title", "description", "value"))
        for n in visible_nodes(obs)
    ):
        return None  # An actual label at the point already failed the unique association above.
    matches = [
        node
        for node in visible_nodes(obs)
        if beside_toggle(target, node) and repair_identity(selector, node, obs, model_label)
    ]
    return matches[0] if len(matches) == 1 else None


MAX_REPAIR_SCROLLS = 2


MISS_SETTLE_S = 1.0  # a repair click's late effect gets this long before it counts as a miss
FRAME_SETTLE_S = 1.2  # how long a revealed control may take to stop moving (a sliding drawer)
FRAME_SETTLE_STEP_S = 0.15


def revealed_targets(obs, text, exact):
    """The controls named exactly `text` (the revealed step's target), or with `exact` False,
    those whose name or value contains it."""
    want = text.strip().casefold()

    def shown(n):
        return [str(v).strip().casefold() for v in (accessible_name(n), n.get("value")) if v]

    if exact:
        return [n for n in nodes(obs) if want in shown(n)]
    return [n for n in nodes(obs) if any(want in v for v in shown(n))]


def revealing_owners(obs, text):
    """The dialogs (by owner) around the one control named exactly `text`; none if it is not one
    control (Codex, ninth review: a permission sheet mentioning "Downloads" is not the drawer)."""
    want = text.strip().casefold()
    exact = [
        n for n in nodes(obs)
        if want in [str(v).strip().casefold() for v in (accessible_name(n), n.get("value")) if v]
    ]
    if len(exact) != 1:
        return set()
    by_idx = {n["idx"]: n for n in nodes(obs) if "idx" in n}
    owners = set()
    parent = by_idx.get(exact[0].get("parent"))
    while parent is not None:
        if any(k in (parent.get("role", "") + (parent.get("subrole") or "")).lower()
               for k in ("sheet", "dialog", "alert")):
            owners |= dialog_owners({"ax_tree_json": {"nodes": [parent]}})
        parent = by_idx.get(parent.get("parent"))
    return owners


def frames_showing(obs, text, exact):
    """The frames of the revealed step's target controls, in tree order."""
    return [n.get("frame") for n in revealed_targets(obs, text, exact)]


def unchanged(before, after):
    """The same window, tree (focus aside) and dialogs: a click left no trace in the tree. The same
    window by its number too: a second document can show the same title, tree and frame (Codex,
    round 31: a missed click retried in the other window)."""
    state = screen_state(after)
    return (
        state is not None
        and state == screen_state(before)
        and after.get("window_number") == before.get("window_number")
        and dialog_owners(after) == dialog_owners(before)  # a replacement sheet differs by owner
    )


def missed_click(target, obs):
    """What the heal prompt says about a repair click that changed nothing (full-haiku-39)."""
    x, y = fractions(window(obs), target.x, target.y)
    return (
        f"A click at x={x:.3f}, y={y:.3f} of the window (fractions from the top left) was tried "
        "for this step and changed nothing on screen: the target is not there. Find its exact "
        "position again."
    )


class MissingPostcondition(CoreError):
    """Dispatch was acknowledged, but the subsequent AX reads never showed the learned text."""


def reveal_control(node):
    if not node or node.get("hidden") or node.get("subrole") in TOGGLES | TEXT_INPUTS | {"AXLink"}:
        return False
    if node["role"] == "AXButton":
        # Chrome exposes both Main menu and Search settings as buttons with AXShowMenu.
        # Require disclosure evidence from the control itself, independent of the model's label.
        name = " ".join(filter(None, (accessible_name(node), node.get("identifier"))))
        name = re.sub(r"([a-z])([A-Z])", r"\1 \2", name).replace("_", " ")
        return bool(re.search(r"\b(menu|sidebar|drawer|expand|disclosure|navigation|more)\b", name, re.I))
    return node["role"] in {"AXPopUpButton", "AXMenuButton", "AXMenuBarItem", "AXDisclosureTriangle"} or (
        collapsed_row(node)
    )


class ToggleStateMismatch(CoreError):
    """The clicked control did not reach its learned state."""


class FieldValueMismatch(CoreError):
    """The type was delivered, but did not produce the learned whole-field value."""


class SkillExecutor:
    """Replay a stored DAG using the run's confirmation and acknowledgment channel."""

    def __init__(self, run, skill, context, task_key):
        self.run = run
        self.skill = skill
        self.context = context
        self.task_key = task_key
        self.checkpoint_saved = False
        self.last_field = None
        self.unbound_field_clicks = set()
        self.legacy_retry_selectors = {}
        self.needs_refocus = False
        # The dialog that holds a target this replay revealed (Chrome's Settings drawer), by owner.
        self.revealed_owners = set()
        # Typing steps whose focus came by focus_named_field: after select-all, their field must
        # still be the named one reporting focus.
        self.named_focus = set()
        self.named_scope = {}  # step_id: the app and window a revealed field was opened in
        self.after_typing = False  # the step before the one being resolved typed text

    def learned_dialogs(self, step_id):
        """The dialogs a step had when it was learned."""
        return self.context.get("dialogs", {}).get(step_id, [])

    def dialogs_shown(self, obs):
        """The dialogs on screen, leaving out the very one this replay's reveal opened around its
        target (fix39-check-1: a repair asked to dismiss the drawer the reveal had just opened). It
        is left out by owner, so another dialog with the same role and title still shows (Codex)."""
        return {owner[:3] for owner in dialog_owners(obs) if owner not in self.revealed_owners}

    def in_the_way(self, obs, step_id):
        """The dialogs on screen that the step was not learned with and the replay did not open."""
        return self.dialogs_shown(obs) - {tuple(d) for d in self.learned_dialogs(step_id)}

    async def refocus(self, typing_step, index):
        run = self.run
        if self.last_field is None:
            return await self.focus_named_field(typing_step, index)
        field, index = self.last_field
        await run.refresh(["ax_tree"])
        if self.in_the_way(run.obs, field["step_id"]):
            raise CoreError("DIALOG_STILL_PRESENT")
        target = await self.live_target(field, run.options["selector_signals"])
        if target is None:
            if not run.options["allow_heal"]:
                raise CoreError("FOCUS_CHANGED")
            await self.model_repair(field, index, may_dismiss=False)
        else:
            await run.execute(move_for(field, target, run.obs, index), "compiled", target.signal)
        if await self.live_target(typing_step, run.options["selector_signals"]) is None:
            raise CoreError("DIALOG_STILL_PRESENT")
        self.needs_refocus = False

    async def focus_named_field(self, step, index):
        """Where a replay used to stop: the typing step's field lacks focus, and no field was
        clicked before it in this replay.

        full-haiku-42, Chrome download prompt: the learning run typed into Settings' search box,
        which Chrome focuses by itself once the page has loaded, so no click came before the
        typing step. Both replays looked right after the click that opened Settings, before that
        focus, and stopped with FOCUS_CHANGED. Now the replay waits up to FOCUS_WAIT_S for that
        field to report focus.

        Only for a field named by a stable identifier that no other element had when the step was
        learned (`named_fields`), or a search field with no identifier (`search_fields`), and only
        on the evidence of that very field reporting focus. Nothing is clicked for it: Codex's
        reviews of versions that clicked the field found clicks that could land elsewhere (a field
        scrolled out of view, an overlay the tree does not number, a larger control in front) where
        the tree cannot rule it out.
        """
        run = self.run
        key = step["step_id"]
        selector = self.context.get("whole_fields", {}).get(key)
        named = key in self.context.get("named_fields", {})
        if (
            not selector
            or not (named or key in self.context.get("search_fields", {}))
            or "ax" not in run.options["selector_signals"]  # an ablation without the tree
        ):
            raise CoreError("FOCUS_CHANGED")
        # A search field is known by its place, not a name of its own: it must take the focus in
        # the app and window where the focus was missed, the look before the wait (Codex: a window
        # raised meanwhile was taken for that one on the first read).
        # Its frame too: two documents may share a title (Codex, round 25); a named field's wait as
        # well (round 26). Not the title where a page still loading changes it (chrome-focus-42).
        scope = window_scope(run.obs, scope_keys(run.obs))
        # A fresh look first: the daemon may have just refused the typing (Codex). Every look of
        # the wait is held to the scope (named_field_focused).
        await run.refresh(["ax_tree"])
        try:
            await self.named_field_focused(key, selector, wait=True, scope=scope)
        except CoreError as exc:
            if (
                str(exc) != "FOCUS_CHANGED"
                or not named
                # Only in the window the wait began in (Codex, round 27: another window's opener).
                or window_scope(run.obs, scope) != scope
                or not await self.reveal_named_field(step, selector, index)
            ):
                raise
        # The select-all check before the typing keeps it, with a reveal's own (its title) kept.
        self.named_scope[key] = {**scope, **self.named_scope.get(key, {})}
        # A fresh approval for the typing: the daemon then expects this very field, not one that
        # had the focus when the step was first approved (Codex: it could take the text back).
        run.approved.pop(key, None)
        self.named_focus.add(key)
        self.needs_refocus = False

    def learned_field(self, key, selector, obs):
        """The live field a typing step waits for: the named one, or the search field."""
        if key in self.context.get("named_fields", {}):
            return named_field(selector, self.context["named_fields"][key], obs)
        return search_field(selector, self.context["search_fields"][key], obs)

    async def named_field_focused(self, key, selector, *, wait, scope=None):
        """The named field once it reports focus itself, reading the tree for up to FOCUS_WAIT_S
        when `wait`. Every look is checked for a dialog the step was not learned with. Nothing is
        sent meanwhile."""
        run = self.run
        named = key in self.context.get("named_fields", {})
        deadline = time.monotonic() + (FOCUS_WAIT_S if wait else 0)
        while True:
            if self.in_the_way(run.obs, key):
                raise CoreError("DIALOG_STILL_PRESENT")
            hit = self.learned_field(key, selector, run.obs)
            if scope and window_scope(run.obs, scope) != scope:
                hit = None  # another app or window
            if hit is not None and not self.held_to_owners(selector, hit, key):
                hit = None  # Billing's editor in Shipping's place, before or after a select-all (Codex, 31)
            # The field reports the focus, and no other element does (Codex). Beside a search
            # field, no other text input does: Notes' folder list and its selected row report focus
            # while its search field has the keys (full-haiku-45).
            others = [
                n for n in nodes(run.obs) if n.get("focused") and n is not hit and n["role"] != "AXWindow"
            ]
            if hit is not None and hit.get("focused") and not any(
                named or n["role"] in TEXT_INPUTS for n in others
            ):
                return hit
            if time.monotonic() >= deadline:
                raise CoreError("FOCUS_CHANGED")
            await asyncio.sleep(0.2)
            await run.refresh(["ax_tree"])

    async def reveal_named_field(self, step, selector, index):
        """After the focus wait: open the named field from the one button it was folded into
        (`folded_field_openers`), then wait for the field's own focus again. False when there is
        no such button, or no saved one and no repair allowed.

        chrome-focus-42c, the moved run: the replay waited the whole 3 s for a search box that
        was folded away. The first time, the model chooses the button, and its choice must be that
        one button; the click is then saved, and later replays click it without a model call. Only
        the field's own focus lets the text go, as without the button.
        """
        from handiwork_core.runner import log_event

        run, key = self.run, step["step_id"]
        ancestry = self.context["named_fields"][key]
        openers = folded_field_openers(selector, ancestry, run.obs)
        if len(openers) != 1:
            return False
        # The app and window the reveal is for, from this look on: the model's look, the rebind,
        # the click, the focus wait and the typing (Codex, eleventh to thirteenth rounds).
        scope = window_scope(run.obs, ("bundle_id", "window_title", "window_frame", "window_number"))
        saved = self.context.get("field_reveals", {}).get(key)
        learned = not (
            saved
            # Only that very button, where it was, in the same window (Codex, tenth round). A record
            # without them is learned again (Codex, eleventh round).
            and same_element(openers[0], saved.get("element"))
            and ancestor_ids(openers[0], run.obs) == saved.get("ancestor_ids")
            and run.obs.get("window_title") == saved.get("window_title")
            and match_ax(saved.get("ax_selector"), run.obs) == openers[0]
        )
        if learned and not run.options["allow_heal"]:
            return False
        run.limit(2)  # the click and then the typing (Codex: the click took the last step)
        if learned:
            include = run.model_include()
            await run.refresh(include)  # the model sees the window and its numbered controls
            if self.in_the_way(run.obs, key):
                raise CoreError("DIALOG_STILL_PRESENT")
            before = run.obs
            openers_now = folded_field_openers(selector, ancestry, before)
            if len(openers_now) != 1 or window_scope(before, scope) != scope:
                return False
            await run.session.halo("healing")
            name = selector.get("title") or selector.get("description")
            answer = await run.model("reveal", {"step_id": key, "action": "type", "label": step.get("label"),
                                                "reveal_field": name})
            node = table(before, reveal=True).get(answer.get("ax_id"))
            if (
                answer.get("done") or answer.get("dismiss") or answer.get("action") != "click"
                or [node] != folded_field_openers(selector, ancestry, before)
                or risk_for(answer, node) != "safe"
            ):
                heal_rejected(run, step, answer, "field_reveal", hit=node, error="FOCUS_CHANGED")
            action = {"action": "click", "step_id": key + "_reveal", "label": accessible_name(node)}
            recovery = action | signals(Trace(action, before, Target(*center(node["frame"]), node, "ax")))
            recovery |= {
                "element": {k: node.get(k) for k in ELEMENT_KEYS},
                "ancestor_ids": ancestor_ids(node, before),
                "window_title": before.get("window_title"),
            }
            # Rebind after the model's latency: the very button the model chose, wherever it has
            # moved, in the same window, with the same dialogs (Codex, tenth round: a replacement
            # with another identifier and parent, in another window, was clicked).
            await run.refresh(["ax_tree"])
            live = folded_field_openers(selector, ancestry, run.obs)
            if (
                len(live) != 1
                or not same_element(live[0], node)
                or ancestor_ids(live[0], run.obs) != recovery["ancestor_ids"]
                or window_scope(run.obs, scope) != scope
                or dialog_owners(run.obs) != dialog_owners(before)
            ):
                heal_rejected(run, step, answer, "field_reveal_context", hit=node, error="FOCUS_CHANGED")
            node = live[0]
        else:
            recovery, node = saved, openers[0]
        reveal = move_for(recovery, Target(*center(node["frame"]), node, "ax"), run.obs, index)
        worked = False
        try:
            await run.execute(reveal, "healed" if learned else "compiled", "ax")
            await self.named_field_focused(key, selector, wait=True, scope=scope)
            worked = True
        finally:
            log_event("field_reveal", run_id=run.result["run_id"], step_id=key, label=recovery["label"],
                      selector=recovery["ax_selector"], learned=learned, worked=worked)
        if learned:
            self.context.setdefault("field_reveals", {})[key] = recovery
            self.save_heal()
        self.named_scope[key] = scope  # the select-all check before the typing keeps it (Codex)
        return True

    def own_field_focused(self, step):
        """True when the field this typing step was learned on has focus right now.

        auto-3 and auto-4, Automator: a click on a library row (its name is a text field) became
        the last field, "Don't Add" on the alert that followed asked for a refocus, and at the
        Save sheet the replay tried to click that row behind the sheet (DIALOG_STILL_PRESENT).
        The sheet's own name field already had focus, as it had when the step was learned.
        """
        key = step["step_id"]
        selector = self.context.get("whole_fields", {}).get(key)
        selector = selector or self.context.get("typing_fields", {}).get(key)
        if not selector:
            return False
        try:
            self.focused_field(selector, key)
        except CoreError:
            return False
        return True

    def just_clicked(self, obs):
        """The field the replay's own last click went into (`last_field`), in this look, or None.
        An editor swapped in after that click is another element."""
        if not self.last_field:
            return None
        return match_ax(self.last_field[0].get("ax_selector") or {}, obs)

    def held_to_owners(self, selector, field, key):
        """`field` sits where the typing step `key` was learned: under its named owners and their
        identifiers (`owners_kept`), in its nearest page, sheet, dialog or window (`field_boundary`;
        Codex, round 31: with the dialog gone, the page's Name passed for the dialog's). A record
        from before round 30 (names, no identifiers) may name a document above its page (VS Code's
        "ports.txt"), so it falls back to the selector's own ancestors (Codex, round 31)."""
        obs = self.run.obs
        ancestry = self.context.get("field_ancestry", {}).get(key)
        learned = self.context.get("field_owners", {}).get(key) if ancestry is not None else None
        boundary = self.context.get("field_boundary", {}).get(key)
        if boundary is not None and field_boundary(field, obs) != boundary:
            return False
        return owners_kept(selector, field, obs, learned, ancestry)

    def focused_field(self, selector, key=None):
        obs = self.run.obs
        field = match_ax(selector, obs)
        clicked = self.just_clicked(obs)
        if field is None:
            field = next(
                (
                    n
                    for n in nodes(obs)
                    if n.get("focused")
                    and n["role"] in SINGLE_LINE_INPUTS
                    # An added field stands only for a field learned as one (Codex, round 25).
                    and bool(n.get("focus_added")) == bool(selector.get("focus_added"))
                    and compatible_target(selector, n, obs)
                    # Its name, or the replay's own click put the caret in it: a field relabeled
                    # with a new identifier ("Document title" to "Title", full-haiku-49).
                    and (field_identity(selector, n) or n is clicked)
                ),
                None,
            )
        if (
            field
            and (
                field.get("focused")
                or option_focus(field, obs)
                or owned_spin_box_field(selector, obs) is field
                or self.clicked_into(field, obs)
            )
            and field["role"] in SINGLE_LINE_INPUTS
            and compatible_target(selector, field, obs)
            and spin_box_owner_matches(selector, field, obs)
            # The learned field by its whole name too, however it was found (Codex, rounds 29 to 31:
            # an inline editor reused one identifier for Email and Recovery email; another took
            # its place with the focus). A field relabeled in place keeps its identifier and
            # changes its name ("File name" to "Output file name"): the field the replay's own last
            # click put the caret in passes (full-haiku-49: every renamed sandbox replay failed).
            and (not accessible_name(selector) or same_name(selector, field) or field is clicked)
            and self.held_to_owners(selector, field, key)
        ):
            return field
        raise CoreError("FOCUS_CHANGED")

    def saved_recovery_usable(self, guard):
        """A saved dismissal may be replayed before its step: not a key a field would take as text,
        and a key only for exactly the saved dialogs (it reaches whichever has focus; Codex)."""
        recovery = guard["step"]
        if self.types_into_field(recovery):
            return False
        if recovery.get("action") == "hotkey":
            return keyboard_dismissal_fits(self.run.obs, {tuple(d) for d in guard["dialogs"]})
        return True

    def types_into_field(self, action):
        """A saved keyboard step (a dismissal) whose bare key a focused field would take as text: it
        is not replayed there (Codex)."""
        from handiwork_core.runner import key_into_field

        run = self.run
        return action.get("action") == "hotkey" and bool(
            key_into_field(action, run.obs, getattr(run, "caret_field", None))
        )

    def clicked_into(self, field, obs):
        """Qt Quick fields (Shotcut's filter search box and Duration field) take the caret on a
        click, but nothing in the app reports focus: shotcut-abc-2's replays clicked Duration and
        stopped with FOCUS_CHANGED before typing. When no element other than a window reports
        focus, the field this replay last clicked stands in for the focused one; the daemon
        checks that the caret is still there before it sends a key (UnreportedFieldFocus)."""
        if self.last_field is None or any(n.get("focused") and n["role"] != "AXWindow" for n in nodes(obs)):
            return False
        return match_ax(self.last_field[0]["ax_selector"], obs) is field

    def pointer_selector(self, step):
        key = step["step_id"]
        guard = self.context.get("pointer_targets", {}).get(key, {})
        saved = step.get("ax_selector") or self.legacy_retry_selectors.get(key) or {}
        if not saved.get("role") and guard.get("page") is None:
            return {}
        # Repairs may update the identifier or title, but cannot change the learned kind or side.
        selector = guard | saved
        for key in ("role", "page"):
            if key in guard:
                selector[key] = guard[key]
        return selector

    def toggle_satisfied(self, step, hit):
        states = self.context.get("toggle_states", {})
        if not hit or hit["role"] not in TOGGLES or step["step_id"] not in states:
            return False
        condition = step.get("postcondition_ax_contains")
        return (
            toggle_state(hit) == states[step["step_id"]]
            and not self.in_the_way(self.run.obs, step["step_id"])
            and (not condition or contains(self.run.obs, condition))
        )

    async def dispatch_toggle(self, move, source, resolver, expected):
        run, step = self.run, move.step
        selector = self.pointer_selector(step)
        hit = repair_hit(move.target, run.obs, selector)
        if not compatible_target(selector, hit, run.obs) or (
            source == "compiled" and hit != match_ax(selector, run.obs)
        ):
            raise ToggleStateMismatch("POSTCONDITION_FAILED")
        if self.toggle_satisfied(step, hit):
            return
        live = selector_for(hit, run.obs)
        before, title = dialogs(run.obs), run.obs.get("window_title")
        try:
            await run.execute(move, source, resolver, verify_toggle=(live, expected))
        except ToggleStateMismatch:
            hit = match_ax(live, run.obs)
            if (
                toggle_state(hit) is None
                or run.obs.get("window_title") != title
                or dialogs(run.obs) != before
                or not compatible_target(live, hit, run.obs)
            ):
                raise
            # The state still differs after two reads. Retry at the current center with new consent.
            retry = move_for(step, Target(*center(hit["frame"]), hit, "ax"), run.obs, move.preview["index"])
            await run.execute(retry, source, "ax", verify_toggle=(live, expected))

    async def dispatch(self, move, source, resolver):
        run = self.run
        step = move.step
        states = self.context.get("toggle_states", {})
        if step["action"] == "click" and step["step_id"] in states:
            return await self.dispatch_toggle(move, source, resolver, states[step["step_id"]])
        key = step["step_id"]
        selector = self.context.get("whole_fields", {}).get(key)
        recipient = self.context.get("typing_fields", {}).get(key)
        if step["action"] == "type" and not selector and recipient:
            # Learning could not tell the field that took the keys (`typing_recipient`): only the one
            # that had the focus then, and no select-all (Codex, round 30).
            field = self.focused_field(recipient, key)
            return await run.execute(
                move, source, resolver, verify_field=selector_for(field, run.obs), whole_field=False
            )
        if step["action"] != "type" or not selector:
            return await run.execute(move, source, resolver)
        field = self.focused_field(selector, key)
        named, learned = key in self.named_focus, selector
        selector = selector_for(field, run.obs)
        scope = {k: run.obs.get(k) for k in LOOK_KEYS}
        if field.get("value"):
            select = {
                "step_id": step["step_id"] + "_select_all",
                "action": "hotkey",
                "key": "a",
                "modifiers": ["cmd"],
                "label": "Select all text in field",
            }
            select["helper"] = True  # not one of the task's steps (Run.taken)
            await run.execute(move_for(select, Target(), run.obs, move.preview["index"]), "compiled", None)
            if await self.live_target(step, run.options["selector_signals"]) is None:
                raise CoreError("DIALOG_STILL_PRESENT")
            if named:
                await self.named_field_focused(key, learned, wait=False, scope=self.named_scope.get(key))
            else:
                # The step's own owners and window still, not just the live selector's five
                # ancestors (Codex, round 30: Billing's Name took the focus during the select-all).
                if any(run.obs.get(k) != v for k, v in scope.items()):
                    raise CoreError("FOCUS_CHANGED")
                self.focused_field(selector, key)
        return await run.execute(move, source, resolver, verify_field=selector)

    async def execute_move(self, move, source, resolver, *, retry_target=False):
        run = self.run
        step = move.step
        typing = step["action"] == "type"
        self.after_typing = typing
        if typing and self.needs_refocus and self.last_field:
            if self.own_field_focused(step):
                self.needs_refocus = False
            else:
                await self.refocus(step, move.preview["index"])
        if step["action"] in {"click", "double_click"}:
            node = move.target.node
            selector = step.get("ax_selector")
            if node and node["role"] in TEXT_INPUTS:
                selector = selector_for(node, run.obs)
            if selector and selector["role"] in TEXT_INPUTS:
                self.last_field = step | {"ax_selector": selector}, move.preview["index"]
                self.needs_refocus = False
        prior = run.obs
        before = dialogs(prior)
        try:
            await self.dispatch(move, source, resolver)
        except ToggleStateMismatch:
            if (blockers := dialogs(run.obs) - before) and move.target.node:
                # full-haiku-35, settings sandbox, combined: the repaired checkbox click raised the
                # "Session expiring" dialog, which hid the page (and the checkbox) from the tree.
                toggled = selector_for(move.target.node, prior)
                await self.dismiss_after(
                    move,
                    blockers,
                    toggled=(toggled, prior.get("window_title"), dialog_owners(prior), source),
                    expected=before,
                )
                return True
            if retry_target and run.options["allow_heal"]:
                return False
            raise
        except FieldValueMismatch:
            raise  # Repeating delivered text could duplicate it again.
        except CoreError as exc:
            reason = str(exc)
            if typing and reason == "FOCUS_CHANGED":
                await self.refocus(step, move.preview["index"])
                # The daemon refused the first dispatch. Do not send text after a second refusal.
                await self.dispatch(move, source, resolver)
                return True
            if reason == "POSTCONDITION_FAILED" and (blockers := dialogs(run.obs) - before):
                await self.dismiss_after(move, blockers, expected=before)
                return True
            if (
                isinstance(exc, MissingPostcondition)
                and source == "compiled"
                and run.options["allow_heal"]
                and step["step_id"] not in self.legacy_retry_selectors
            ):
                # Only a step that changed the screen can have folded its next target away; an
                # unchanged screen is a missed target, for the ordinary repair. (Every app's menu bar
                # offers an opener, so the presence of one is no evidence.)
                if (
                    nodes(prior) != nodes(run.obs)
                    or prior.get("window_title") != run.obs.get("window_title")
                ) and await self.reveal_after(move, before):
                    return True
            if retry_target and reason in {"POSTCONDITION_FAILED", "ACTUATION_FAILED"}:
                return False
            raise
        return True

    async def verify_dismissal(self, step, index, blockers, recovery, error, *, expected=None):
        """Settle after dismissal. Replace a missed click only for the same blocker."""
        run = self.run
        await run.refresh(["ax_tree"])
        await run.settle_tree(["ax_tree"])
        current = self.dialogs_shown(run.obs)
        if not current & blockers:
            return recovery
        if expected is None:
            expected = {tuple(d) for d in self.learned_dialogs(step["step_id"])}
        if (
            not recovery
            or recovery["step"]["action"] != "click"
            or not run.options["allow_heal"]
            or current - expected - blockers
            or not blockers <= current
        ):
            raise CoreError(error)
        attempt = await self.model_repair(
            step, index, may_dismiss=True, dismiss_only=blockers, look_again=False, dialog_baseline=expected
        )
        if attempt:
            trace, risk, _, _ = attempt
            recovery = self.recovery(trace, risk, blockers)
        else:
            recovery = None  # The modal disappeared between observations.
        await run.refresh(["ax_tree"])
        await run.settle_tree(["ax_tree"])
        if dialogs(run.obs) & blockers:
            raise CoreError(error)
        return recovery

    async def dismiss_blockers(self, step, index, blockers, saved, *, expected=None):
        run = self.run
        trace = None
        recovery = saved and saved["step"]
        if recovery and recovery.get("action") == "hotkey":
            await run.refresh(["ax_tree"])  # where its key would land now
            if not dialogs(run.obs) & blockers:
                # The blocker went away meanwhile: its key would reach the window behind (Codex).
                return await self.verify_dismissal(
                    step, index, blockers, None, "POSTCONDITION_FAILED", expected=expected
                )
            if not keyboard_dismissal_fits(run.obs, blockers, expected):
                saved = None  # another dialog joined or replaced it: its key may reach that one (Codex)
        usable = not (recovery and self.types_into_field(recovery))  # not typed into a field (Codex)
        if saved and usable and {tuple(d) for d in saved["dialogs"]} == blockers:
            target = await self.live_target(recovery, run.options["selector_signals"])
        else:
            target = None
        if target:
            await run.execute(move_for(recovery, target, run.obs, index), "compiled", target.signal)
            self.needs_refocus = True
        else:
            if not run.options["allow_heal"]:
                raise CoreError("POSTCONDITION_FAILED")
            await run.session.halo("healing")
            result = await self.model_repair(
                step, index, may_dismiss=True, dismiss_only=blockers, dialog_baseline=expected
            )
            if result:
                trace, risk, _, _ = result
        attempted = self.recovery(trace, risk, blockers) if trace else (saved if target else None)
        return await self.verify_dismissal(
            step, index, blockers, attempted, "POSTCONDITION_FAILED", expected=expected
        )

    async def dismiss_after(self, move, blockers, toggled=None, expected=None):
        """Dismiss the dialogs a step raised, then make sure the step itself took effect.

        `toggled` is (selector, window title, dialogs, source) of the checkbox or switch the step
        clicked, as they were before the click: a dialog can open before or after the click lands,
        so its state is checked again once the dialog is gone, on the same screen only.
        """
        run = self.run
        step, index = move.step, move.preview["index"]
        saved = self.context.get("after_recoveries", {}).get(step["step_id"])
        # The dialogs there before the step are no blockers of it (Codex: an Options sheet under
        # the new Notice counted as an extra one).
        verified = await self.dismiss_blockers(step, index, blockers, saved, expected=expected)
        if toggled is not None:
            selector, title, earlier, source = toggled
            expected = self.context.get("toggle_states", {}).get(step["step_id"])
            live = match_ax(selector, run.obs)
            if (
                expected is None
                # Another sheet took its place, or the checkbox's own sheet closed with it: a
                # same-named checkbox on that screen is not ours.
                or dialog_owners(run.obs) != earlier
                or live is None
                or toggle_state(live) is None
                or run.obs.get("window_title") != title
            ):
                raise CoreError("POSTCONDITION_FAILED")
            if toggle_state(live) != expected:
                # The dialog took the click. Click the same control again, with a fresh approval.
                retry = move_for(step, Target(*center(live["frame"]), live, "ax"), run.obs, index)
                await run.execute(retry, source, "ax", verify_toggle=(selector, expected))
            condition = step.get("postcondition_ax_contains")
            if condition and not contains(run.obs, condition):
                raise CoreError("POSTCONDITION_FAILED")
        elif not contains(run.obs, step["postcondition_ax_contains"]):
            if step["action"] != "click" or self.in_the_way(run.obs, step["step_id"]):
                raise CoreError("POSTCONDITION_FAILED")
            target = await self.live_target(step, run.options["selector_signals"])
            # Both paths execute once with a fresh approval and the original postcondition.
            if target is not None:
                await self.dispatch(move_for(step, target, run.obs, index), "compiled", target.signal)
                if (target.node or {}).get("role") in TEXT_INPUTS:
                    self.needs_refocus = False
            elif run.options["allow_heal"]:
                await self.model_repair(step, index, may_dismiss=False, retry_popup=False)
            else:
                raise CoreError("POSTCONDITION_FAILED")
        if verified and verified != saved:
            self.context.setdefault("after_recoveries", {})[step["step_id"]] = verified
            self.save_heal()

    async def reveal_after(self, move, previous_dialogs):
        """After a replayed step whose learned text is missing, click one control that reveals it.

        True when the step is settled (revealed, or the text or a dialog turned up meanwhile). False
        when the model's answer is not a reveal, so the ordinary repair of the step decides.
        """
        from handiwork_core.runner import log_event

        run, step = self.run, move.step
        key, condition = step["step_id"], step["postcondition_ax_contains"]
        # The window by its tree's frame and number: these looks mix reads with and without a
        # picture, whose frames differ by the capture's border (Codex, round 31).
        scope = window_scope(run.obs, LOOK_KEYS)
        saved = self.context.get("reveals", {}).get(key)
        run.limit()
        node = None
        if (
            saved and saved["window_title"] == scope["window_title"]
            and "ax" in run.options["selector_signals"]
        ):
            node = match_ax(saved["ax_selector"], run.obs)
            if (
                node not in table(run.obs, reveal=True).values()
                or not reveal_control(node)
                or risk_for(saved, node) != "safe"
            ):
                node = None
        learned = node is None
        if learned:
            include = run.model_include()
            await run.refresh(include)
            await run.settle_tree(include, wait_for_page=True)
            if window_scope(run.obs, LOOK_KEYS) != scope:
                raise CoreError("POSTCONDITION_FAILED")
            if blockers := dialogs(run.obs) - previous_dialogs:
                await self.dismiss_after(move, blockers, expected=previous_dialogs)
                return True
            if contains(run.obs, condition):
                return True
            before = run.obs
            await run.session.halo("healing")
            answer = await run.model("reveal", step)
            node = table(before, reveal=True).get(answer.get("ax_id"))
            if (
                answer.get("done") or answer.get("dismiss") or answer.get("action") != "click"
                or not reveal_control(node) or risk_for(answer, node) != "safe"
            ):
                try:
                    heal_rejected(run, step, answer, "reveal_control", hit=node, error="POSTCONDITION_FAILED")
                except CoreError:
                    return False  # Not a reveal: the ordinary repair of the step decides.
            action = {
                "action": "click", "step_id": key + "_reveal", "label": accessible_name(node) or node["role"]
            }
            target = Target(*center(node["frame"]), node, "ax")
            recovery = action | signals(Trace(action, before, target))
            recovery["window_title"] = scope["window_title"]

            # Rebind after model latency. Mark numbers belong to the model's observation only.
            await run.refresh(["ax_tree"])
            live = match_ax(recovery["ax_selector"], run.obs)
            if (
                window_scope(run.obs, LOOK_KEYS) != scope
                or dialogs(run.obs) != dialogs(before)
                or live not in table(run.obs, reveal=True).values()
                or not reveal_control(live)
                or accessible_name(live) != accessible_name(node)
                or risk_for(action, live) != "safe"
            ):
                heal_rejected(run, step, answer, "reveal_context", hit=live, error="POSTCONDITION_FAILED")
            if contains(run.obs, condition):
                return True
            node = live
        else:
            recovery = saved
        target = Target(*center(node["frame"]), node, "ax")
        reveal = move_for(recovery, target, run.obs, move.preview["index"])
        owners_before = dialog_owners(run.obs)
        worked = False
        try:
            await run.execute(reveal, "healed" if learned else "compiled", "ax")
            await run.refresh(["ax_tree"])
            await run.settle_tree(["ax_tree"], wait_for_page=True)
            present = contains(run.obs, condition) or await run.wait_for_text(condition)
            # fix39-check-1, Chrome Settings, moved: the drawer's Downloads was in the tree while
            # the drawer still slid in, and the next step clicked it mid-slide (x 0.5). Wait for it
            # to stop; a target that vanishes, keeps moving or is outside the window is not
            # revealed (Codex, eighth and ninth reviews), and the log says so.
            worked = (
                present
                and await self.settle_frames(condition)
                and window_scope(run.obs, LOOK_KEYS) == scope
            )
        finally:
            log_event("reveal", run_id=run.result["run_id"], step_id=key, label=recovery["label"],
                      selector=recovery["ax_selector"], worked=worked)
        if not worked:
            raise CoreError("POSTCONDITION_FAILED")
        self.revealed_owners |= revealing_owners(run.obs, condition) - owners_before
        if learned:
            self.context.setdefault("reveals", {})[key] = recovery
            self.save_heal()
        return True

    async def settle_frames(self, text):
        """Read the tree until the controls showing `text` keep their frames between two reads.
        False when they are gone or still moving at the deadline."""
        run = self.run
        deadline = time.monotonic() + FRAME_SETTLE_S
        # The same kind of target throughout: a control named exactly `text` if one is there now,
        # so other text that merely contains it cannot stand in once it vanishes (Codex).
        exact = bool(revealed_targets(run.obs, text, True))
        last = frames_showing(run.obs, text, exact)
        while time.monotonic() < deadline:
            await asyncio.sleep(FRAME_SETTLE_STEP_S)
            await run.refresh(["ax_tree"])
            now = frames_showing(run.obs, text, exact)
            if (
                now
                and now == last
                and run.obs.get("window_frame")
                and all(f and f.get("w") and f.get("h") and inside(window(run.obs), *center(f)) for f in now)
            ):
                return True
            last = now
        return False

    async def model_repair(
        self,
        step,
        index,
        *,
        may_dismiss,
        dismiss_only=None,
        retry_popup=True,
        look_again=True,
        dialog_baseline=None,
        retry_resolution=False,
        scrolls=0,
        missed=None,
        click_retried=False,
    ):
        run = self.run
        failing = step | {"missed_click": missed["note"]} if missed else step
        for attempt in range(2):
            if not missed:
                run.limit()
            include = run.model_include()
            await run.refresh(include)
            refreshed = await run.settle_tree(include, wait_for_page=True)
            before = run.obs
            if missed:
                # The second click is decided on this very look (Codex, eighth review): the first
                # click's effect now, or anything else that changed, and there is no second click.
                if self.late_effect(missed["first"][0].action, missed["before"], before):
                    return missed["first"]
                if not unchanged(missed["before"], before) or pixels_changed(missed["before"], before):
                    raise CoreError("POSTCONDITION_FAILED")
                run.limit()
            expected = dialog_baseline
            if expected is None:
                expected = {tuple(d) for d in self.learned_dialogs(step["step_id"])}
            unexpected = self.dialogs_shown(before) - expected
            if dismiss_only is not None:
                if (dialog_baseline is not None or not look_again) and unexpected - dismiss_only:
                    raise CoreError("DIALOG_STILL_PRESENT")
                unexpected = dialogs(before) & dismiss_only
                if not unexpected:
                    return None
            if unexpected and not may_dismiss:
                raise CoreError("DIALOG_STILL_PRESENT")
            if (
                not attempt
                and refreshed
                and retry_resolution
                and not unexpected
                and step["action"] in POINTER
            ):
                resolved = self.target(step, run.options["selector_signals"])
                if resolved and await self.execute_move(
                    move_for(step, resolved, before, index), "compiled", resolved.signal, retry_target=True
                ):
                    return None  # The control finished loading. No repair or skill update is needed.
                if resolved:
                    retry_resolution = False
                    continue  # Reobserve after a failed dispatch before requesting the repair.
            answer = await run.model("heal", failing, unexpected)
            if answer["done"] or answer["action"] or attempt or not look_again:
                break
            await asyncio.sleep(0.7)
        if unexpected and not answer["dismiss"] and answer["action"] == "click":
            # A click on a button inside the blocking dialog dismisses it, whatever the flag says
            # (full-haiku-24: "click Replace" on TextEdit's replace sheet, dismiss false).
            # Its risk still comes from the button, so Replace still waits for Space.
            try:
                pressed = repair_hit(model_target(answer, before), before)
            except CoreError:
                pressed = None
            if pressed and pressed["role"] in BUTTONS and any(
                (n["role"], n.get("subrole"), n.get("title")) in unexpected
                for n in ancestors(pressed, before)
            ):
                from handiwork_core.runner import log_event

                answer = answer | {"dismiss": True}
                log_event(
                    "dismiss_inferred",
                    run_id=(getattr(run, "result", None) or {}).get("run_id"),
                    step_id=step.get("step_id"),
                    label=accessible_name(pressed),
                )
        if unexpected:
            answer = run.consent_guard(answer, before)
        if answer["done"] or not answer["action"]:
            raise CoreError("HEAL_TARGET_MISSING")
        dismiss = answer["dismiss"]
        if dismiss and not unexpected:
            heal_rejected(run, step, answer, "dismiss_without_dialog")
        if dismiss and not may_dismiss:
            raise CoreError("REPEATED_DISMISSAL")
        if dismiss and answer["action"] not in {"click", "hotkey"}:
            heal_rejected(run, step, answer, "dismiss_action")
        if dismiss and answer["action"] == "hotkey":
            from handiwork_core.runner import leaves_app

            if leaves_app(answer):
                heal_rejected(run, step, answer, "leaves_app")  # Cmd+H to clear an alert (Codex)
        if unexpected and not dismiss:
            raise CoreError("DIALOG_REQUIRES_DISMISSAL")
        if not dismiss and step["action"] == "type" and not nodes(before):
            raise CoreError("MISSING_AX_TREE")
        same_kind = answer["action"] == step["action"] or {answer["action"], step["action"]} <= CLICK_KINDS
        if missed and not same_kind:
            # The one extra try is a click: a scroll could hide the first click's late effect
            # from the checks above (Codex, ninth review).
            raise CoreError("POSTCONDITION_FAILED")
        if (
            not dismiss
            and answer["action"] == "scroll"
            and step["action"] in POINTER - {"scroll"}
            and scrolls < MAX_REPAIR_SCROLLS
        ):
            # The stored target can be out of view (Desktop & Dock below the visible part of the
            # Settings sidebar). Scroll as asked, then resolve the stored step again.
            # The scroll never replaces the step. A scroll with no point goes to the scroll area
            # that held the target when the skill was learned (the Settings sidebar, not the pane).
            near = None
            if step.get("relative_window_xy") and before.get("window_frame"):
                near = global_point(window(before), *step["relative_window_xy"])
            target = model_target(answer, before, near=near)
            if not inside(window(before), target.x, target.y):
                heal_rejected(run, step, answer, "scroll_outside_window")
            scroll = answer | {"step_id": f"{step['step_id']}_scroll{scrolls + 1}"}
            scroll_move = run.model_move(scroll, target, before, index, answer["risk_level"])
            await run.execute(scroll_move, "healed", "vlm")
            await asyncio.sleep(0.3)
            await run.refresh(run.model_include())
            found = await self.live_target(step, run.options["selector_signals"])
            if found is None:
                return await self.model_repair(
                    step,
                    index,
                    may_dismiss=may_dismiss,
                    dismiss_only=dismiss_only,
                    retry_popup=retry_popup,
                    look_again=look_again,
                    dialog_baseline=dialog_baseline,
                    scrolls=scrolls + 1,
                    click_retried=click_retried,  # a scroll does not earn another click (Codex)
                )
            seen = run.obs
            move = move_for(step, found, seen, index)
            if retry_popup:
                await self.execute_move(move, "compiled", found.signal)
            else:
                await self.dispatch(move, "compiled", found.signal)
            return Trace(step, seen, found), acted_risk(move), False, set()
        if not dismiss and answer["action"] != step["action"]:
            if {answer["action"], step["action"]} <= CLICK_KINDS:
                # A repair locates the stored step; the stored action runs (the model proposed a
                # double-click on the word the skill clicks). The identity checks below still apply.
                from handiwork_core.runner import log_event

                log_event(
                    "heal_action_kept",
                    run_id=(getattr(run, "result", None) or {}).get("run_id"),
                    step_id=step.get("step_id"),
                    stored_action=step["action"],
                    answer_action=answer["action"],
                )
            else:
                heal_rejected(run, step, answer, "action_changed")
        action = answer | {"step_id": step["step_id"] + "_dismiss"} if dismiss else step
        if action["action"] == "hotkey":
            from handiwork_core.runner import key_into_field

            # The key that will be sent (a repair of a stored key sends the stored one; Codex), with
            # the field the last click landed on: a bare letter would be typed into the focused
            # field (of the blocker, or of the app), not reach the shortcut the repair meant.
            if key_into_field(action, before, getattr(run, "caret_field", None)):
                heal_rejected(run, step, answer, "key_into_field")
        target = model_target(answer, before)
        content = None
        if dismiss and action["action"] == "click":
            parents = {n["idx"]: n for n in nodes(before) if "idx" in n}
            page_blocker = any(
                (n["role"], n.get("subrole"), n.get("title")) in unexpected and in_web_area(n, parents)
                for n in nodes(before)
            )
            if page_blocker and not in_web_area(repair_hit(target, before), parents):
                heal_rejected(run, step, answer, "dismiss_outside_page", hit=repair_hit(target, before))
        if not dismiss and step["action"] in POINTER:
            selector = self.pointer_selector(step)
            hit = repair_hit(
                target,
                before,
                selector,
                allow_label=step["action"] == "click",
                model_label=answer.get("label"),
            )
            if hit is None and target.signal == "vlm" and selector.get("role"):
                # A partially populated page can pass the page-wide settling test.
                # Re-read AX for this point, provided neither the window nor its blockers changed.
                await asyncio.sleep(0.2)
                await run.refresh(["ax_tree"])
                if same_look(before, run.obs) and dialogs(before) == dialogs(run.obs):
                    before = run.obs
                    target = model_target(answer, before)
                    hit = repair_hit(
                        target,
                        before,
                        selector,
                        allow_label=step["action"] == "click",
                        model_label=answer.get("label"),
                    )
            content = content_repair(
                selector,
                target,
                before,
                step.get("label"),
                answer.get("label"),
                step["action"],
                on_label=self.context.get("read_labels", {}).get(step["step_id"]),
            )
            named = None if content else labeled_control(selector, target, before, step.get("label"))
            if named:
                hit = named
            elif not content and not repair_identity(selector, hit, before, answer.get("label")):
                check = (
                    "no_stored_role" if not selector.get("role")
                    else "page_side_unknown" if selector_page(selector) is None
                    else "no_hit" if hit is None
                    else "kind_or_side" if not compatible_target(selector, hit, before)
                    else "name"
                )
                heal_rejected(run, step, answer, check, selector, hit)
            if content:
                # Content has no identity to adopt; keep the model's point. Only a mark on a text
                # area names its area; a node found under a point may lie under the content (Codex,
                # round 28: the editor's tab under VS Code's palette row was saved as the target,
                # and the next replay clicked the tab).
                hit = target.node if target.signal == "ax" else None
                if target.signal != "ax" and reads_label(before, target.x, target.y, step.get("label")):
                    # Later replays hold to the label at the point too (`target`).
                    self.context.setdefault("read_labels", {})[step["step_id"]] = True
            elif (
                selector.get("role") == "AXTextArea"
                and target.signal == "ax"
                and self.context.get("text_area_points", {}).get(
                    step["step_id"], step["action"] == "double_click"
                )
                and step.get("relative_window_xy")
                and (target.x, target.y) == center(target.node["frame"])
            ):
                # A mark identifies the container but cannot locate a word in it. A mark with a
                # point on the word inside it does (model_target keeps that point; Codex).
                raise CoreError("HEAL_TARGET_MISSING")
            if hit and not inside(hit["frame"], target.x, target.y):
                target.x, target.y = center(hit["frame"])
            target.node = hit
            retry = self.legacy_retry_selectors.get(step["step_id"])
            condition = step.get("postcondition_ax_contains")
            if (
                retry
                and condition
                and condition.casefold() == accessible_name(retry).casefold()
                and not contains(before, condition)
                and accessible_name(hit)
            ):
                # The compiler learned the appearance of this very retry target.
                # Verify its new AX name after dispatch, then save it with the repair.
                action = step | {"postcondition_ax_contains": accessible_name(hit)}
        advice = answer["risk_level"]
        if (
            dismiss
            and unexpected
            and presses_return(action)
        ):
            # Return may activate Replace without naming it. Use the choices in this sheet.
            for node in visible_nodes(before):
                if node["role"] in BUTTONS and risk_for({"action": "click"}, node) == "destructive":
                    if any(
                        (n["role"], n.get("subrole"), n.get("title")) in unexpected
                        for n in ancestors(node, before)
                    ):
                        advice = "destructive"
                        break
        landed = target.node or element_at(before, target.x, target.y)
        if not dismiss and (
            consent_prompt(landed, before)
            or (accepts(landed) and not CONSENT_ACCEPT.search(step.get("label") or ""))
        ):
            # A repair never takes a consent grant for a step's control, nor accepts anything (an
            # invitation) for a step that did not accept, on whatever look it finally resolved
            # (Codex: a reread brought "Accept all cookies" in; "Accept invite" was repaired onto
            # it; "Accept invitation" stood in for Continue). Refusing fails safe.
            heal_rejected(run, step, answer, "consent_choice")
        move = run.model_move(action, target, before, index, advice, stored=not dismiss)
        if dismiss:
            await run.execute(move, "healed", "vlm")
            self.needs_refocus = True
        elif retry_popup:
            try:
                await self.execute_move(move, "healed", "vlm")
            except MissingPostcondition:
                # full-haiku-39, canvas, moved: the repair's click landed 3 points left of the
                # moved rectangle (the model said 0.7, 0.7) and nothing changed. Such a click is
                # asked about once more, with the missed point. Only a click on page content (a
                # shape, a word) is: selecting the same thing twice is harmless, while a control's
                # click may have acted unseen (Codex). A click that changed anything never is.
                if (
                    click_retried
                    or not content
                    or step["action"] not in CLICK_KINDS
                    or not before.get("window_frame")
                    or not unchanged(before, run.obs)
                ):
                    raise
                # It may have worked late (Codex): look again after 1 s, with the picture. The
                # learned text now, in the same window with the same dialogs, is success; any
                # change in the tree or the pixels means the click is not repeated.
                await asyncio.sleep(MISS_SETTLE_S)
                await run.refresh(run.model_include())
                first = Trace(move.step, before, target), acted_risk(move), dismiss, unexpected
                if self.late_effect(move.step, before, run.obs):
                    return first
                if not unchanged(before, run.obs) or pixels_changed(before, run.obs):
                    raise
                from handiwork_core.runner import log_event

                note = missed_click(target, before)
                log_event(
                    "heal_missed",
                    run_id=(getattr(run, "result", None) or {}).get("run_id"),
                    step_id=step.get("step_id"),
                    x=target.x,
                    y=target.y,
                )
                return await self.model_repair(
                    step,
                    index,
                    may_dismiss=may_dismiss,
                    dismiss_only=dismiss_only,
                    retry_popup=retry_popup,
                    look_again=False,
                    dialog_baseline=dialog_baseline,
                    scrolls=scrolls,
                    missed={"note": note, "first": first, "before": before},
                    click_retried=True,
                )
        else:
            await self.dispatch(move, "healed", "vlm")
        return Trace(move.step, before, target), acted_risk(move), dismiss, unexpected

    def late_effect(self, step, before, now):
        """The step's learned text now shows, in the same window with the same dialogs: the click
        that was reported failed had worked (its step row is corrected)."""
        condition = step.get("postcondition_ax_contains")
        if not (
            condition
            and contains(now, condition)
            and same_look(before, now)
            and dialog_owners(before) == dialog_owners(now)  # not a replacement sheet (Codex)
        ):
            return False
        if late := getattr(self.run, "late_success", None):
            late(step["step_id"])
        return True

    @staticmethod
    def recovery(trace, risk, blockers):
        action = {
            k: trace.action[k]
            for k in ("action", "step_id", "label", "key", "modifiers", "text", "dx", "dy")
            if trace.action.get(k) is not None
        }
        return {"dialogs": list(blockers), "step": action | signals(trace) | {"risk_level": risk}}

    async def heal(self, step, original, index, *, may_dismiss, retry_resolution=False):
        run = self.run
        if not run.options["allow_heal"]:
            raise CoreError("HEAL_DISABLED")
        await run.session.halo("healing")
        result = await self.model_repair(
            step, index, may_dismiss=may_dismiss, retry_resolution=retry_resolution
        )
        if result is None:
            return
        trace, risk, dismissed, unexpected = result
        if dismissed:
            recovery = self.recovery(trace, risk, unexpected)
            run.limit()
            recovery = await self.verify_dismissal(step, index, unexpected, recovery, "DIALOG_STILL_PRESENT")
            target = await self.live_target(step, run.options["selector_signals"])
            if target is None:
                trace, risk, _, _ = await self.model_repair(step, index, may_dismiss=False)
            else:
                trace = Trace(step, run.obs, target)
                move = move_for(step, target, run.obs, index)
                await self.execute_move(move, "compiled", target.signal)
                risk = acted_risk(move)
            if unexpected and recovery:
                self.context.setdefault("recoveries", {})[step["step_id"]] = recovery
        patch = signals(trace)
        if condition := trace.action.get("postcondition_ax_contains"):
            patch["postcondition_ax_contains"] = condition
        if (
            trace.target.signal == "ax"
            and not trace.observation.get("window_b64")
            and patch["relative_window_xy"]
        ):
            # A verified AX target after dismissal has no new pixels to fingerprint.
            patch.pop("visual_anchor_phash")
        node = trace.target.node
        if node and node.get("role") == "AXTextArea" and node.get("frame"):
            # A recording has no flag: an off-center repair point is a word, and is kept (Codex).
            points = self.context.setdefault("text_area_points", {})
            flag = points.get(step["step_id"])
            word = (trace.target.x, trace.target.y) != center(node["frame"])
            if flag or (flag is None and word):
                points[step["step_id"]] = True
                offsets = self.context.setdefault("text_area_offsets", {})
                offsets[step["step_id"]] = text_offset(trace.target, node)
        # A repair never lowers what the step was learned as (Codex: use the higher risk).
        levels = [v for v in (original.get("risk_level"), risk) if v in RISK_ORDER]
        original.update(patch, risk_level=max(levels, key=RISK_ORDER.index, default=risk))
        self.save_heal()

    def save_heal(self):
        run = self.run
        if run.options["persist_heal"]:
            self.checkpoint_before_patch()
            self.skill["version"] += 1
            self.skill["stats"]["heals"] += 1
            self.skill["updated_ts"] = stamp()
            run.store.save(self.skill, self.task_key, self.context)
        run.usage["heals"] += 1
        run.usage["healed_automatically"] = True

    def checkpoint_before_patch(self):
        """Keep the starting revision addressable by skill_id for external benchmark grading."""
        if (
            self.checkpoint_saved
            or os.getenv("HANDIWORK_BENCHMARK_DB") != "1"
            or not self.run.options.get("skill_id")
        ):
            return
        store = self.run.store
        document, context, _ = store.lookup(self.skill["bundle_id"], self.skill["skill_id"], explicit=True)
        key = "benchmark_before_" + uuid.uuid5(uuid.NAMESPACE_URL, self.run.result["run_id"]).hex
        if store.lookup(document["bundle_id"], key, explicit=True) or store.lookup(
            document["bundle_id"], key
        ):
            raise CoreError("CHECKPOINT_ALREADY_EXISTS")
        # Copy the persisted pre-run context too: it contains defaults and guarded dialog recoveries.
        store.save(document | {"skill_id": key}, key, context)
        self.checkpoint_saved = True

    def target(self, step, allowed):
        obs = self.run.obs
        if step["action"] == "type" and self.in_the_way(obs, step["step_id"]):
            return None
        target = resolve(step, obs, allowed)
        selector = self.pointer_selector(step)
        # A refused flat anchor leaves its position. Check that position as a picture match would
        # have been checked (review of the full-haiku-38 fixes: with repairs off, a blank "Project
        # Name" anchor fell through to the position, which is now the Description field). The
        # relative-only ablation still never verifies.
        visual = target is not None and (
            target.signal == "phash"
            or (target.signal == "relative_xy" and "phash" in allowed and flat_anchor(step))
        )
        if (
            visual
            and selector.get("role") in INTERACTIVE | TEXT_INPUTS | BUTTONS | TOGGLES
        ):
            # A blank text field can fingerprint like empty canvas or the browser address bar.
            # If AX can see controls, a visual hit must land in a compatible control and context.
            # A plain position fallback is not checked: rule 7 of agent-core/CLAUDE.md (relative_xy
            # clicks "with no verification"); with repairs on, a mixed-signal replay never clicks
            # one (below), and with repairs off that blind guess is what the ablation measures.
            hit = repair_hit(target, obs, selector)
            roles = selector.get("ancestor_roles") or []
            if (
                not compatible_target(selector, hit, obs)
                or not field_identity(selector, hit)
                or not button_identity(selector, hit)
                or (roles and [n["role"] for n in ancestors(hit, obs)][: len(roles)] != roles)
            ):
                if selector["role"] in TEXT_INPUTS:
                    return None
                target = resolve(step, obs, ["relative_xy"]) if "relative_xy" in allowed else None
            else:
                target.node = hit
        if target and visual and not selector.get("role"):
            # A step learned on a label's own text must find that text at the point: a picture match
            # holds the start of "Sort Lines Ascending" for "Sort Lines Descending" too (Codex, round
            # 29). Else the step is repaired.
            if (
                self.context.get("read_labels", {}).get(step["step_id"])
                and "ax" in allowed
                and not reads_label(obs, target.x, target.y, step.get("label"))
            ):
                return None
            if "page" in selector:
                hit = repair_hit(target, obs)
                parents = {n["idx"]: n for n in nodes(obs) if "idx" in n}
                if not hit or in_web_area(hit, parents) != selector["page"]:
                    return None
            # An ungrounded cold click has no field identity to compare against.
            if step["step_id"] in self.unbound_field_clicks or any(
                n["role"] in TEXT_INPUTS and inside(n.get("frame"), target.x, target.y) for n in nodes(obs)
            ):
                return None
        if target and selector.get("role") == "AXTextArea" and "ax" in allowed:
            point = step.get("relative_window_xy")
            positions = self.context.get("text_area_points", {})
            if point and positions.get(step["step_id"], True):
                if target.signal != "ax":
                    return None
                # full-haiku-39, VS Code edit JSON, moved: the window shrank and the line stayed,
                # so the word's window fraction fell 12 points above it. The same text keeps the
                # word at the same place in its text area.
                evidence = self.context.get("text_area_offsets", {}).get(step["step_id"])
                if word_evidence(evidence):
                    # The word's text was recorded: other text or another size is a repair, never
                    # a guess by window fraction, which could land on another word (Codex).
                    word = offset_point(evidence, target.node)
                    if not word:
                        return None
                    x, y = word
                elif not obs.get("window_frame"):
                    return None
                else:
                    x, y = global_point(window(obs), *point)
                # Inside the line and inside the window (a clipped text area; Codex).
                if not obs.get("window_frame") or not inside(window(obs), x, y):
                    return None
                if not inside(target.node["frame"], x, y):
                    return None
                target.x, target.y = x, y
        if target and target.signal == "ax" and not compatible_target(selector, target.node, obs):
            return None
        if target and target.signal == "relative_xy" and self.run.options["allow_heal"] and len(allowed) != 1:
            return None
        # A coordinate fallback can hit the sheet covering an absent control.
        # The relative-only ablation intentionally never verifies the target.
        if (
            target
            and target.signal in {"phash", "relative_xy"}
            and "ax" in allowed
            and step.get("ax_selector")
        ):
            if self.in_the_way(obs, step["step_id"]):
                return None
        return target

    def after_typing_step(self, step):
        """The skill's own step right after a typing step: not a saved recovery (Codex, thirteenth
        round: a saved dismissal's own sheet counted as a dialog in its way)."""
        own = {s["step_id"] for s in self.skill.get("steps", [])}
        return self.after_typing and step.get("step_id") in own

    async def live_target(self, step, allowed):
        target = await self.resolve_live(step, allowed)
        if target is None or step["action"] == "type" or not self.after_typing_step(step):
            return target
        # Codex, twelfth to fifteenth rounds: a dialog that came up after the typing held a
        # same-named button, covered an image-grounded target, or would take a key such as Tab.
        # With a dialog the step was not learned with in the look the target came from, no
        # target: the repair decides.
        if self.in_the_way(self.run.obs, step["step_id"]):
            return None
        return target

    async def resolve_live(self, step, allowed):
        run = self.run
        if step["action"] == "type":
            if not run.fresh or run.obs.get("ax_tree_json") is None:
                await run.refresh(["ax_tree"])
            await run.settle_tree(["ax_tree"])
            if not nodes(run.obs):
                raise CoreError("MISSING_AX_TREE")
        if step["action"] in POINTER:
            after_typing = self.after_typing_step(step)
            visual = "phash" in allowed and step.get("visual_anchor_phash") and step.get("relative_window_xy")
            can_match_ax = "ax" in allowed and step.get("ax_selector")
            if not run.fresh:
                if visual and not can_match_ax:
                    await run.refresh(["ax_tree", "window"])
                    await run.settle_tree(["ax_tree", "window"])
                    return self.target(step, allowed)
                await run.refresh(["ax_tree"])
            await run.settle_tree(["ax_tree"])
            learned = {tuple(d) for d in self.learned_dialogs(step.get("step_id"))}
            missing = learned and not learned <= dialogs(run.obs)
            # A match while the step's learned dialog is missing is the window's own control of
            # that name, not the step's (Codex, fourteenth round): wait for the dialog first.
            if can_match_ax and (missing or not match_ax(step["ax_selector"], run.obs)):
                # full-haiku-30 and -32, Dock: System Settings publishes a pane's tree a moment
                # after the click that opened it. Read again before pixels or a repair.
                # full-haiku-41, Hot Corners: its sheet reached the tree 2 to 3 s after the click,
                # and the picture, taken mid-animation, put the pop-up 18 points low. A dialog
                # the step was learned in and the tree does not show yet gets the longer wait.
                wait = DIALOG_WAIT_S if missing else SELECTOR_WAIT_S
                if after_typing:
                    # chrome-focus-42e: the toggle step looked for its target 1 s after the search
                    # box was given its name, before Chrome listed it, and the replay failed.
                    wait = max(wait, TYPED_RESULT_WAIT_S)
                deadline = time.monotonic() + wait
                while time.monotonic() < deadline:
                    await asyncio.sleep(0.2)
                    await run.refresh(["ax_tree"])
                    if after_typing:
                        run.check_plan()  # an Esc during the longer wait stops it (Codex)
                    # While that dialog is missing, a match elsewhere (a window's own OK, shown
                    # first) does not end the wait: the dialog's control is the step's (Codex).
                    if match_ax(step["ax_selector"], run.obs) and (
                        not missing or learned <= dialogs(run.obs)
                    ):
                        break
            if (
                visual
                and not run.obs.get("window_b64")
                and not (can_match_ax and match_ax(step["ax_selector"], run.obs))
            ):
                previous = run.obs
                # Right after typing, the picture comes with its own tree, so that a dialog that
                # came up since shows in the look the target is judged on (Codex, fifteenth round).
                image = await run.session.observe(["ax_tree", "window"] if after_typing else ["window"])
                # A picture of another window with the same app, title and frame is told by its
                # number (Codex, round 30: window A's tree on window B's picture).
                same = same_look(previous, image)
                if same and after_typing:
                    run.observe(image)
                elif same:
                    run.observe(image | {"ax_tree_json": previous.get("ax_tree_json")})
                    run.tree_checked = True  # Same tree as the settled observation.
                else:
                    run.observe(image)  # Reject a changed frontmost app before resolving again.
                    await run.refresh(["ax_tree", "window"])
                    await run.settle_tree(["ax_tree", "window"])
        return self.target(step, allowed)

    def skip_dismissal(self, step):
        guard = self.context.get("dismiss_if_present", {}).get(step["step_id"])
        return guard and not (dialogs(self.run.obs) & {tuple(d) for d in guard})

    async def verify_end(self, step, index):
        if "end_dialogs" not in self.context:
            return  # Recordings and older skills have no observed end baseline.
        run = self.run
        await asyncio.sleep(0.2)  # Save can acknowledge before the replacement sheet appears.
        await run.refresh(["ax_tree"])
        await run.settle_tree(["ax_tree"])
        run.check_plan()
        if not nodes(run.obs):
            raise CoreError("MISSING_AX_TREE")
        expected = {tuple(d) for d in self.context["end_dialogs"]}
        blockers = dialogs(run.obs) - expected
        if not blockers:
            return
        saved = self.context.get("end_recovery")
        verified = await self.dismiss_blockers(step, index, blockers, saved, expected=expected)
        if not nodes(run.obs) or dialogs(run.obs) - expected:
            raise CoreError("POSTCONDITION_FAILED")
        if verified and verified != saved:
            self.context["end_recovery"] = verified
            self.save_heal()

    async def replay(self):
        run, skill, context = self.run, self.skill, self.context
        run.result["skill_id"] = skill["skill_id"]
        steps = ordered_steps(skill["steps"])
        values = context.get("defaults", {}) | run.options.get("parameters", {})
        actions = [bind_text(s, values) for s in steps]
        allowed = run.options["selector_signals"]
        self.unbound_field_clicks = {
            click["step_id"]
            for click, following in pairwise(steps)
            if click["action"] == "click"
            and not click.get("ax_selector")
            and following["action"] == "type"
            and "field" in (click.get("label") or "").casefold().split()
        }
        if skill["stats"]["runs"]:
            run.compiled_estimate = skill["stats"]["avg_ms"]
        await run.session.halo("compiled_ready")
        # A legacy coordinate miss can be followed by a confirmed, same-label AX retry.
        # Its selector supplies independent evidence for the identity of the intended control.
        pointer_targets = context.get("pointer_targets", {})
        for first, retry in pairwise(steps):
            if (
                first["action"] == retry["action"] == "click"
                and not first.get("ax_selector")
                and first.get("label")
                and first["label"] == retry.get("label")
                and retry.get("ax_selector")
            ):
                retry_selector = retry["ax_selector"] | pointer_targets.get(retry["step_id"], {})
                side = pointer_targets.get(first["step_id"], {}).get("page")
                if side is None or selector_page(retry_selector) in (None, side):
                    self.legacy_retry_selectors[first["step_id"]] = retry_selector
        known_retries = context.get("redundant_if_satisfied", {})
        completed = 0
        for i, (original, step) in enumerate(zip(steps, actions, strict=True)):
            guarded = step["step_id"] in context.get("recoveries", {}) or step["step_id"] in context.get(
                "dismiss_if_present", {}
            )
            if guarded:
                if not run.fresh:
                    await run.refresh(["ax_tree"])
                await run.settle_tree(["ax_tree"])
            if self.skip_dismissal(step):
                continue
            learned_dialogs = context.get("dismiss_if_present", {}).get(step["step_id"])
            if learned_dialogs and step["action"] == "hotkey":
                if not keyboard_dismissal_fits(run.obs, {tuple(d) for d in learned_dialogs}):
                    # Its key reaches whichever dialog has focus, and another one is shown: stop
                    # rather than press it there (Codex).
                    raise CoreError("DIALOG_STILL_PRESENT")
            run.progress = completed
            if step["step_id"] not in context.get("dismiss_if_present", {}):
                completed += 1
            run.limit()
            recovered = False
            guard = context.get("recoveries", {}).get(step["step_id"])
            if guard and dialogs(run.obs) & {tuple(d) for d in guard["dialogs"]}:
                recovery = guard["step"]
                usable = self.saved_recovery_usable(guard)
                if usable and (target := await self.live_target(recovery, allowed)):
                    await run.execute(move_for(recovery, target, run.obs, i + 1), "compiled", target.signal)
                    recovered = True
                    self.needs_refocus = True
                    verified = await self.verify_dismissal(
                        step, i + 1, {tuple(d) for d in guard["dialogs"]}, guard, "DIALOG_STILL_PRESENT"
                    )
                    if verified and verified != guard:
                        context["recoveries"][step["step_id"]] = verified
                        self.save_heal()
                if not recovered:
                    # The blocker is still shown and its saved dismissal could not be used: the step
                    # would act behind it (Codex: a click landed on the upper sheet's OK). A repair
                    # dismisses it first, or the run stops.
                    if not run.options["allow_heal"]:
                        raise CoreError("DIALOG_STILL_PRESENT")
                    await self.heal(step, original, i + 1, may_dismiss=True, retry_resolution=True)
                    continue
            if presses_return(step) or (
                step["action"] == "hotkey" and (step.get("key") or "").casefold() in DELETE_KEYS
            ):
                # The preceding action or a user confirmation can change focus; Return and the
                # Delete keys are judged by it (Codex, tenth review: a Delete was judged stale).
                await run.refresh(["ax_tree"])
                await run.settle_tree(["ax_tree"])
            target = await self.live_target(step, allowed)
            if target and target.signal == "ax" and self.toggle_satisfied(step, target.node):
                continue
            if (
                target is None
                and (
                    (
                        i > 0
                        and steps[i - 1]["step_id"] in self.legacy_retry_selectors
                        and (step.get("ax_selector") or {}).get("role") == "AXButton"
                        and step.get("postcondition_ax_contains")
                    )
                    or step["step_id"] in known_retries
                )
                and not dialogs(run.obs)
                and contains(run.obs, step["postcondition_ax_contains"])
                and run.result["steps"]
                and run.result["steps"][-1]["ok"]
                and (
                    run.result["steps"][-1]["source"] == "healed"
                    or known_retries.get(step["step_id"]) == steps[i - 1]["step_id"]
                )
                and run.result["steps"][-1]["step_id"] == steps[i - 1]["step_id"]
            ):
                context.setdefault("redundant_if_satisfied", {})[step["step_id"]] = steps[i - 1]["step_id"]
                continue
            if target is not None:
                move = move_for(step, target, run.obs, i + 1)
                if run.approved.get(step["step_id"]) != move.preview:
                    # Preview the longest currently grounded prefix. Later UI may not exist yet.
                    moves = [move]
                    for j in range(
                        i + 1, min(len(steps), i + run.options["max_steps"] - run.taken())
                    ):
                        if not run.fresh:
                            break
                        if self.skip_dismissal(actions[j]):
                            continue
                        future = self.target(actions[j], allowed)
                        if future is None:
                            break
                        moves.append(move_for(actions[j], future, run.obs, j + 1, future=True))
                    await run.preview(moves, "compiled_skill")
                done = await self.execute_move(move, "compiled", target.signal, retry_target=True)
                if move.step.get("risk_level") == "destructive" != original.get("risk_level"):
                    # The daemon needed Space for this step (its own judgement, or a refusal): the
                    # skill keeps that, saved with the run's stats below (Codex).
                    original["risk_level"] = "destructive"
                if done:
                    if step["step_id"] in context.get("dismiss_if_present", {}):
                        self.needs_refocus = True
                    continue
            await self.heal(step, original, i + 1, may_dismiss=not recovered, retry_resolution=target is None)
            if step["step_id"] in context.get("dismiss_if_present", {}):
                self.needs_refocus = True
        if actions:
            await self.verify_end(actions[-1], len(actions))
        if not run.options["persist_heal"]:
            return
        stats = skill["stats"]
        elapsed = (time.monotonic() - run.start) * 1000
        stats["avg_ms"] = (stats["avg_ms"] * stats["runs"] + elapsed) / (stats["runs"] + 1)
        stats["runs"] += 1
        stats["last_run_ts"] = stamp()
        self.run.store.save(skill, self.task_key, self.context)
