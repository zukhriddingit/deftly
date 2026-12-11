"""Sandbox fidelity fixes from full-haiku-39."""

from __future__ import annotations

import pytest

from drift_sandboxes.model import DRIFT_TYPES, SANDBOX_NAMES, load_spec, resolve_view


@pytest.mark.parametrize("drift", DRIFT_TYPES)
def test_the_editor_shows_the_selected_text_the_prompt_names(drift):
    # run-20261127-01f625f7a5 (arm B, renamed_id): "Make the selected text bold", but no text looked
    # selected and Bold changed nothing on screen, so Haiku kept selecting words until MAX_STEPS.
    spec = load_spec("toolbar_editor")
    assert "selected text" in spec["prompt"]
    view = resolve_view(spec, drift)
    selected = [t["key"] for t in view["texts"] if t["selected"]]
    assert selected == ["para1"]


@pytest.mark.parametrize("name", SANDBOX_NAMES)
def test_no_other_sandbox_selects_text(name):
    view = resolve_view(load_spec(name), "none")
    assert all(t["selected"] is (name == "toolbar_editor" and t["key"] == "para1") for t in view["texts"])


def test_the_simulated_window_shows_the_selection_and_bold():
    # Codex, sixth review: the browser page showed the fix but the simulated daemon's picture did not.
    from drift_sandboxes.model import SandboxModel
    from sim.render import SimScreen, render_window

    view = resolve_view(load_spec("toolbar_editor"), "none")
    para = next(t for t in view["texts"] if t["key"] == "para1")
    model, screen = SandboxModel(view), SimScreen()

    def paragraph():
        image = render_window(model, screen, "u", 1.0)
        f = para["frame"]
        top = f["y"] + screen.toolbar_h
        return image.crop((f["x"], top, f["x"] + 600, top + f["h"]))

    plain = paragraph()
    assert (0xB3, 0xD7, 0xFF) in {c for _, c in plain.getcolors(1 << 16)}  # the selection highlight
    model.state["bold"] = True
    assert paragraph().tobytes() != plain.tobytes()
    model.state["bold"] = False
    assert paragraph().tobytes() == plain.tobytes()


def test_simulated_italic_slants_the_glyphs_instead_of_moving_the_line():
    # Codex, seventh review: the first version shifted the whole line right.
    from PIL import ImageChops

    from drift_sandboxes.model import SandboxModel
    from sim.render import SimScreen, render_window

    view = resolve_view(load_spec("toolbar_editor"), "none")
    para = next(t for t in view["texts"] if t["key"] == "para1")
    model, screen = SandboxModel(view), SimScreen()

    def ink():
        f = para["frame"]
        top = f["y"] + screen.toolbar_h
        crop = render_window(model, screen, "u", 2.0).crop(
            (f["x"] * 2, top * 2, (f["x"] + 600) * 2, (top + f["h"]) * 2)
        )
        # Dark glyph pixels only (the highlight and the page are light).
        return crop.convert("L").point(lambda v: 255 if v < 100 else 0)

    plain = ink()
    model.state["italic"] = True
    slanted = ink()
    assert ImageChops.difference(plain, slanted).getbbox() is not None
    # A slant moves the top of the glyphs more than their bottom; a moved line moves both alike.
    _, top, _, bottom = plain.getbbox()
    band = (bottom - top) // 4

    def left(image, y0, y1):
        return image.crop((0, y0, image.width, y1)).getbbox()[0]

    top_shift = left(slanted, top, top + band) - left(plain, top, top + band)
    bottom_shift = left(slanted, bottom - band, bottom) - left(plain, bottom - band, bottom)
    assert top_shift - bottom_shift >= 2 and abs(bottom_shift) <= 3
    model.state.update(italic=False, underline=True)
    assert ImageChops.difference(plain, ink()).getbbox() is not None
