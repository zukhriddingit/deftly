import CoreGraphics
import Foundation
@testable import HandiworkKit
import Testing

@Suite("Frustration scoring")
struct FrustrationTests {
    @Test("three Cmd+Z in the window cross the 0.75 halo threshold; fewer do not")
    func undoBurst() {
        var f = FrustrationScorer()
        f.recordUndo(at: 100)
        f.recordUndo(at: 100.4)
        #expect(f.score(at: 100.5) < 0.75)
        f.recordUndo(at: 100.8)
        #expect(f.score(at: 101) >= 0.75)
        #expect(f.score(at: 101) <= 1)
    }

    @Test("hovering 3 distinct containers without clicking is frustration; a click clears it")
    func containerHover() {
        var f = FrustrationScorer()
        f.recordHover(container: "AXMenuBarItem|File", at: 10)
        f.recordHover(container: "AXMenuBarItem|File", at: 10.2)  // same container again: still 1
        #expect(f.signals(at: 10.3).hover == 0)
        f.recordHover(container: "AXMenuBarItem|Edit", at: 10.5)
        #expect(f.score(at: 10.6) < 0.75)
        f.recordHover(container: "AXToolbar|Main", at: 11)
        #expect(f.score(at: 11.1) >= 0.75)
        f.recordClick(at: 11.2)
        #expect(f.score(at: 11.3) == 0)
    }

    @Test("4 app switches within 10 s is ping-pong; spread out they are not")
    func appPingPong() {
        var f = FrustrationScorer()
        for (i, app) in ["a", "b", "a", "b"].enumerated() { f.recordAppSwitch(to: app, at: 50 + Double(i)) }
        #expect(f.score(at: 53.5) >= 0.75)

        var slow = FrustrationScorer()
        for (i, app) in ["a", "b", "a", "b"].enumerated() { slow.recordAppSwitch(to: app, at: 50 + Double(i) * 6) }
        #expect(slow.score(at: 68.1) < 0.75)

        var same = FrustrationScorer()
        for i in 0..<6 { same.recordAppSwitch(to: "a", at: Double(i)) }  // re-activating the same app is not a switch
        #expect(same.score(at: 6) < 0.3)
    }

    @Test("two presses on a disabled control are frustration; one, or enabled controls, are not")
    func blockedPresses() {
        var f = FrustrationScorer()
        f.recordPress(at: 10, x: 100, y: 100, disabled: true)
        #expect(f.score(at: 10.1) < 0.75 && f.signals(at: 10.1).blockedPress == 0.5)
        f.recordPress(at: 11, x: 300, y: 40, disabled: true)
        #expect(f.score(at: 11.1) >= 0.75)

        var enabled = FrustrationScorer()
        enabled.recordPress(at: 10, x: 100, y: 100, disabled: false)
        enabled.recordPress(at: 12, x: 300, y: 40, disabled: false)
        #expect(enabled.signals(at: 12.1).blockedPress == 0 && enabled.score(at: 12.1) == 0)
    }

    @Test("four presses on one spot are frustration; a double or triple click is not, nor presses elsewhere")
    func repeatedPresses() {
        func presses(_ points: [(Double, Double)]) -> FrustrationScorer {
            var f = FrustrationScorer()
            for (i, p) in points.enumerated() { f.recordPress(at: 20 + Double(i) * 0.3, x: p.0, y: p.1, disabled: false) }
            return f
        }
        let spot = (200.0, 150.0)
        #expect(presses([spot, spot]).score(at: 21) < 0.75)          // double-click
        #expect(presses([spot, spot, spot]).score(at: 21) < 0.75)    // triple-click selects a paragraph
        #expect(presses([spot, spot, (203, 154), spot]).score(at: 21.5) >= 0.75)  // within 8 pt
        #expect(presses([spot, spot, (400, 150), spot]).score(at: 21.5) < 0.75)   // a press elsewhere breaks the run
        let f = presses([spot, spot, spot, spot])
        #expect(f.score(at: 27) >= 0.75 && f.score(at: 40) == 0)    // holds, then fades out of the window
    }

    @Test("score decays smoothly back to 0 once the user calms down")
    func decay() {
        var f = FrustrationScorer()
        for i in 0..<4 { f.recordUndo(at: 200 + Double(i) * 0.2) }
        for (i, app) in ["a", "b", "a", "b"].enumerated() { f.recordAppSwitch(to: app, at: 200 + Double(i) * 0.3) }
        let peak = f.score(at: 201)
        #expect(peak >= 0.9)
        let samples = stride(from: 201.0, through: 215, by: 1).map { f.score(at: $0) }
        #expect(zip(samples, samples.dropFirst()).allSatisfy { $0 >= $1 - 1e-9 })
        #expect(f.score(at: 209) < peak && f.score(at: 209) > 0)
        #expect(f.score(at: 213) == 0)
        #expect(f.score(at: 300) == 0)
    }

    @Test("hover container keys come from the nearest menu/toolbar-like ancestor")
    func hoverKeys() {
        let item = AXNode(role: "AXMenuBarItem", title: "File", frame: IPCRect(x: 150, y: 0, w: 38, h: 25))
        #expect(HoverContainer.key(node: AXNode(role: "AXStaticText"), ancestors: [item]) == "AXMenuBarItem|File|150,0")
        #expect(HoverContainer.key(node: AXNode(role: "AXButton"), ancestors: [AXNode(role: "AXWindow")]) == nil)
    }
}

@Suite("AX tree, selectors and hashing")
struct AXTreeTests {
    let tree = FixtureFactory.tree()

    @Test("flat DFS pre-order with idx/parent/depth; window first, then the menu bar")
    func structure() {
        let n = tree.nodes
        #expect(n.map(\.idx) == Array(0..<n.count).map(Optional.some))
        #expect(n[0].role == "AXWindow" && n[0].parent == -1 && n[0].depth == 0)
        let roots = n.filter { $0.parent == -1 }.map(\.role)
        #expect(roots == ["AXWindow", "AXMenuBar"])
        for node in n where node.parent != -1 {
            let p = n[node.parent!]
            #expect(p.idx! < node.idx!)
            #expect(node.depth == p.depth! + 1)
        }
        #expect(!tree.truncated)
    }

    @Test("zero-size and hidden nodes are dropped; children of a zero-size wrapper are kept")
    func filtering() {
        let roles = tree.nodes.map(\.role)
        #expect(!tree.nodes.contains { $0.title == "Hidden" })
        #expect(!tree.nodes.contains { $0.role == "AXGroup" && $0.frame?.w == 0 })
        let web = tree.nodes.first { $0.role == "AXWebArea" }!
        #expect(web.parent == 0 && web.depth == 1)  // re-attached to the window
        #expect(roles.filter { $0 == "AXButton" }.count == 2)
    }

    @Test("web identifiers fall back to AXDOMIdentifier; secure values are never exposed")
    func conversion() {
        #expect(tree.nodes.contains { $0.identifier == "btn-export" })
        let pw = tree.nodes.first { $0.title == "Password" }!
        #expect(pw.value == nil)
        let long = AXNodeConversion.node(from: AXElementSnapshot(role: "AXTextArea", value: String(repeating: "a", count: 500)))
        #expect(long.value?.count == 200)
        #expect(AXNodeConversion.node(from: AXElementSnapshot(role: nil)).role == "AXUnknown")
    }

    @Test("generated Qt Quick identifiers are dropped; other identifiers are kept")
    func qmlIdentifiers() {
        func id(_ s: String) -> String? { AXNodeConversion.node(from: AXElementSnapshot(role: "AXButton", identifier: s)).identifier }
        // Shotcut's add-filter button in two launches: neither identifier reaches the core.
        #expect(id("Button_QMLTYPE_45") == nil && id("Button_QMLTYPE_47") == nil)
        #expect(id("ScrollView_QMLTYPE_53.ToolButton_QMLTYPE_7") == nil)
        #expect(id("QApplication.MainWindow.centralWidget.Player.DockToolBar.TimeSpinBox") == "QApplication.MainWindow.centralWidget.Player.DockToolBar.TimeSpinBox")
        #expect(id("btn-export-2") == "btn-export-2" && id("_NS:42") == "_NS:42")
        // A web page's DOM id still stands in for a missing one.
        let web = AXNodeConversion.node(from: AXElementSnapshot(role: "AXButton", identifier: "Button_QMLTYPE_3", domIdentifier: "go"))
        #expect(web.identifier == "go")
        #expect(AXNodeConversion.stableIdentifier(nil) == nil)
    }

    @Test("a menu item's shortcut is on the wire only when it has a key")
    func menuShortcut() throws {
        // TextEdit's File menu: Save As… (Option-Shift-Cmd-S) shares Duplicate's place.
        let item = AXNodeConversion.node(from: AXElementSnapshot(role: "AXMenuItem", title: "Save As…", menuKey: "S", menuModifiers: 3))
        #expect(item.menuKey == "S" && item.menuModifiers == 3)
        let bare = AXNodeConversion.node(from: AXElementSnapshot(role: "AXMenuItem", title: "Open Recent", menuKey: "", menuModifiers: 0))
        #expect(bare.menuKey == nil && bare.menuModifiers == nil)
        let button = AXNodeConversion.node(from: AXElementSnapshot(role: "AXButton", title: "OK", menuKey: "S", menuModifiers: 0))
        #expect(button.menuKey == nil && button.menuModifiers == nil)
        let json = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(item)) as? [String: Any])
        #expect(json["menu_key"] as? String == "S" && json["menu_modifiers"] as? Int == 3)
        let plain = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(bare)) as? [String: Any])
        #expect(plain["menu_key"] == nil && plain["menu_modifiers"] == nil)
        let export = try #require(tree.nodes.first { $0.title == "Export…" })
        #expect(export.menuKey == "E" && export.menuModifiers == 1)
    }

    @Test("a focused text input's selection is on the wire, and nothing else's")
    func selectedText() throws {
        // fix45-check-1, TextEdit replace word, arm B: a double-click by point selected "marks",
        // not "amber", and the model typed over it, unable to tell from the screenshot.
        func node(_ role: String, subrole: String? = nil, focused: Bool? = true, _ text: String?) -> AXNode {
            AXNodeConversion.node(from: AXElementSnapshot(role: role, subrole: subrole, value: "The amber buoy marks the inlet.",
                                                          focused: focused, selectedText: text))
        }
        #expect(node("AXTextArea", "marks").selectedText == "marks")
        #expect(node("AXTextField", "amber").selectedText == "amber")
        #expect(node("AXComboBox", "amber").selectedText == "amber")
        // full-haiku-47, VS Code: a caret with nothing selected is said so, not left out.
        #expect(node("AXTextArea", "").selectedText == "")
        #expect(node("AXTextArea", focused: false, "marks").selectedText == nil)
        #expect(node("AXTextArea", focused: nil, "marks").selectedText == nil)
        #expect(node("AXStaticText", "marks").selectedText == nil)
        #expect(node("AXTextField", subrole: "AXSecureTextField", "hunter2").selectedText == nil)
        #expect(node("AXTextArea", String(repeating: "a", count: 250)).selectedText?.count == AXNodeConversion.maxValueLength)
        let json = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(node("AXTextArea", "marks"))) as? [String: Any])
        #expect(json["selected_text"] as? String == "marks")
        let schema = try MiniSchema(url: Repo.ipcSchema)
        #expect(schema.errors(json, schema.def("ax_node")) == [])
        let none = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(node("AXTextArea", nil))) as? [String: Any])
        #expect(none["selected_text"] == nil)
        #expect(schema.errors(none, schema.def("ax_node")) == [])
        let caret = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(node("AXTextArea", ""))) as? [String: Any])
        #expect(caret["selected_text"] as? String == "")
        #expect(schema.errors(caret, schema.def("ax_node")) == [])
    }

    /// Finder's icon view as the VM showed it during a rename: two groups share the item's frame,
    /// and the rename field is no child of either.
    private static func finderIconView() -> [AXNode] {
        func rect(_ x: Double, _ y: Double, _ w: Double, _ h: Double) -> IPCRect { IPCRect(x: x, y: y, w: w, h: h) }
        return [
            AXNode(idx: 0, parent: -1, depth: 0, role: "AXWindow", title: "finder_task2", frame: rect(52, 92, 920, 436)),
            AXNode(idx: 1, parent: 0, depth: 1, role: "AXScrollArea", frame: rect(248, 144, 724, 384)),
            AXNode(idx: 2, parent: 1, depth: 2, role: "AXList", subrole: "AXCollectionList", title: "icon view",
                   frame: rect(248, 144, 724, 384)),
            AXNode(idx: 3, parent: 2, depth: 3, role: "AXList", subrole: "AXSectionList", frame: rect(258, 154, 112, 112)),
            AXNode(idx: 4, parent: 3, depth: 4, role: "AXGroup", frame: rect(258, 154, 112, 112)),
            AXNode(idx: 5, parent: 3, depth: 4, role: "AXGroup", frame: rect(282, 158, 64, 64)),
            AXNode(idx: 6, parent: 5, depth: 5, role: "AXImage", title: "draft.txt", frame: rect(282, 158, 64, 64)),
            AXNode(idx: 7, parent: 3, depth: 4, role: "AXGroup", frame: rect(258, 154, 112, 112)),
            AXNode(idx: 8, parent: 0, depth: 1, role: "AXStaticText", value: "1 of 1 selected", frame: rect(511, 534, 188, 16)),
            AXNode(idx: 9, parent: 8, depth: 2, role: "AXSlider", title: "resize icon", frame: rect(876, 534, 82, 16)),
        ]
    }

    private static let renameField = AXNode(role: "AXTextField", value: "draft.txt",
                                            frame: IPCRect(x: 268, y: 224, w: 92, h: 16), selectedText: "draft")

    @Test("the app's focused text input joins the tree when the walk did not reach it")
    func focusedInputAdded() throws {
        // full-haiku-47, Finder rename: the field is the app's focused element, no child of its icon.
        let tree = Self.finderIconView()
        let group = tree[4], section = tree[3]
        // Its nearest ancestor matches two groups (the same frame): the section list is the first
        // ancestor that names one node.
        let out = try #require(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [group, section, tree[2]], to: tree))
        #expect(out.count == tree.count + 1)
        let field = out[8]
        #expect(field.role == "AXTextField" && field.focused == true && field.selectedText == "draft")
        #expect(field.parent == 3 && field.depth == 4 && field.idx == 8)
        // Last child of the section list, in DFS order; the nodes after it are renumbered.
        #expect(out.map(\.idx) == Array(0..<out.count).map { Optional($0) })
        #expect(out[9].role == "AXStaticText" && out[9].parent == 0)
        #expect(out[10].role == "AXSlider" && out[10].parent == 9)
        #expect(Array(out[0..<8]) == Array(tree[0..<8]))
        // Every node's parent comes before it, one level up.
        for n in out where (n.parent ?? -1) >= 0 {
            let p = out[n.parent!]
            #expect(p.idx! < n.idx! && (p.depth ?? 0) + 1 == n.depth)
        }
        // A unique nearest ancestor is the parent; with no ancestor that names one node, the window.
        let picked = try #require(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [tree[5]], to: tree))
        #expect(picked[7].parent == 5 && picked[7].depth == 5 && picked[6].role == "AXImage")
        let root = try #require(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [group], to: tree))
        #expect(root[10].role == "AXTextField" && root[10].parent == 0 && root[10].depth == 1)
        // An ancestor matches only on its frame to the point, among the rest.
        var moved = section
        moved.frame?.x += 2
        let unmatched = try #require(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [moved], to: tree))
        #expect(unmatched.last?.role == "AXTextField" && unmatched.last?.parent == 0)
        var renamed = section
        renamed.title = "other"
        #expect(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [renamed], to: tree)?.last?.parent == 0)
    }

    @Test("a field the walk listed unfocused is marked in place, never listed twice")
    func focusedInputAlreadyListed() throws {
        // Fable review: the walk may list the field itself, unfocused (it does not say AXFocused, or
        // the focus came between the walk and the read of the focused element).
        var tree = Self.finderIconView()
        var unfocused = Self.renameField
        unfocused.idx = 8
        unfocused.parent = 3
        unfocused.depth = 4
        unfocused.selectedText = nil
        tree.insert(unfocused, at: 8)
        for i in tree.indices {
            tree[i].idx = i
            if i > 8, let p = tree[i].parent, p >= 8 { tree[i].parent = p + 1 }
        }
        let out = try #require(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [], to: tree))
        #expect(out.count == tree.count)
        #expect(out[8].focused == true && out[8].selectedText == "draft" && out[8].parent == 3)
        var rest = out
        rest[8] = tree[8]
        #expect(rest == tree)
        // Another field elsewhere (another frame) is not this one.
        var moved = Self.renameField
        moved.frame?.y += 40
        #expect(AXTreeBuilder.addingFocusedInput(moved, ancestors: [], to: tree)?.count == tree.count + 1)
        // Two nodes that are this field: which one has the keys cannot be told.
        var twice = tree
        twice.append(AXNode(idx: tree.count, parent: 0, depth: 1, role: "AXTextField", value: "draft.txt",
                            frame: IPCRect(x: 268, y: 224, w: 92, h: 16)))
        #expect(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [], to: twice) == nil)
    }

    @Test("an added field says so, on the wire and in its selector; a field marked in place does not")
    func focusAddedIsKeptApart() throws {
        // Codex: an added editor in the first of two unnamed groups shifted the index of the
        // second group's learned field; the core keeps added and walked nodes apart by this flag.
        let tree = Self.finderIconView()
        let out = try #require(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [], to: tree))
        let added = try #require(out.last)
        #expect(added.focusAdded == true && out.dropLast().allSatisfy { $0.focusAdded == nil })
        let json = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(added)) as? [String: Any])
        #expect(json["focus_added"] as? Bool == true)
        let schema = try MiniSchema(url: Repo.ipcSchema)
        #expect(schema.errors(json, schema.def("ax_node")) == [])
        let walked = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(tree[1])) as? [String: Any])
        #expect(walked["focus_added"] == nil)
        // Its selector says so too, and is not counted with a walked field's.
        let selector = AXSelectorBuilder.selector(forNodeAt: out.count - 1, in: out)
        #expect(selector.focusAdded == true && selector.index == 0)
        let wire = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(selector)) as? [String: Any])
        #expect(wire["focus_added"] as? Bool == true)
        #expect(schema.errors(wire, schema.def("ax_selector")) == [])
        #expect(try JSONDecoder().decode(AXSelector.self, from: JSONEncoder().encode(selector)) == selector)
        var twin = Self.renameField
        twin.idx = out.count
        twin.parent = 0
        twin.depth = 1
        twin.frame = IPCRect(x: 600, y: 300, w: 92, h: 16)
        let both = out + [twin]
        #expect(AXSelectorBuilder.selector(forNodeAt: both.count - 1, in: both).index == 0)  // not 1
        let plain = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(AXSelectorBuilder.selector(forNodeAt: 1, in: tree))) as? [String: Any])
        #expect(plain["focus_added"] == nil)
        // A field the walk listed and the focus marked in place takes the fresh read, not the flag.
        var stale = Self.renameField
        stale.idx = 8
        stale.parent = 3
        stale.depth = 4
        stale.value = nil
        stale.selectedText = nil
        var listed = tree
        listed.insert(stale, at: 8)
        for i in listed.indices {
            listed[i].idx = i
            if i > 8, let p = listed[i].parent, p >= 8 { listed[i].parent = p + 1 }
        }
        let marked = try #require(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [], to: listed))
        #expect(marked[8].value == "draft.txt" && marked[8].focused == true && marked[8].focusAdded == nil)
        #expect(marked[8].idx == 8 && marked[8].parent == 3 && marked[8].depth == 4)
    }

    @Test("an empty selection is a caret only when the selection range says so too")
    func emptySelectionNeedsTheRange() {
        // Fable review: a toolkit that answers "" with a selection would read as nothing selected.
        #expect(AXNodeConversion.selection(text: "west", rangeLength: 4) == "west")
        #expect(AXNodeConversion.selection(text: "west", rangeLength: nil) == "west")
        #expect(AXNodeConversion.selection(text: "", rangeLength: 0) == "")
        #expect(AXNodeConversion.selection(text: "", rangeLength: 31) == nil)
        #expect(AXNodeConversion.selection(text: "", rangeLength: nil) == nil)
        #expect(AXNodeConversion.selection(text: nil, rangeLength: 0) == nil)
    }

    @Test("nothing is added when the tree lists a focused text input, or the focus is no text input")
    func focusedInputNotAdded() {
        let tree = Self.finderIconView()
        var listed = tree
        listed[8] = AXNode(idx: 8, parent: 0, depth: 1, role: "AXTextField", frame: IPCRect(x: 0, y: 0, w: 9, h: 9), focused: true)
        #expect(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [], to: listed) == nil)
        // A text input listed without focus does not count: Finder's search field is one.
        listed[8].focused = false
        #expect(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [], to: listed) != nil)
        for role in ["AXButton", "AXList", "AXStaticText", "AXWebArea"] {
            var other = Self.renameField
            other.role = role
            #expect(AXTreeBuilder.addingFocusedInput(other, ancestors: [], to: tree) == nil)
        }
        for role in ["AXTextArea", "AXComboBox"] {
            var input = Self.renameField
            input.role = role
            #expect(AXTreeBuilder.addingFocusedInput(input, ancestors: [], to: tree) != nil)
        }
        // No root to hang it from.
        #expect(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [], to: Array(tree.dropFirst())) == nil)
        // A sheet walked as the window is a root like any other.
        var sheet = tree
        sheet[0].role = "AXSheet"
        #expect(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [], to: sheet)?.last?.parent == 0)
        #expect(AXTreeBuilder.addingFocusedInput(Self.renameField, ancestors: [], to: []) == nil)
    }

    @Test("menu bar: top-level items always, items of the open menu only")
    func menuBar() {
        let titles = tree.nodes.compactMap(\.title)
        #expect(titles.contains("File") && titles.contains("Edit") && titles.contains("Apple"))
        #expect(titles.contains("Export…") && titles.contains("New Window"))  // File is open
        #expect(!titles.contains("About This Mac"))  // Apple menu is closed
    }

    @Test("max_nodes and max_depth truncate and say so")
    func truncation() {
        let small = AXTreeBuilder.build(roots: [(FixtureFactory.window, .window)], maxDepth: 12, maxNodes: 3)
        #expect(small.nodes.count == 3 && small.truncated)
        let shallow = AXTreeBuilder.build(roots: [(FixtureFactory.window, .window)], maxDepth: 1, maxNodes: 400)
        #expect(shallow.nodes.map(\.role) == ["AXWindow"] && shallow.truncated)
        let full = AXTreeBuilder.build(roots: [(FixtureFactory.window, .window)], maxDepth: 12, maxNodes: 400)
        #expect(!full.truncated)
    }

    @Test("selector: role/title/identifier, ancestors nearest first, index breaks ties")
    func selector() {
        let i = FixtureFactory.exportButtonIndex
        let s = AXSelectorBuilder.selector(forNodeAt: i, in: tree.nodes)
        #expect(s.role == "AXButton" && s.title == "Export" && s.identifier == "btn-export")
        #expect(s.ancestorRoles == ["AXGroup", "AXWebArea", "AXWindow"])
        #expect(s.ancestorTitles == ["Toolbar", "Settings sandbox", "Settings sandbox"])
        #expect(s.index == 0)

        // Two buttons that differ only by position: index 0 and 1.
        let twins = [
            AXNode(idx: 0, parent: -1, depth: 0, role: "AXWindow", title: "W"),
            AXNode(idx: 1, parent: 0, depth: 1, role: "AXButton", title: "OK", frame: IPCRect(x: 0, y: 0, w: 10, h: 10)),
            AXNode(idx: 2, parent: 0, depth: 1, role: "AXButton", title: "OK", frame: IPCRect(x: 20, y: 0, w: 10, h: 10)),
        ]
        #expect(AXSelectorBuilder.selector(forNodeAt: 1, in: twins).index == 0)
        #expect(AXSelectorBuilder.selector(forNodeAt: 2, in: twins).index == 1)
        // A live element found in the tree gets the tree's index; one not found gets nil.
        let live = AXNode(role: "AXButton", title: "OK", frame: IPCRect(x: 20.4, y: 0, w: 10, h: 10))
        #expect(AXSelectorBuilder.selector(for: live, ancestors: [twins[0]], tree: twins).index == 1)
        #expect(AXSelectorBuilder.selector(for: live, ancestors: [twins[0]], tree: nil).index == nil)
        // Static text is identified by its value.
        let text = tree.nodes.firstIndex { $0.role == "AXStaticText" }!
        #expect(AXSelectorBuilder.selector(forNodeAt: text, in: tree.nodes).value == "3 rows selected")
        // At most 5 ancestors.
        let deep = (0..<9).map { AXNode(idx: $0, parent: $0 - 1, depth: $0, role: "AXGroup", title: "g\($0)") }
        #expect(AXSelectorBuilder.selector(forNodeAt: 8, in: deep).ancestorRoles.count == 5)
        #expect(AXSelectorBuilder.selector(forNodeAt: 8, in: deep).ancestorTitles.first == "g7")
    }

    @Test("tree hash: 16 hex chars, stable, ignores sub-point jitter, sees real changes")
    func hashing() {
        let nodes = tree.nodes
        let h = AXTreeHasher.hash(nodes)
        #expect(h.count == 16 && h.allSatisfy(\.isHexDigit))
        #expect(AXTreeHasher.hash(FixtureFactory.tree().nodes) == h)

        var jitter = nodes
        jitter[1].frame?.x += 0.3
        #expect(AXTreeHasher.hash(jitter) == h)

        var moved = nodes
        moved[1].frame?.x += 2
        #expect(AXTreeHasher.hash(moved) != h)

        var renamed = nodes
        renamed[2].title = "Renamed"
        #expect(AXTreeHasher.hash(renamed) != h)

        var valueOnly = nodes
        valueOnly[3].value = "typed text"  // value is not part of the hash
        #expect(AXTreeHasher.hash(valueOnly) == h)

        // nil and "" are different.
        let a = [AXNode(role: "AXButton", title: nil)]
        let b = [AXNode(role: "AXButton", title: "")]
        #expect(AXTreeHasher.hash(a) != AXTreeHasher.hash(b))
    }

    @Test("web accessibility is requested for third-party apps only")
    func webPolicy() {
        #expect(WebAccessibilityPolicy.shouldEnable(bundleID: "com.google.Chrome"))
        #expect(WebAccessibilityPolicy.shouldEnable(bundleID: "com.tinyspeck.slackmacgap"))
        #expect(!WebAccessibilityPolicy.shouldEnable(bundleID: "com.apple.Safari"))
        #expect(!WebAccessibilityPolicy.shouldEnable(bundleID: ""))
    }
}

@Suite("Watch-Once recorder")
struct RecorderTests {
    final class Counter: @unchecked Sendable {
        var value = 0
    }

    let ids = Counter()

    func ev(_ kind: TapEvent.Kind, at t: TimeInterval, _ p: CGPoint = .zero, key: CGKeyCode = 0, chars: String? = nil,
                     mods: [Modifier] = [], clicks: Int = 1, dy: Double = 0) -> TapEvent {
        ids.value += 1
        return TapEvent(id: ids.value, kind: kind, location: p, keyCode: key, characters: chars, modifiers: mods, clickState: clicks,
                        scrollDY: dy, timestamp: t)
    }

    @Test("consecutive typed characters merge into one type action; backspace edits it")
    func typing() {
        var r = RecorderCore()
        r.start()
        var out: [RecorderCore.Draft] = []
        let first = r.handle(ev(.keyDown, at: 1, key: 0x0F, chars: "r"))
        #expect(first.capture == .focused)
        for (i, c) in "eporx".enumerated() { out += r.handle(ev(.keyDown, at: 1.1 + Double(i) * 0.1, key: 0x00, chars: String(c))).finalized }
        out += r.handle(ev(.keyDown, at: 2, key: 0x33)).finalized  // backspace removes the x
        out += r.handle(ev(.keyDown, at: 2.1, key: 0x11, chars: "t")).finalized
        #expect(out.isEmpty)
        let enter = r.handle(ev(.keyDown, at: 3, key: 0x24, chars: "\r"))
        #expect(enter.capture == .hotkey)
        out += enter.finalized
        #expect(out.count == 2)
        #expect(out[0].actionType == .type && out[0].text == "report" && out[0].seq == 0 && out[0].contextEventID == 1)
        #expect(out[1].actionType == .hotkey && out[1].key == "return" && out[1].seq == 1)
    }

    @Test("a click is held for the double-click interval; a second press makes one double_click")
    func clicks() {
        var r = RecorderCore(doubleClickInterval: 0.5)
        r.start()
        let p = CGPoint(x: -700, y: 300)
        let down = r.handle(ev(.leftDown, at: 10, p))
        #expect(down.finalized.isEmpty && down.capture == .pointer(p))
        #expect(r.flushDue(now: 10.2).isEmpty)
        let dbl = r.handle(ev(.leftDown, at: 10.25, CGPoint(x: -699, y: 301), clicks: 2))
        #expect(dbl.finalized.map(\.actionType) == [.doubleClick])
        #expect(dbl.finalized[0].x == -700)
        // Triple click: ignored rather than adding a stray click.
        #expect(r.handle(ev(.leftDown, at: 10.4, p, clicks: 3)).finalized.isEmpty)
        #expect(r.flushDue(now: 11).isEmpty)

        _ = r.handle(ev(.leftDown, at: 20, CGPoint(x: 5, y: 5)))
        let flushed = r.flushDue(now: 20.6)
        #expect(flushed.map(\.actionType) == [.click] && flushed[0].seq == 1)
    }

    @Test("command shortcuts become hotkeys; Handiwork's own hotkeys and synthetic events are ignored")
    func hotkeys() {
        var r = RecorderCore()
        r.start()
        let save = r.handle(ev(.keyDown, at: 1, key: 0x01, chars: "s", mods: [.cmd, .shift])).finalized
        #expect(save.count == 1 && save[0].actionType == .hotkey && save[0].key == "s" && save[0].modifiers == [.cmd, .shift])
        #expect(r.handle(ev(.keyDown, at: 2, key: KeyCodes.r, chars: "®", mods: [.alt, .shift])).finalized.isEmpty)
        var synthetic = ev(.leftDown, at: 3, CGPoint(x: 1, y: 1))
        synthetic.isSynthetic = true
        #expect(r.handle(synthetic).capture == nil)
        #expect(r.stop().isEmpty)
    }

    @Test("scrolls at one place merge; right click is immediate; stop flushes")
    func scrollAndStop() {
        var r = RecorderCore()
        r.start()
        let p = CGPoint(x: 100, y: 100)
        _ = r.handle(ev(.scroll, at: 1, p, dy: 30))
        _ = r.handle(ev(.scroll, at: 1.1, CGPoint(x: 104, y: 100), dy: 50))
        let right = r.handle(ev(.rightDown, at: 1.2, p)).finalized
        #expect(right.map(\.actionType) == [.scroll, .rightClick])
        #expect(right[0].dy == 80 && right[0].x == 100)
        _ = r.handle(ev(.keyDown, at: 2, key: 0x00, chars: "a"))
        let rest = r.stop()
        #expect(rest.map(\.actionType) == [.type] && rest[0].seq == 2)
        #expect(!r.isRecording)
        #expect(r.handle(ev(.leftDown, at: 3)).finalized.isEmpty)
    }

    @Test("double-tap Option opens the quick prompt; Option chords do not")
    func doubleTapOption() {
        var d = DoubleTapDetector()
        let steps = [d.flagsChanged(modifiers: [.alt], at: 0), d.flagsChanged(modifiers: [], at: 0.1),
                     d.flagsChanged(modifiers: [.alt], at: 0.2), d.flagsChanged(modifiers: [], at: 0.3)]
        #expect(steps == [false, false, false, true])

        var chord = DoubleTapDetector()
        _ = chord.flagsChanged(modifiers: [.alt], at: 0)
        chord.keyDown()  // Option+key
        _ = chord.flagsChanged(modifiers: [], at: 0.1)
        _ = chord.flagsChanged(modifiers: [.alt], at: 0.2)
        let last = chord.flagsChanged(modifiers: [], at: 0.3)
        #expect(!last)
    }
}
