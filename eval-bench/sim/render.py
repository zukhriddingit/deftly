"""Turn a SandboxModel into what the real daemon would capture from a Chrome window showing that page:
an `ax_tree` (ipc.schema.json#/$defs/ax_tree) and window / cursor-crop images drawn with Pillow.

Modeling choices that mirror Chrome on macOS (documented so the integrator can check them):
* Interactive web nodes carry their accessible name in `title` and their DOM id in `identifier`
  (the daemon maps AXDOMIdentifier to identifier for web content).
* While a modal <dialog> is open, the page behind it is inert and is left out of the tree; the
  dialog is an AXGroup with subrole AXApplicationDialog.
* Hidden elements are not in the tree (the daemon drops invisible nodes).
* The tree has two roots: the focused window and the app's menu bar.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from dataclasses import dataclass, field
from functools import cache
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from drift_sandboxes.model import SandboxModel, center

ROLE_BY_KIND = {
    "button": "AXButton",
    "checkbox": "AXCheckBox",
    "radio": "AXRadioButton",
    "text": "AXTextField",
}
MENU_TITLES = ("Chrome", "File", "Edit", "View", "History", "Bookmarks", "Profiles", "Tab", "Window", "Help")
MAX_WINDOW_PX = 1280
CROP_PX = 512


@dataclass
class SimScreen:
    """Where the simulated Chrome window sits, in global top-left points."""

    window_frame: dict[str, float] = field(default_factory=lambda: {"x": 100, "y": 100, "w": 1200, "h": 880})
    toolbar_h: float = 80
    screen_scale: float = 1
    screens: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {"frame": {"x": 0, "y": 0, "w": 3440, "h": 1440}, "scale": 1, "is_main": True}
        ]
    )
    bundle_id: str = "com.google.Chrome"
    app_name: str = "Google Chrome"
    image_format: str = "JPEG"
    # Where web content carries its accessible name. Chrome often leaves AXTitle empty and puts the
    # name in AXDescription; "description" reproduces that so the core's fallback is exercised.
    name_field: str = "title"

    @property
    def web_origin(self) -> tuple[float, float]:
        return self.window_frame["x"], self.window_frame["y"] + self.toolbar_h

    @property
    def web_frame(self) -> dict[str, float]:
        x, y = self.web_origin
        return {"x": x, "y": y, "w": self.window_frame["w"], "h": self.window_frame["h"] - self.toolbar_h}

    def to_global(self, frame: dict) -> dict:
        ox, oy = self.web_origin
        return {"x": ox + frame["x"], "y": oy + frame["y"], "w": frame["w"], "h": frame["h"]}

    def to_viewport(self, x: float, y: float) -> tuple[float, float] | None:
        """Global point -> viewport point, or None if the point is not over the web content."""
        wf = self.web_frame
        if not (wf["x"] <= x <= wf["x"] + wf["w"] and wf["y"] <= y <= wf["y"] + wf["h"]):
            return None
        return x - wf["x"], y - wf["y"]

    @property
    def media_type(self) -> str:
        return "image/png" if self.image_format.upper() == "PNG" else "image/jpeg"


# ----- AX tree ---------------------------------------------------------------------------------
def _node(
    role: str,
    *,
    title: str | None = None,
    value: str | None = None,
    identifier: str | None = None,
    frame: dict | None = None,
    subrole: str | None = None,
    description: str | None = None,
    focused: bool = False,
    actions: list[str] | None = None,
    children: list | None = None,
) -> dict:
    return {
        "role": role,
        "subrole": subrole,
        "title": title,
        "description": description,
        "identifier": identifier,
        "value": None if value is None else str(value)[:200],
        "frame": frame,
        "enabled": True,
        "focused": focused,
        "actions": actions or [],
        "children": children or [],
    }


def _element_node(model: SandboxModel, screen: SimScreen, el: dict) -> dict:
    kind = el["kind"]
    st = model.state
    if kind == "text":
        value = str(st.get(el["bind"]) or "")
    elif kind == "checkbox":
        value = "1" if st.get(el["bind"]) else "0"
    elif kind == "radio":
        value = "1" if st.get(el["bind"]) == el["value"] else "0"
    else:
        value = None
    return _node(
        ROLE_BY_KIND[kind],
        title=el["label"],
        value=value,
        identifier=el["dom_id"],
        frame=screen.to_global(el["frame"]),
        focused=model.focus == el["key"],
        actions=["AXConfirm"] if kind == "text" else ["AXPress"],
    )


def _text_node(model: SandboxModel, screen: SimScreen, t: dict) -> dict:
    text = model.render_text(t["text"])
    frame = screen.to_global(t["frame"])
    if t["style"] == "heading":
        return _node(
            "AXHeading", title=text, frame=frame, children=[_node("AXStaticText", value=text, frame=frame)]
        )
    return _node("AXStaticText", value=text, frame=frame)


def _table_node(screen: SimScreen, tb: dict) -> dict:
    frame = screen.to_global(tb["frame"])
    n_rows = len(tb["rows"]) + 1
    row_h = frame["h"] / n_rows
    col_w = frame["w"] / len(tb["columns"])
    rows = []
    for r, cells in enumerate([tb["columns"], *tb["rows"]]):
        rf = {"x": frame["x"], "y": frame["y"] + r * row_h, "w": frame["w"], "h": row_h}
        cell_nodes = []
        for c, text in enumerate(cells):
            cf = {"x": frame["x"] + c * col_w, "y": rf["y"], "w": col_w, "h": row_h}
            cell_nodes.append(
                _node("AXCell", frame=cf, children=[_node("AXStaticText", value=text, frame=cf)])
            )
        rows.append(_node("AXRow", frame=rf, children=cell_nodes))
    return _node("AXTable", title=tb.get("label"), frame=frame, children=rows)


def _web_children(model: SandboxModel, screen: SimScreen) -> list[dict]:
    view = model.view
    if model.popup_shown():
        p = model.popup
        pf = screen.to_global(p["frame"])
        kids = [
            _node(
                "AXHeading",
                title=p["title"],
                frame=pf,
                children=[_node("AXStaticText", value=p["title"], frame=pf)],
            ),
            _node("AXStaticText", value=p["body"], frame=pf),
        ]
        kids += [
            _node(
                "AXButton",
                title=b["label"],
                identifier=b["dom_id"],
                frame=screen.to_global(b["frame"]),
                actions=["AXPress"],
            )
            for b in p["buttons"]
        ]
        return [
            _node(
                "AXGroup",
                subrole="AXApplicationDialog",
                title=p["title"],
                identifier=p["dom_id"],
                frame=pf,
                children=kids,
            )
        ]

    groups: dict[str | None, list] = {None: []}
    region_nodes = []
    for r in view["regions"]:
        if not model.is_visible(r):
            groups[r["key"]] = None  # hidden: drop its children too
            continue
        node = _node("AXGroup", title=r.get("label"), frame=screen.to_global(r["frame"]))
        groups[r["key"]] = node["children"]
        region_nodes.append(node)
    top: list[dict] = list(region_nodes)

    def bucket(item: dict) -> list | None:
        reg = item.get("region")
        if reg is None or reg not in groups:
            return top
        return groups[reg]

    for t in view["texts"]:
        b = bucket(t)
        if b is not None and model.is_visible(t):
            b.append(_text_node(model, screen, t))
    for tb in view["tables"]:
        b = bucket(tb)
        if b is not None and model.is_visible(tb):
            b.append(_table_node(screen, tb))
    for el in view["elements"]:
        b = bucket(el)
        if b is not None and model.is_visible(el):
            b.append(_element_node(model, screen, el))
    return top


def _names_to_description(nodes: list[dict]) -> None:
    """Move every web node's name from title to description (title left empty), recursively."""
    for n in nodes:
        if n.get("title") is not None:
            n["description"], n["title"] = n["title"], None
        _names_to_description(n["children"])


def _menu_bar(screen: SimScreen) -> dict:
    main = next((s for s in screen.screens if s.get("is_main")), screen.screens[0])
    mf = main["frame"]
    items, x = [], mf["x"] + 40
    for title in MENU_TITLES:
        w = 14 + 8 * len(title)
        items.append(
            _node(
                "AXMenuBarItem",
                title=title,
                frame={"x": x, "y": mf["y"], "w": w, "h": 25},
                actions=["AXPress", "AXCancel"],
            )
        )
        x += w
    return _node("AXMenuBar", frame={"x": mf["x"], "y": mf["y"], "w": mf["w"], "h": 25}, children=items)


def build_tree(model: SandboxModel | None, screen: SimScreen, url: str) -> list[dict]:
    """Nested roots (window, menu bar); flatten with `flatten`."""
    wf = dict(screen.window_frame)
    title = model.view["page_title"] if model else "New Tab"
    tb = {"x": wf["x"], "y": wf["y"], "w": wf["w"], "h": screen.toolbar_h}
    toolbar = _node(
        "AXToolbar",
        frame=tb,
        children=[
            _node(
                "AXButton",
                title="Back",
                frame={"x": wf["x"] + 80, "y": wf["y"] + 44, "w": 28, "h": 28},
                actions=["AXPress"],
            ),
            _node(
                "AXButton",
                title="Forward",
                frame={"x": wf["x"] + 112, "y": wf["y"] + 44, "w": 28, "h": 28},
                actions=["AXPress"],
            ),
            _node(
                "AXButton",
                title="Reload",
                frame={"x": wf["x"] + 144, "y": wf["y"] + 44, "w": 28, "h": 28},
                actions=["AXPress"],
            ),
            _node(
                "AXTextField",
                title="Address and search bar",
                value=url,
                frame={"x": wf["x"] + 184, "y": wf["y"] + 42, "w": wf["w"] - 240, "h": 32},
                actions=["AXConfirm"],
            ),
        ],
    )
    web = _node(
        "AXWebArea",
        title=title,
        frame=screen.web_frame,
        children=_web_children(model, screen) if model else [],
    )
    if screen.name_field == "description":
        _names_to_description(web["children"])
    window = _node(
        "AXWindow",
        subrole="AXStandardWindow",
        title=title,
        frame=wf,
        focused=True,
        actions=["AXRaise"],
        children=[toolbar, web],
    )
    return [window, _menu_bar(screen)]


def flatten(roots: list[dict], max_depth: int = 40, max_nodes: int = 600) -> tuple[list[dict], bool]:
    """DFS pre-order with idx/parent/depth. Nodes at depth >= max_depth or beyond max_nodes are cut."""
    out: list[dict] = []
    truncated = False

    def visit(n: dict, parent: int, depth: int) -> None:
        nonlocal truncated
        if depth >= max_depth or len(out) >= max_nodes:
            truncated = True
            return
        flat = {k: v for k, v in n.items() if k != "children"}
        flat.update(idx=len(out), parent=parent, depth=depth)
        out.append(flat)
        me = flat["idx"]
        for c in n["children"]:
            visit(c, me, depth + 1)

    for r in roots:
        visit(r, -1, 0)
    return out, truncated


def ax_tree(
    model: SandboxModel | None, screen: SimScreen, url: str, max_depth: int = 40, max_nodes: int = 600
) -> dict:
    nodes, truncated = flatten(build_tree(model, screen, url), max_depth, max_nodes)
    return {
        "bundle_id": screen.bundle_id,
        "app_name": screen.app_name,
        "pid": 4242,
        "window_title": model.view["page_title"] if model else "New Tab",
        "window_frame": dict(screen.window_frame),
        "nodes": nodes,
        "truncated": truncated,
    }


def post_ax_hash(model: SandboxModel | None, screen: SimScreen, url: str) -> str:
    """Hash over the focused window's tree: role, title, identifier, frame rounded to whole points."""
    nodes, _ = flatten(build_tree(model, screen, url)[:1], max_depth=64, max_nodes=100_000)
    key = [
        (
            n["role"],
            n["title"],
            n["identifier"],
            None if n["frame"] is None else [round(n["frame"][k]) for k in ("x", "y", "w", "h")],
        )
        for n in nodes
    ]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]


# ----- images ----------------------------------------------------------------------------------
def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


@cache
def _font(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size=max(6, px))


def render_window(model: SandboxModel | None, screen: SimScreen, url: str, scale: float) -> Image.Image:
    """The window at `scale` pixels per point (window-local: pixel (0,0) is the window's top-left)."""
    wf = screen.window_frame
    W, H = max(1, round(wf["w"] * scale)), max(1, round(wf["h"] * scale))
    img = Image.new("RGB", (W, H), _rgb("#f2f3f5"))
    d = ImageDraw.Draw(img)
    s = scale
    oy = screen.toolbar_h

    def R(f: dict, dy: float = oy) -> list[float]:
        return [f["x"] * s, (f["y"] + dy) * s, (f["x"] + f["w"]) * s, (f["y"] + f["h"] + dy) * s]

    def text(x: float, y: float, t: str, size: int, fill: str = "#1d1d1f", anchor: str = "la") -> None:
        d.text((x * s, (y + oy) * s), t, font=_font(round(size * s)), fill=_rgb(fill), anchor=anchor)

    # browser chrome
    d.rectangle([0, 0, W, oy * s], fill=_rgb("#dee1e6"))
    d.rounded_rectangle([12 * s, 8 * s, 260 * s, 36 * s], radius=8 * s, fill=_rgb("#ffffff"))
    d.text(
        (24 * s, 14 * s),
        model.view["page_title"] if model else "New Tab",
        font=_font(round(13 * s)),
        fill=_rgb("#1d1d1f"),
    )
    d.rounded_rectangle([184 * s, 42 * s, (wf["w"] - 56) * s, 74 * s], radius=16 * s, fill=_rgb("#ffffff"))
    d.text((200 * s, 50 * s), url[:120], font=_font(round(14 * s)), fill=_rgb("#55565b"))
    for i, glyph in enumerate(("<", ">", "o")):
        d.text(((86 + 32 * i) * s, 48 * s), glyph, font=_font(round(16 * s)), fill=_rgb("#55565b"))
    if model is None:
        return img

    view = model.view
    accent = view.get("accent", "#2a78d6")
    for r in view["regions"]:
        if not model.is_visible(r):
            continue
        style = r.get("style", "panel")
        if style == "header":
            d.rectangle(R(r["frame"]), fill=_rgb(accent))
        elif style == "sidebar":
            d.rectangle(R(r["frame"]), fill=_rgb("#e6e7ea"))
        else:
            if style == "modal":
                sh = dict(r["frame"], x=r["frame"]["x"] + 6, y=r["frame"]["y"] + 10)
                d.rounded_rectangle(R(sh), radius=10 * s, fill=_rgb("#c9cbd0"))
            d.rounded_rectangle(
                R(r["frame"]),
                radius=10 * s,
                fill=_rgb("#ffffff"),
                outline=_rgb("#d7d8dc"),
                width=max(1, round(s)),
            )
    in_header = {r["key"] for r in view["regions"] if r.get("style") == "header"}
    for t in view["texts"]:
        if not model.is_visible(t):
            continue
        f = t["frame"]
        style = t["style"]
        size = {"heading": 24, "caption": 13, "status": 16, "doc": 17}.get(style, 15)
        color = {"caption": "#55565b", "status": "#0b6b2a"}.get(style, "#1d1d1f")
        if style == "heading" and t.get("region") in in_header:
            color = "#ffffff"
        content = model.render_text(t["text"])
        if not t.get("selected"):
            text(f["x"], f["y"], content, size, color)
            continue
        # The page's selected text (static/sandbox.js): a selection highlight, and the bold,
        # italic and underline states drawn on it (Codex, sixth review).
        font = _font(round(size * s))
        x0, y0 = f["x"] * s, (f["y"] + oy) * s
        left, top, right, bottom = d.textbbox((x0, y0), content, font=font)
        d.rectangle([left - s, top - 2 * s, right + 2 * s, bottom + 2 * s], fill=_rgb("#b3d7ff"))
        st = model.state
        # The glyphs on a mask, thickened for bold and slanted for italic, then painted in color.
        mask = Image.new("L", (round(right - left) + 4 * round(s) + 1, round(bottom - top) + 1), 0)
        md = ImageDraw.Draw(mask)
        for dx in ((0, max(1, round(s))) if st.get("bold") else (0,)):
            md.text((dx - (left - x0), -(top - y0)), content, font=font, fill=255)
        if st.get("italic"):
            slant = 0.2  # x moves right by 0.2 per unit of height above the baseline
            shear = (1, slant, -slant * mask.height, 0, 1, 0)
            mask = mask.transform(mask.size, Image.Transform.AFFINE, shear, Image.Resampling.BILINEAR)
        img.paste(Image.new("RGB", mask.size, _rgb(color)), (round(left), round(top)), mask)
        if st.get("underline"):
            d.line([left, bottom + s, right, bottom + s], fill=_rgb(color), width=max(1, round(s)))
    for tb in view["tables"]:
        if not model.is_visible(tb):
            continue
        f = tb["frame"]
        rows = [tb["columns"], *tb["rows"]]
        rh, cw = f["h"] / len(rows), f["w"] / len(tb["columns"])
        for ri, cells in enumerate(rows):
            y = f["y"] + ri * rh
            d.line(
                [f["x"] * s, (y + rh + oy) * s, (f["x"] + f["w"]) * s, (y + rh + oy) * s],
                fill=_rgb("#d7d8dc"),
                width=max(1, round(s)),
            )
            for ci, c in enumerate(cells):
                text(f["x"] + ci * cw + 14, y + rh / 2, c, 15, "#55565b" if ri == 0 else "#1d1d1f", "lm")
    for el in view["elements"]:
        if not model.is_visible(el):
            continue
        f = el["frame"]
        kind = el["kind"]
        focused = model.focus == el["key"]
        border = accent if focused else "#b9bbc1"
        d.rounded_rectangle(
            R(f),
            radius=7 * s,
            fill=_rgb("#ffffff"),
            outline=_rgb(border),
            width=max(1, round((2 if focused else 1) * s)),
        )
        cx, cy = center(f)
        if kind == "button":
            text(cx, cy, el["label"], 15, anchor="mm")
        elif kind in ("checkbox", "radio"):
            on = (
                model.state.get(el["bind"]) is True
                if kind == "checkbox"
                else model.state.get(el["bind"]) == el["value"]
            )
            box = {"x": f["x"] + 10, "y": cy - 8, "w": 16, "h": 16}
            if kind == "radio":
                d.ellipse(
                    R(box),
                    outline=_rgb(accent if on else "#8a8c93"),
                    width=max(1, round(2 * s)),
                    fill=_rgb(accent) if on else _rgb("#ffffff"),
                )
            else:
                d.rounded_rectangle(
                    R(box),
                    radius=4 * s,
                    outline=_rgb(accent if on else "#8a8c93"),
                    width=max(1, round(2 * s)),
                    fill=_rgb(accent) if on else _rgb("#ffffff"),
                )
            text(f["x"] + 36, cy, el["label"], 15, anchor="lm")
        else:
            value = str(model.state.get(el["bind"]) or "")
            shown, color = (value, "#1d1d1f") if value else (el.get("placeholder") or "", "#9a9ba0")
            text(f["x"] + 10, cy, shown, 15, color, "lm")
    if model.popup_shown():
        p = model.popup
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        od.rectangle([0, oy * s, W, H], fill=(20, 22, 28, 115))
        img.paste(Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB"))
        d = ImageDraw.Draw(img)
        pf = p["frame"]
        d.rounded_rectangle(R(pf), radius=12 * s, fill=_rgb("#ffffff"), outline=_rgb("#d7d8dc"))
        text(pf["x"] + 24, pf["y"] + 24, p["title"], 20)
        text(pf["x"] + 24, pf["y"] + 60, p["body"], 15, "#55565b")
        for i, b in enumerate(p["buttons"]):
            last = i == len(p["buttons"]) - 1
            d.rounded_rectangle(
                R(b["frame"]),
                radius=7 * s,
                fill=_rgb(accent if last else "#ffffff"),
                outline=_rgb(accent if last else "#b9bbc1"),
            )
            bx, by = center(b["frame"])
            text(bx, by, b["label"], 15, "#ffffff" if last else "#1d1d1f", "mm")
    return img


def encode(img: Image.Image, fmt: str = "JPEG") -> str:
    buf = io.BytesIO()
    if fmt.upper() == "PNG":
        img.save(buf, format="PNG")
    else:
        img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def window_image(model: SandboxModel | None, screen: SimScreen, url: str) -> tuple[str, dict]:
    """window_b64 (downscaled so width <= 1280 px) and its window_image_size."""
    img = render_window(model, screen, url, screen.screen_scale)
    if img.width > MAX_WINDOW_PX:
        h = round(img.height * MAX_WINDOW_PX / img.width)
        img = img.resize((MAX_WINDOW_PX, h), Image.Resampling.LANCZOS)
    return encode(img, screen.image_format), {"w": img.width, "h": img.height}


def cursor_crop(model: SandboxModel | None, screen: SimScreen, url: str, cursor: dict) -> tuple[str, dict]:
    """crop_b64: 512x512 px centered on the cursor with a red crosshair, and crop_frame in points."""
    scale = screen.screen_scale
    full = render_window(model, screen, url, scale)
    wf = screen.window_frame
    side_pt = CROP_PX / scale
    frame = {"x": cursor["x"] - side_pt / 2, "y": cursor["y"] - side_pt / 2, "w": side_pt, "h": side_pt}
    canvas = Image.new("RGB", (CROP_PX, CROP_PX), _rgb("#3a3d44"))  # desktop around the window
    left = round((frame["x"] - wf["x"]) * scale)
    top = round((frame["y"] - wf["y"]) * scale)
    canvas.paste(full, (-left, -top))
    d = ImageDraw.Draw(canvas)
    c = CROP_PX // 2
    d.line([c - 10, c, c + 10, c], fill=(230, 30, 30), width=2)
    d.line([c, c - 10, c, c + 10], fill=(230, 30, 30), width=2)
    return encode(canvas, screen.image_format), frame
