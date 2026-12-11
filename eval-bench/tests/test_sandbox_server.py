"""Sandbox server: pages, views, beacon -> state, layout merge, error handling."""

from __future__ import annotations

import httpx
import pytest

from drift_sandboxes.model import DRIFT_TYPES, SANDBOX_NAMES, drifted_id, load_spec


def test_health_and_index(sandbox_server):
    r = httpx.get(f"{sandbox_server.base_url}/health")
    assert r.status_code == 200 and r.json()["sandboxes"] == list(SANDBOX_NAMES)
    assert "exporter" in httpx.get(f"{sandbox_server.base_url}/").text


@pytest.mark.parametrize("name", SANDBOX_NAMES)
def test_every_page_and_view_is_served_under_every_drift(sandbox_server, name):
    base = sandbox_server.base_url
    for drift in (*DRIFT_TYPES, "1"):
        page = httpx.get(f"{base}/{name}/", params={"drift": drift, "run": "r"})
        assert page.status_code == 200
        assert "/static/sandbox.js" in page.text and f'HandiworkSandbox.boot("{name}")' in page.text
        view = httpx.get(f"{base}/{name}/view.json", params={"drift": drift}).json()
        assert view["sandbox"] == name
        assert view["drift"] == ("combined" if drift == "1" else drift)
    assert httpx.get(f"{base}/{name}/spec.json").json()["name"] == name
    # no CDN, no build step: the page references only local files
    assert "http" not in httpx.get(f"{base}/{name}/").text.replace("http-equiv", "")


def test_static_runtime_and_aux_pages(sandbox_server):
    base = sandbox_server.base_url
    js = httpx.get(f"{base}/static/sandbox.js")
    assert js.status_code == 200 and "HandiworkModel" in js.text
    assert "javascript" in js.headers["content-type"]
    assert httpx.get(f"{base}/static/sandbox.css").status_code == 200
    assert "handiworkProbe" in httpx.get(f"{base}/aux/probe/?run=x").text
    assert "<canvas" in httpx.get(f"{base}/aux/canvas/?run=x").text
    assert httpx.get(f"{base}/aux/probe", follow_redirects=False).status_code == 301


def test_bad_drift_and_unknown_paths(sandbox_server):
    base = sandbox_server.base_url
    assert httpx.get(f"{base}/exporter/view.json", params={"drift": "sideways"}).status_code == 400
    assert httpx.get(f"{base}/exporter/", params={"drift": "sideways"}).status_code == 400
    assert httpx.get(f"{base}/nope/").status_code == 404
    assert httpx.get(f"{base}/static/../model.py").status_code == 404


def test_renamed_id_view_changes_dom_ids(sandbox_server):
    view = httpx.get(f"{sandbox_server.base_url}/exporter/view.json", params={"drift": "renamed_id"}).json()
    el = next(e for e in view["elements"] if e["key"] == "btn-export")
    assert el["dom_id"] == drifted_id("exporter", "btn-export") != "btn-export"
    assert el["label"] == load_spec("exporter")["elements"][2]["renamed_label"]


def test_beacon_then_state(sandbox_server):
    base = sandbox_server.base_url
    assert httpx.get(f"{base}/state", params={"run": "r1"}).status_code == 404
    body = {"run": "r1", "sandbox": "exporter", "drift": "none", "state": {"format": "csv", "exported": True}}
    r = httpx.post(f"{base}/beacon", json=body)
    assert r.status_code == 200 and r.json()["beacons"] == 1
    httpx.post(f"{base}/beacon", json={**body, "state": {"format": "json", "exported": True}})
    st = httpx.get(f"{base}/state", params={"run": "r1"}).json()
    assert st["found"] and st["beacons"] == 2 and st["state"]["format"] == "json"  # latest wins
    assert [h["state"]["format"] for h in st["history"]] == ["csv", "json"]
    assert httpx.get(f"{base}/state", params={"run": "other"}).status_code == 404


def test_beacon_rejects_bad_bodies(sandbox_server):
    base = sandbox_server.base_url
    assert httpx.post(f"{base}/beacon", json={"state": {}}).status_code == 400
    assert httpx.post(f"{base}/beacon", json={"run": "r", "state": "done"}).status_code == 400
    assert (
        httpx.post(
            f"{base}/beacon", content=b"not json", headers={"Content-Type": "application/json"}
        ).status_code
        == 400
    )


def test_layout_merges_elements_per_run(sandbox_server):
    base = sandbox_server.base_url
    first = {
        "run": "r2",
        "viewport_origin": {"x": 100, "y": 180},
        "viewport": {"w": 1200, "h": 800},
        "elements": {"btn-export": {"x": 264, "y": 84, "w": 96, "h": 36}},
    }
    assert httpx.post(f"{base}/layout", json=first).status_code == 200
    second = {"run": "r2", "elements": {"btn-save": {"x": 920, "y": 184, "w": 110, "h": 36}}}
    httpx.post(f"{base}/layout", json=second)
    lay = httpx.get(f"{base}/layout", params={"run": "r2"}).json()
    assert set(lay["elements"]) == {"btn-export", "btn-save"} and lay["viewport_origin"] == {
        "x": 100,
        "y": 180,
    }
    assert httpx.post(f"{base}/layout", json={"run": "r3", "elements": {"a": {"x": 1}}}).status_code == 400
    assert httpx.get(f"{base}/layout", params={"run": "nope"}).status_code == 404


def test_fresh_run_identity_and_final_snapshot(sandbox_server):
    # httpx.post uses the fixture's in-memory server when loopback is unavailable.
    base = sandbox_server.base_url
    body = dict(run="fresh", source="sim", drift="popup", sandbox="exporter")
    assert httpx.post(base + "/register", json=body).status_code == 200
    assert httpx.post(base + "/register", json=body).status_code == 409
    first = body | dict(seq=0, state={"exported": True})
    assert httpx.post(base + "/beacon", json=first | {"source": "page"}).status_code == 409
    assert httpx.post(base + "/beacon", json=first).status_code == 200
    assert httpx.post(base + "/beacon", json=first).status_code == 409
    httpx.post(base + "/challenge", json={"run": "fresh", "challenge": "after-last-step"})
    assert httpx.post(base + "/beacon", json=first | {"seq": 1}).status_code == 409
    final = first | dict(seq=2, challenge="after-last-step", state={"exported": False})
    assert httpx.post(base + "/beacon", json=final).status_code == 200
    assert httpx.get(base + "/state", params={"run": "fresh"}).json()["state"] == {"exported": False}
