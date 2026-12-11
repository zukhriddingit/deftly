/*
 * Handiwork drift sandbox runtime. No dependencies, no build step.
 *
 * The page fetches its resolved view from /<sandbox>/view.json?drift=... (built in Python from
 * spec.json by drift_sandboxes/model.py), renders it with absolute positioning so element frames
 * equal the spec's frames, and drives a HandiworkModel: a line-by-line port of
 * drift_sandboxes/model.py:SandboxModel. tests/test_js_conformance.py runs both on the same
 * operations and compares state, focus, popup status and beacons.
 *
 * Scale to fit: the stage is a fixed w x h (the spec's viewport) with absolute positions. A browser at
 * a non-100% zoom or in a small window shows fewer CSS pixels than that, and controls below the fold
 * drop out of the accessibility tree. So after sizing #app the runtime scales the stage (and the popup
 * dialog) with CSS zoom to fit the visible viewport, never above 1, and re-applies it on resize. The
 * layout report gives the on-screen boxes after scaling (getBoundingClientRect includes the zoom), the
 * scale, and the stage box, so the harness can check that everything fits.
 *
 * Reports to the sandbox server:
 *   POST /layout  bounding boxes of every visible interactive element (viewport points), on load and
 *                 after every change, plus an estimate of the viewport's origin in screen points.
 *   POST /beacon  the full state whenever a "beacon" action (Save, Create, ...) is clicked.
 */
(function (root) {
  "use strict";

  function fill(text, values) {
    return String(text).replace(/\{(\w+)\}/g, function (m, k) {
      return Object.prototype.hasOwnProperty.call(values, k) ? String(values[k]) : m;
    });
  }
  function clone(o) { return JSON.parse(JSON.stringify(o)); }
  function contains(f, x, y) { return f.x <= x && x <= f.x + f.w && f.y <= y && y <= f.y + f.h; }

  /* Largest zoom <= 1 at which a stage of stageW x stageH fits a viewport of innerW x innerH,
     rounded down to 1/1000 so the scaled stage never overflows by a fraction of a pixel. */
  function fitScale(innerW, innerH, stageW, stageH) {
    var f = Math.min(1, innerW / stageW, innerH / stageH);
    return Math.floor(f * 1000) / 1000;
  }

  var BACKDROP = "__backdrop__";
  var DIALOG = "__dialog__";

  function HandiworkModel(view) {
    this.view = view;
    this.state = clone(view.initial_state);
    this.elements = {};
    for (var i = 0; i < view.elements.length; i++) this.elements[view.elements[i].key] = view.elements[i];
    this.popup = view.popup || null;
    this.popupStatus = "hidden";
    if (this.popup && this.popup.trigger === "on_load") this.popupStatus = "shown";
    this.focus = null;
    this.focusBeforePopup = null;
    this.selectAll = false;
    this.beacons = [];
    this.clicks = 0;
  }

  HandiworkModel.prototype.isVisible = function (item) {
    var w = item.visible_when || {};
    for (var k in w) if (Object.prototype.hasOwnProperty.call(w, k) && this.state[k] !== w[k]) return false;
    return true;
  };
  HandiworkModel.prototype.popupShown = function () { return this.popup !== null && this.popupStatus === "shown"; };
  HandiworkModel.prototype.visibleElements = function () {
    var self = this;
    return this.view.elements.filter(function (e) { return self.isVisible(e); });
  };
  HandiworkModel.prototype.publicState = function () { return clone(this.state); };
  HandiworkModel.prototype.renderText = function (text) { return fill(text, this.state); };

  HandiworkModel.prototype.layout = function () {
    var out = {};
    this.visibleElements().forEach(function (e) { out[e.key] = clone(e.frame); });
    if (this.popupShown()) this.popup.buttons.forEach(function (b) { out[b.key] = clone(b.frame); });
    return out;
  };

  HandiworkModel.prototype.hitTest = function (x, y) {
    if (this.popupShown()) {
      for (var i = 0; i < this.popup.buttons.length; i++) {
        if (contains(this.popup.buttons[i].frame, x, y)) return this.popup.buttons[i].key;
      }
      return contains(this.popup.frame, x, y) ? DIALOG : BACKDROP;
    }
    var vis = this.visibleElements();
    for (var j = vis.length - 1; j >= 0; j--) if (contains(vis[j].frame, x, y)) return vis[j].key;
    return null;
  };

  HandiworkModel.prototype._apply = function (effect) {
    var set = (effect && effect.set) || {};
    for (var k in set) if (Object.prototype.hasOwnProperty.call(set, k)) this.state[k] = clone(set[k]);
    if (effect && effect.beacon) this.beacons.push(this.publicState());
  };

  HandiworkModel.prototype.clickKey = function (key) {
    if (this.popupShown()) {
      for (var i = 0; i < this.popup.buttons.length; i++) {
        var b = this.popup.buttons[i];
        if (b.key === key && b.dismiss) {
          this.popupStatus = "dismissed";
          this.focus = this.focusBeforePopup;
          return true;
        }
      }
      return false;
    }
    var el = this.elements[key];
    if (!el || !this.isVisible(el)) return false;
    this.focus = key;
    this.selectAll = false;
    if (el.kind === "checkbox") this.state[el.bind] = !this.state[el.bind];
    else if (el.kind === "radio") this.state[el.bind] = el.value;
    if (el.kind !== "text") this._apply(el.on_click || {});
    this.clicks += 1;
    if (this.popup && this.popup.trigger === "after_first_click" && this.popupStatus === "hidden") {
      this.focusBeforePopup = this.focus;
      this.focus = null;
      this.popupStatus = "shown";
    }
    return true;
  };

  HandiworkModel.prototype.clickAt = function (x, y) {
    var hit = this.hitTest(x, y);
    if (hit === null || hit === BACKDROP || hit === DIALOG) return null;
    return this.clickKey(hit) ? hit : null;
  };

  HandiworkModel.prototype._focusedText = function () {
    if (this.popupShown() || this.focus === null) return null;
    var el = this.elements[this.focus];
    if (!el || el.kind !== "text" || !this.isVisible(el)) return null;
    return el;
  };

  HandiworkModel.prototype.setText = function (key, value) {
    var el = this.elements[key];
    if (el && el.kind === "text") this.state[el.bind] = value;
  };

  HandiworkModel.prototype.typeText = function (text) {
    var el = this._focusedText();
    if (!el) return false;
    var current = this.selectAll ? "" : String(this.state[el.bind] || "");
    this.selectAll = false;
    this.setText(el.key, current + text);
    return true;
  };

  HandiworkModel.prototype.pressKey = function (key, modifiers) {
    key = String(key || "").toLowerCase();
    var mods = (modifiers || []).slice().sort();
    var only = function (m) { return mods.length === 1 && mods[0] === m; };
    if (this.popupShown()) return false;
    var el = this.focus ? this.elements[this.focus] : null;
    if (el && !this.isVisible(el)) el = null;
    if (el && el.kind === "text") {
      if (key === "a" && only("cmd")) { this.selectAll = true; return true; }
      if (key === "delete" && mods.length === 0) {
        var cur = String(this.state[el.bind] || "");
        this.setText(el.key, this.selectAll ? "" : cur.slice(0, -1));
        this.selectAll = false;
        return true;
      }
    }
    if (el && el.kind !== "text" && (key === "return" || key === "space") && mods.length === 0) {
      return this.clickKey(el.key);
    }
    if (key === "tab" && (mods.length === 0 || only("shift"))) {
      var order = this.visibleElements().map(function (e) { return e.key; });
      if (order.length === 0) return false;
      var back = only("shift");
      var idx = order.indexOf(this.focus);
      var i = idx >= 0 ? idx + (back ? -1 : 1) : (back ? -1 : 0);
      this.focus = order[((i % order.length) + order.length) % order.length];
      this.selectAll = false;
      return true;
    }
    return false;
  };

  // ---------------------------------------------------------------------------------------------
  // DOM rendering (browser only)
  // ---------------------------------------------------------------------------------------------
  function px(n) { return n + "px"; }
  function place(node, frame, parent) {
    var ox = parent ? parent.x : 0;
    var oy = parent ? parent.y : 0;
    node.style.left = px(frame.x - ox);
    node.style.top = px(frame.y - oy);
    node.style.width = px(frame.w);
    node.style.height = px(frame.h);
  }

  function boot(sandbox) {
    var params = new URLSearchParams(root.location.search);
    var drift = params.get("drift") || "none";
    var run = params.get("run") || "";
    var app = document.getElementById("app");

    fetch("/" + sandbox + "/view.json?drift=" + encodeURIComponent(drift))
      .then(function (r) {
        if (!r.ok) return r.text().then(function (t) { throw new Error(t); });
        return r.json();
      })
      .then(function (view) { start(view); })
      .catch(function (err) {
        app.textContent = "Could not load sandbox: " + err.message;
      });

    function start(view) {
      document.title = view.page_title;
      document.documentElement.style.setProperty("--accent", view.accent);
      app.style.width = px(view.viewport.w);
      app.style.height = px(view.viewport.h);
      var model = new HandiworkModel(view);
      var regionFrames = {};
      var regionNodes = {};
      var nodes = { regions: [], texts: [], tables: [], elements: {} };

      view.regions.forEach(function (r) {
        var d = document.createElement("div");
        d.className = "region style-" + r.style;
        if (r.label) { d.setAttribute("role", "group"); d.setAttribute("aria-label", r.label); }
        place(d, r.frame, null);
        app.appendChild(d);
        regionFrames[r.key] = r.frame;
        regionNodes[r.key] = d;
        nodes.regions.push({ item: r, node: d });
      });
      function parentOf(item) {
        return item.region && regionNodes[item.region]
          ? { node: regionNodes[item.region], frame: regionFrames[item.region] }
          : { node: app, frame: null };
      }
      view.texts.forEach(function (t) {
        var d = document.createElement(t.style === "heading" ? "h1" : "div");
        d.className = "text style-" + t.style;
        var p = parentOf(t);
        place(d, t.frame, p.frame);
        p.node.appendChild(d);
        nodes.texts.push({ item: t, node: d });
      });
      view.tables.forEach(function (tb) {
        var table = document.createElement("table");
        table.className = "data-table";
        if (tb.label) table.setAttribute("aria-label", tb.label);
        var head = table.createTHead().insertRow();
        tb.columns.forEach(function (c) { var th = document.createElement("th"); th.textContent = c; head.appendChild(th); });
        var body = table.createTBody();
        tb.rows.forEach(function (row) {
          var tr = body.insertRow();
          row.forEach(function (c) { tr.insertCell().textContent = c; });
        });
        var p = parentOf(tb);
        place(table, tb.frame, p.frame);
        p.node.appendChild(table);
        nodes.tables.push({ item: tb, node: table });
      });
      view.elements.forEach(function (e) {
        var n;
        if (e.kind === "text") {
          n = document.createElement("input");
          n.type = "text";
          n.setAttribute("aria-label", e.label);
          n.autocomplete = "off";
          n.spellcheck = false;
          if (e.placeholder) n.placeholder = e.placeholder;
          n.addEventListener("input", function () { model.setText(e.key, n.value); render(); });
          n.addEventListener("focus", function () { if (!model.popupShown()) model.focus = e.key; });
        } else {
          n = document.createElement("button");
          n.type = "button";
          n.textContent = e.label;
          if (e.kind === "checkbox" || e.kind === "radio") n.setAttribute("role", e.kind);
          n.addEventListener("focus", function () { if (!model.popupShown()) model.focus = e.key; });
        }
        n.id = e.dom_id;
        n.className = "control kind-" + e.kind;
        n.setAttribute("data-key", e.key);
        n.addEventListener("click", function () { model.clickKey(e.key); render(); });
        var p = parentOf(e);
        place(n, e.frame, p.frame);
        p.node.appendChild(n);
        nodes.elements[e.key] = n;
      });

      var dialog = null;
      if (view.popup) {
        var pp = view.popup;
        dialog = document.createElement("dialog");
        dialog.id = pp.dom_id;
        dialog.className = "popup";
        dialog.setAttribute("autofocus", "");
        dialog.setAttribute("aria-labelledby", pp.dom_id + "-title");
        place(dialog, pp.frame, null);
        var h = document.createElement("h2");
        h.id = pp.dom_id + "-title";
        h.textContent = pp.title;
        var body = document.createElement("p");
        body.textContent = pp.body;
        dialog.appendChild(h);
        dialog.appendChild(body);
        pp.buttons.forEach(function (b) {
          var btn = document.createElement("button");
          btn.type = "button";
          btn.id = b.dom_id;
          btn.className = "control kind-button popup-button";
          btn.textContent = b.label;
          btn.setAttribute("data-key", b.key);
          place(btn, b.frame, pp.frame);
          btn.addEventListener("click", function () { model.clickKey(b.key); render(); });
          dialog.appendChild(btn);
          nodes.elements[b.key] = btn;
        });
        // Escape must not dismiss the dialog: the flow is blocked until a button is clicked.
        dialog.addEventListener("cancel", function (ev) { ev.preventDefault(); });
        document.body.appendChild(dialog);
      }

      var beaconsSent = 0;
      var initialState = model.publicState();
      var layoutTimer = null;

      function post(path, payload) {
        return fetch(path, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
          keepalive: true,
        }).catch(function () { /* the runner notices a missing beacon */ });
      }

      function sendLayout() {
        layoutTimer = null;
        var elements = {};
        Object.keys(nodes.elements).forEach(function (key) {
          var n = nodes.elements[key];
          if (n.offsetParent === null && !(dialog && dialog.open && dialog.contains(n))) return;
          var r = n.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) return;
          elements[key] = { x: r.left, y: r.top, w: r.width, h: r.height };
        });
        post("/layout", {
          run: run,
          sandbox: view.sandbox,
          drift: view.drift,
          source: "page",
          ready: true,
          initial_state: initialState,
          viewport: { w: root.innerWidth, h: root.innerHeight },
          // Screen position of the viewport's top-left corner, in points. Chrome on macOS reports
          // screenX/screenY in global top-left points; the browser chrome sits above the viewport.
          viewport_origin: {
            x: root.screenX + (root.outerWidth - root.innerWidth) / 2,
            y: root.screenY + (root.outerHeight - root.innerHeight),
          },
          device_pixel_ratio: root.devicePixelRatio,
          scale: scale,
          stage: (function () {
            var r = app.getBoundingClientRect();
            return { x: r.left, y: r.top, w: r.width, h: r.height };
          })(),
          elements: elements,
        });
      }

      function render() {
        nodes.regions.forEach(function (r) { r.node.hidden = !model.isVisible(r.item); });
        nodes.texts.forEach(function (t) {
          t.node.hidden = !model.isVisible(t.item);
          t.node.textContent = model.renderText(t.item.text);
          if (t.item.selected) {
            // An editor shows its selection and the formatting applied to it.
            t.node.classList.add("selected");
            t.node.style.fontWeight = model.state.bold ? "700" : "";
            t.node.style.fontStyle = model.state.italic ? "italic" : "";
            t.node.style.textDecoration = model.state.underline ? "underline" : "";
          }
        });
        nodes.tables.forEach(function (t) { t.node.hidden = !model.isVisible(t.item); });
        view.elements.forEach(function (e) {
          var n = nodes.elements[e.key];
          n.hidden = !model.isVisible(e);
          if (e.kind === "checkbox") n.setAttribute("aria-checked", model.state[e.bind] ? "true" : "false");
          if (e.kind === "radio") n.setAttribute("aria-checked", model.state[e.bind] === e.value ? "true" : "false");
          if (e.kind === "text") {
            var want = String(model.state[e.bind] == null ? "" : model.state[e.bind]);
            if (n.value !== want) n.value = want;
          }
        });
        if (dialog) {
          if (model.popupShown() && !dialog.open) dialog.showModal();
          if (!model.popupShown() && dialog.open) dialog.close();
        }
        while (beaconsSent < model.beacons.length) {
          post("/beacon", { run: run, sandbox: view.sandbox, drift: view.drift, source: "page",
                            seq: beaconsSent, state: model.beacons[beaconsSent] });
          beaconsSent += 1;
        }
        if (layoutTimer === null) layoutTimer = setTimeout(sendLayout, 30);
      }

      // The runner issues a fresh challenge after the last step has returned. Sample the
      // current fields then, even if they have changed since the submitted artifact was created.
      root.reportFinalSnapshot(run, function () {
        return {sandbox: view.sandbox, drift: view.drift, seq: beaconsSent,
                submitted: model.beacons.length > 0, state: model.publicState()};
      });
      var scale = 1;
      function fit() {
        scale = fitScale(root.innerWidth, root.innerHeight, view.viewport.w, view.viewport.h);
        app.style.zoom = String(scale);
        if (dialog) dialog.style.zoom = String(scale); // the dialog sits outside #app, so scale it too
      }

      root.__handiwork = { model: model, view: view, render: render, fit: fit };
      fit();
      render();
      root.addEventListener("resize", function () {
        fit();
        if (layoutTimer === null) layoutTimer = setTimeout(sendLayout, 60);
      });
    }
  }

  var api = { HandiworkModel: HandiworkModel, fill: fill, boot: boot, fitScale: fitScale, BACKDROP: BACKDROP, DIALOG: DIALOG };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.HandiworkSandbox = api;
})(typeof window !== "undefined" ? window : globalThis);
