"""Drift sandbox server on 127.0.0.1:18431 (stdlib only).

    uv run python drift_sandboxes/server.py [--port 18431]

Routes
  GET  /                              index of sandboxes and drift links
  GET  /health                        {"ok": true, "sandboxes": [...]}
  GET  /<sandbox>/?drift=D&run=R      the app page
                                      (D: none|moved|renamed|renamed_id|popup|combined; 1 = combined)
  GET  /<sandbox>/spec.json           the raw spec
  GET  /<sandbox>/view.json?drift=D   the spec with drift D applied (what the page renders)
  GET  /aux/<page>/                   auxiliary real-mode pages (probe, canvas)
  GET  /static/<file>                 shared runtime (sandbox.js, sandbox.css)
  POST /beacon   {run, state, sandbox?, drift?, seq?, source?}   record the page's state for a run
  GET  /state?run=R                   latest beacon for R, 404 {"found": false} if none
  POST /layout   {run, elements: {key: rect}, viewport_origin?, viewport?, ...}   merge ground-truth boxes
  GET  /layout?run=R                  merged layout for R, 404 if none

Everything is kept in memory; restart the server to forget all runs.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from drift_sandboxes.model import (  # noqa: E402
    DRIFT_TYPES,
    SANDBOX_NAMES,
    SANDBOX_ROOT,
    check_spec,
    load_spec,
    normalize_drift,
    resolve_view,
)

AUX_PAGES = ("probe", "canvas")
MAX_BODY = 2_000_000


class RunStore:
    """Thread-safe per-run storage of beacons and layouts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.beacons: dict[str, dict[str, Any]] = {}
        self.registered: dict[str, dict] = {}
        self.layouts: dict[str, dict[str, Any]] = {}

    def register(self, body):
        with self._lock:
            run = body["run"]
            if run in self.registered or run in self.layouts or run in self.beacons:
                raise ValueError("run already used")
            self.registered[run] = {k: body[k] for k in ("source", "drift", "sandbox")}

    def challenge(self, run, token=None):
        with self._lock:
            registration = self.registered.get(run)
            if registration is None:
                return None
            if token:
                registration["challenge"] = token
            return registration.get("challenge")

    def _check_identity(self, body):
        expected = self.registered.get(body["run"])
        if expected and any(expected[k] != body.get(k) for k in ("source", "drift", "sandbox")):
            raise ValueError("run source, sandbox or drift mismatch")
        return expected

    def add_beacon(self, body: dict) -> dict:
        run = body["run"]
        now = int(time.time() * 1000)
        with self._lock:
            expected = self._check_identity(body)
            seq = body.get("seq")
            if expected:
                if type(seq) is not int or seq <= self.beacons.get(run, {}).get("seq", -1):
                    raise ValueError("stale beacon sequence")
                if body.get("challenge") != expected.get("challenge"):
                    raise ValueError("stale final snapshot")
            rec = self.beacons.setdefault(run, {"run": run, "found": True, "beacons": 0, "history": []})
            rec["beacons"] += 1
            rec["state"] = body["state"]
            rec["sandbox"] = body.get("sandbox")
            rec["drift"] = body.get("drift")
            rec["source"] = body.get("source")
            rec["ts"] = now
            rec.update(seq=seq, challenge=body.get("challenge"), submitted=body.get("submitted"))
            rec["history"].append(
                {k: rec[k] for k in ("ts", "state", "seq", "source", "drift", "challenge", "submitted")}
            )
            return json.loads(json.dumps(rec))

    def get_beacon(self, run: str) -> dict | None:
        with self._lock:
            rec = self.beacons.get(run)
            return json.loads(json.dumps(rec)) if rec else None

    def merge_layout(self, body: dict) -> dict:
        run = body["run"]
        with self._lock:
            self._check_identity(body)
            rec = self.layouts.setdefault(run, {"run": run, "found": True, "elements": {}, "posts": 0})
            rec["posts"] += 1
            for key in (
                "sandbox",
                "drift",
                "source",
                "viewport",
                "viewport_origin",
                "device_pixel_ratio",
                "ready",
                "initial_state",
                "scale",  # the page's zoom-to-fit factor (harness/preflight.py, runner geometry notes)
                "stage",  # the scaled stage box, so preflight can see an overflowing stage
            ):
                if key in body:
                    rec[key] = body[key]
            rec["elements"].update(body.get("elements") or {})
            rec["ts"] = int(time.time() * 1000)
            return json.loads(json.dumps(rec))

    def get_layout(self, run: str) -> dict | None:
        with self._lock:
            rec = self.layouts.get(run)
            return json.loads(json.dumps(rec)) if rec else None


def _valid_rect(r: Any) -> bool:
    return isinstance(r, dict) and all(isinstance(r.get(k), int | float) for k in ("x", "y", "w", "h"))


class Handler(BaseHTTPRequestHandler):
    server_version = "HandiworkSandbox/1.0"
    store: RunStore
    root: Path

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - signature from the base class
        if getattr(self.server, "verbose", False):
            super().log_message(format, *args)

    # ----- helpers --------------------------------------------------------------------------
    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj: Any) -> None:
        self._send(status, json.dumps(obj).encode(), "application/json")

    def _file(self, path: Path) -> None:
        if not path.is_file():
            self._json(404, {"error": "not found"})
            return
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, path.read_bytes(), ctype)

    def _body(self) -> dict | None:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            self._json(400, {"error": "missing or oversized body"})
            return None
        try:
            body = json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            self._json(400, {"error": "body is not JSON"})
            return None
        if not isinstance(body, dict) or not isinstance(body.get("run"), str) or not body["run"]:
            self._json(400, {"error": "body needs a non-empty string 'run'"})
            return None
        return body

    # ----- routes ---------------------------------------------------------------------------
    def do_HEAD(self) -> None:  # noqa: N802 - stdlib naming
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = [p for p in url.path.split("/") if p]

        if not parts:
            self._send(200, self._index().encode(), "text/html; charset=utf-8")
            return
        if parts == ["health"]:
            self._json(200, {"ok": True, "sandboxes": list(SANDBOX_NAMES), "aux": list(AUX_PAGES)})
            return
        if parts == ["challenge"]:
            self._json(200, {"challenge": self.store.challenge(q.get("run", ""))})
            return
        if parts == ["state"]:
            rec = self.store.get_beacon(q.get("run", ""))
            self._json(200, rec) if rec else self._json(404, {"run": q.get("run"), "found": False})
            return
        if parts == ["layout"]:
            rec = self.store.get_layout(q.get("run", ""))
            self._json(200, rec) if rec else self._json(404, {"run": q.get("run"), "found": False})
            return
        if parts[0] == "static" and len(parts) == 2:
            self._file(self.root / "static" / Path(parts[1]).name)
            return
        if parts[0] == "aux" and len(parts) >= 2 and parts[1] in AUX_PAGES:
            if len(parts) == 2 and not url.path.endswith("/"):
                self._redirect(url.path + "/" + (f"?{url.query}" if url.query else ""))
                return
            self._file(self.root / "aux_pages" / parts[1] / "index.html")
            return
        if parts[0] in SANDBOX_NAMES:
            name = parts[0]
            if len(parts) == 1:
                if not url.path.endswith("/"):
                    self._redirect(f"/{name}/" + (f"?{url.query}" if url.query else ""))
                    return
                try:
                    normalize_drift(q.get("drift"))
                except ValueError as e:
                    self._json(400, {"error": str(e)})
                    return
                self._file(self.root / name / "index.html")
                return
            if parts[1:] == ["spec.json"]:
                self._file(self.root / name / "spec.json")
                return
            if parts[1:] == ["view.json"]:
                try:
                    view = resolve_view(load_spec(name, self.root), q.get("drift"))
                except ValueError as e:
                    self._json(400, {"error": str(e)})
                    return
                self._json(200, view)
                return
            if parts[1:] == ["index.html"]:
                self._file(self.root / name / "index.html")
                return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        try:
            self._post()
        except (KeyError, ValueError) as exc:
            self._json(409, {"error": str(exc)})

    def _post(self):
        path = urlsplit(self.path).path.rstrip("/")
        if path in ("/register", "/challenge"):
            body = self._body()
            if body is not None:
                if path == "/register":
                    self.store.register(body)
                elif self.store.challenge(body["run"], body["challenge"]) is None:
                    raise ValueError("unregistered run")
                self._json(200, {"ok": True})
            return
        if path == "/beacon":
            body = self._body()
            if body is None:
                return
            if not isinstance(body.get("state"), dict):
                self._json(400, {"error": "beacon needs an object 'state'"})
                return
            self._json(200, {"ok": True, "beacons": self.store.add_beacon(body)["beacons"]})
            return
        if path == "/layout":
            body = self._body()
            if body is None:
                return
            els = body.get("elements") or {}
            if not isinstance(els, dict) or not all(_valid_rect(r) for r in els.values()):
                self._json(400, {"error": "layout needs 'elements': {key: {x, y, w, h}}"})
                return
            origin = body.get("viewport_origin")
            if origin is not None and not (
                isinstance(origin, dict) and all(isinstance(origin.get(k), int | float) for k in ("x", "y"))
            ):
                self._json(400, {"error": "viewport_origin must be {x, y}"})
                return
            rec = self.store.merge_layout(body)
            self._json(200, {"ok": True, "elements": len(rec["elements"])})
            return
        self._json(404, {"error": "not found"})

    def _redirect(self, location: str) -> None:
        self.send_response(HTTPStatus.MOVED_PERMANENTLY)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _index(self) -> str:
        rows = []
        for name in SANDBOX_NAMES:
            links = " ".join(
                f'<a href="/{name}/?drift={d}&run=manual-{name}-{d}">{d}</a>' for d in DRIFT_TYPES
            )
            rows.append(f"<li><strong>{name}</strong>: {links}</li>")
        aux = " ".join(f'<a href="/aux/{p}/?run=manual-{p}">{p}</a>' for p in AUX_PAGES)
        return (
            "<!doctype html><meta charset=utf-8><title>Handiwork drift sandboxes</title>"
            "<body style='font-family:sans-serif;padding:32px'><h1>Handiwork drift sandboxes</h1>"
            f"<ul>{''.join(rows)}</ul><p>Auxiliary pages: {aux}</p></body>"
        )


class SandboxServer:
    """The sandbox HTTP server, runnable in a background thread (tests, runner) or in the foreground."""

    def __init__(
        self, host: str = "127.0.0.1", port: int = 18431, root: Path = SANDBOX_ROOT, verbose: bool = False
    ):
        for name in SANDBOX_NAMES:
            issues = check_spec(load_spec(name, root))
            if issues:
                raise ValueError(f"sandbox {name} spec is invalid: {issues}")
        self.store = RunStore()
        handler = type("BoundHandler", (Handler,), {"store": self.store, "root": root})
        ThreadingHTTPServer.allow_reuse_address = True
        self.httpd = ThreadingHTTPServer((host, port), handler)
        self.httpd.daemon_threads = True
        self.httpd.verbose = verbose  # type: ignore[attr-defined]
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self.httpd.server_address[1]

    @property
    def base_url(self) -> str:
        return f"http://{self.httpd.server_address[0]}:{self.port}"

    def start(self) -> SandboxServer:
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="sandbox-server", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        if self._thread:
            self._thread.join(timeout=5)

    def __enter__(self) -> SandboxServer:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18431)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    srv = SandboxServer(args.host, args.port, verbose=args.verbose)
    print(f"drift sandboxes on {srv.base_url}/ (Ctrl-C to stop)")
    try:
        srv.httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
