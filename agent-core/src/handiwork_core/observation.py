"""Projection of raw daemon observations for execution and the diagnostic API."""

import base64
import io
import unicodedata
from collections import Counter

from PIL import Image

from handiwork_core.grounding.hybrid_grounder import (
    CONTROL_ROLES,
    INTERACTIVE,
    TEXT_EDITORS,
    nodes,
    out_of_view,
)

# Chromium browsers and Electron editors: their windows show a web page, which may be missing from
# the accessibility tree for a few seconds after the app starts (the benchmark relaunches Chrome).
WEB_APPS = {
    "com.google.Chrome",
    "com.google.Chrome.canary",
    "org.chromium.Chromium",
    "com.microsoft.edgemac",
    "com.brave.Browser",
    "com.microsoft.VSCode",
    "com.microsoft.VSCodeInsiders",
    "com.vscodium",
    "com.todesktop.230313mzl4w4u92",
}


def native_window(obs):
    """A window with no web page in it at all: a native app's, not a browser's or an editor's
    (whose page can be missing from the tree for a few seconds)."""
    if obs.get("bundle_id") in WEB_APPS | {"com.apple.Safari"}:
        return False
    return not any(n.get("role") == "AXWebArea" for n in nodes(obs))


def named(node):
    if node and not node.get("title") and node.get("description"):
        return node | {"title": node["description"]}
    return node


def normalized(obs):
    tree = obs.get("ax_tree_json")
    if tree is None:
        return obs
    return obs | {"ax_tree_json": tree | {"nodes": [named(n) for n in nodes(obs)]}}


def sparse(obs):
    elements = nodes(obs)
    if not elements:
        return bool(obs.get("window_frame"))
    # The daemon emits DFS preorder. Use parent indices when available and depth otherwise.
    web_nodes = set()
    web_depth = None
    saw_web = False
    for node in elements:
        depth = node.get("depth")
        if depth is not None and web_depth is not None and depth <= web_depth:
            web_depth = None
        if node["role"] == "AXWebArea":
            saw_web = True
            web_depth = depth
        elif "parent" in node:
            if node["parent"] not in web_nodes:
                continue
        elif web_depth is None:
            continue
        if "idx" in node:
            web_nodes.add(node["idx"])
        if node["role"] in INTERACTIVE:
            return False
    return saw_web


# The visible text an agent may read back to check an outcome: headings, status lines, dialog text.
# Never what the user typed (text inside an editor, a date field or a stepper), never a control's own
# label (interactive_sample has those), the menu bar, tables, lists and outlines (mail, chat, data), or
# a browser's own chrome.
TEXT_ROLES = {"AXStaticText", "AXHeading"}
TEXT_HIDERS = (
    TEXT_EDITORS
    | CONTROL_ROLES
    | {"AXComboBox", "AXDateField", "AXIncrementor", "AXMenuButton", "AXSegmentedControl", "AXSlider"}
    | {"AXMenuBar", "AXTable", "AXRow", "AXCell", "AXList", "AXOutline"}
)
EDITOR_SUBROLES = {"AXSecureTextField", "AXSearchField"}
DIALOG_WORDS = ("sheet", "dialog", "alert")
STATUS_SUBROLES = {
    "AXApplicationStatus",
    "AXApplicationAlert",
    "AXApplicationAlertDialog",
    "AXApplicationDialog",
}
TEXT_ITEMS, TEXT_CHARS, TEXT_TOTAL = 20, 100, 1600
# Text outside the page is the app's own chrome (tabs, toolbar, account). More apps than WEB_APPS,
# which is about pages that load late.
TEXT_WEB_APPS = WEB_APPS | {
    "com.apple.Safari",
    "com.apple.SafariTechnologyPreview",
    "org.mozilla.firefox",
    "company.thebrowser.Browser",
    "com.vivaldi.Vivaldi",
    "com.operasoftware.Opera",
    "com.kagi.kagimacOS",
    "com.tinyspeck.slackmacgap",
    "com.hnc.Discord",
    "com.microsoft.teams2",
    "notion.id",
    "md.obsidian",
    "com.figma.Desktop",
}


# Web browsers: a skill with no known site never runs in one without Space, since the page in front
# may be one a website filled (an about:blank popup). Apps that only show their own pages are not here.
BROWSERS = {
    "com.google.Chrome",
    "com.google.Chrome.beta",
    "com.google.Chrome.dev",
    "com.google.Chrome.canary",
    "org.chromium.Chromium",
    "com.microsoft.edgemac",
    "com.microsoft.edgemac.Beta",
    "com.microsoft.edgemac.Dev",
    "com.microsoft.edgemac.Canary",
    "com.brave.Browser",
    "com.brave.Browser.beta",
    "com.brave.Browser.nightly",
    "com.vivaldi.Vivaldi",
    "com.operasoftware.Opera",
    "com.operasoftware.OperaGX",
    "company.thebrowser.Browser",
    "company.thebrowser.dia",
    "org.mozilla.firefox",
    "org.mozilla.firefoxdeveloperedition",
    "org.mozilla.nightly",
    "app.zen-browser.zen",
    "com.apple.Safari",
    "com.apple.SafariTechnologyPreview",
    "com.kagi.kagimacOS",
    "com.duckduckgo.macos.browser",
}


def web_browser(bundle_id):
    """A browser, or a web app installed from one (Safari's Add to Dock, Chrome's Install page)."""
    bundle = bundle_id or ""
    return (
        bundle in BROWSERS
        or bundle.startswith("com.apple.Safari.WebApp.")
        or any(bundle.startswith(browser + ".app.") for browser in BROWSERS)
    )


def browser_window(obs):
    """A known browser or Electron app, even before its page is in the tree; or another app's window
    with a page in it, unless the app is Apple's (Mail, Books and Help show pages in native windows)."""
    bundle = obs.get("bundle_id") or ""
    if bundle in TEXT_WEB_APPS or bundle.startswith("com.apple.Safari.WebApp."):
        return True
    return not bundle.startswith("com.apple.") and any(n.get("role") == "AXWebArea" for n in nodes(obs))


def lineage(elements):
    """Each node's ancestors, nearest first: by parent index, or by depth in the daemon's preorder."""
    by_index = {n["idx"]: n for n in elements if "idx" in n}
    stack, chains = [], []
    for node in elements:
        if "parent" in node:
            chain, current = [], node
            while (parent := by_index.get(current.get("parent", -1))) is not None and len(chain) < 64:
                chain.append(parent)
                current = parent
        else:
            del stack[node.get("depth", 0) :]
            chain = stack[::-1]
        stack.append(node)
        chains.append(chain)
    return by_index, chains


def tidy(text):
    """One line, without control or invisible format characters (zero-width, bidi overrides)."""
    text = " ".join("".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf")).split())
    return text if len(text) <= TEXT_CHARS else text[: TEXT_CHARS - 1] + "…"


def text_sample(obs):
    """Up to TEXT_ITEMS distinct visible strings: dialog and status text first, then headings, then
    the rest in tree order; at most TEXT_TOTAL characters in all."""
    elements = nodes(obs)
    by_index, chains = lineage(elements)
    web = browser_window(obs)
    buckets = ([], [], [])
    for node, chain in zip(elements, chains, strict=True):
        role = node.get("role")
        if role not in TEXT_ROLES:
            continue
        keys = ("title", "value", "description") if role == "AXHeading" else ("value", "title", "description")
        text = next((t for k in keys if isinstance(v := node.get(k), str) and (t := tidy(v))), "")
        roles = {a.get("role") for a in chain}
        # A list in a page's alert, status or dialog region is what it says (the errors of a form);
        # native sheets keep theirs hidden (an Open sheet's files).
        status = any(a.get("subrole") in STATUS_SUBROLES for a in (node, *chain))
        hiders = TEXT_HIDERS - {"AXList"} if status else TEXT_HIDERS
        if not text or roles & hiders or any(a.get("subrole") in EDITOR_SUBROLES for a in chain):
            continue
        dialog = status or any(
            any(w in f"{a.get('role') or ''} {a.get('subrole') or ''}".lower() for w in DIALOG_WORDS)
            for a in (node, *chain)
        )
        if web and "AXWebArea" not in roles and not dialog:
            continue
        if node.get("frame") and out_of_view(node, by_index):
            continue
        buckets[0 if dialog else 1 if role == "AXHeading" else 2].append(text)
    sample, total = [], 0
    for text in dict.fromkeys(t for bucket in buckets for t in bucket):
        if len(sample) == TEXT_ITEMS or total + len(text) > TEXT_TOTAL:
            break
        sample.append(text)
        total += len(text)
    return sample


def summary(obs):
    elements = nodes(obs)
    interactive = [n for n in elements if n["role"] in INTERACTIVE]
    data = {k: obs.get(k) for k in ("bundle_id", "app_name", "window_title", "window_frame")}
    for field in ("app_name", "window_title"):
        if isinstance(data[field], str):
            data[field] = tidy(data[field])
    for kind in ("window", "crop"):
        size = obs.get(f"{kind}_image_size")
        try:
            raw = base64.b64decode(obs.get(f"{kind}_b64") or "", validate=True)
        except ValueError:
            raw = b""
        if raw and not size:
            try:
                with Image.open(io.BytesIO(raw)) as image:
                    size = {"w": image.width, "h": image.height}
            except (OSError, Image.DecompressionBombError):
                pass
        data[f"{kind}_image_size"] = size
        data[f"{kind}_bytes"] = len(raw)
    return data | {
        "node_count": len(elements),
        "truncated": (obs.get("ax_tree_json") or {}).get("truncated"),
        "role_histogram": dict(Counter(n["role"] for n in elements)),
        "interactive_count": len(interactive),
        "deepest_depth": max((n.get("depth", 0) for n in elements), default=0),
        "interactive_sample": [
            {
                k: tidy(v)[:60] if isinstance(v := n.get(k), str) else v
                for k in ("role", "title", "identifier", "description")
            }
            for n in interactive[:60]
        ],
        "text_sample": text_sample(obs),
    }
