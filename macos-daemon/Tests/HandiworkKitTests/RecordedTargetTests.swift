import CoreGraphics
import Foundation
@testable import HandiworkKit
import Testing

/// Found on a real Chrome page in a VM: a recorded click on the Export button was reported as the
/// text inside it, and a click inside the JSON radio's frame as the group around it.
@Suite("Recorded click targets")
struct RecordedTargetTests {
    static func node(_ idx: Int, _ parent: Int, _ role: String, title: String? = nil, description: String? = nil,
                     value: String? = nil, _ x: Double, _ y: Double, _ w: Double, _ h: Double) -> AXNode {
        AXNode(idx: idx, parent: parent, depth: nil, role: role, title: title, description: description,
               value: value, frame: IPCRect(x: x, y: y, w: w, h: h))
    }

    /// Window > web area > toolbar (Export button with its text) and an options group with two radios.
    static let page: [AXNode] = [
        node(0, -1, "AXWindow", title: "Exporter sandbox", 0, 30, 1024, 680),
        node(1, 0, "AXWebArea", title: "Exporter sandbox", 0, 110, 1024, 600),
        node(2, 1, "AXGroup", description: "Toolbar", 24, 175, 840, 40),
        node(3, 2, "AXButton", title: "Export", 192, 180, 80, 27),
        node(4, 3, "AXStaticText", value: "Export", 210, 186, 44, 14),
        node(5, 1, "AXGroup", title: "Export options", description: "Export options", 24, 225, 840, 70),
        node(6, 5, "AXRadioButton", title: "CSV", value: "0", 162, 254, 112, 27),
        node(7, 5, "AXRadioButton", title: "JSON", value: "0", 282, 254, 112, 27),
        node(8, 5, "AXTextField", title: "File name", 446, 254, 223, 27),
    ]

    static func hit(_ i: Int, in tree: [AXNode] = page) -> AXHit {
        AXHit(node: tree[i], ancestors: AXTreeBuilder.ancestors(of: i, in: tree), pid: 1)
    }

    @Test("text inside a button is recorded as the button, with the button's ancestors")
    func textInButton() {
        let target = RecordedTarget.refine(Self.hit(4), at: CGPoint(x: 232, y: 193), tree: nil)
        #expect(target.node.role == "AXButton" && target.node.title == "Export")
        #expect(target.ancestors.map(\.role) == ["AXGroup", "AXWebArea", "AXWindow"])
    }

    @Test("text in a plain group inside a button is recorded as the button")
    func textInSpanInButton() {
        var tree = Self.page
        tree[4].parent = 9
        tree.append(Self.node(9, 3, "AXGroup", 205, 184, 60, 18))
        let hit = AXHit(node: tree[4], ancestors: AXTreeBuilder.ancestors(of: 4, in: tree), pid: 1)
        let target = RecordedTarget.refine(hit, at: CGPoint(x: 232, y: 193), tree: tree)
        #expect(target.node.title == "Export")
    }

    @Test("a group whose own radio holds the point is recorded as that radio, with an indexed selector")
    func groupAroundRadio() {
        let target = RecordedTarget.refine(Self.hit(5), at: CGPoint(x: 336, y: 267), tree: Self.page)
        #expect(target.node.role == "AXRadioButton" && target.node.title == "JSON")
        #expect(target.ancestors.first?.title == "Export options")
        let selector = AXSelectorBuilder.selector(for: target.node, ancestors: target.ancestors, tree: Self.page)
        #expect(selector.role == "AXRadioButton" && selector.title == "JSON" && selector.index == 0)
    }

    @Test("a click in a text field's area stays as reported: the caret's place matters")
    func textFieldIsNotATarget() {
        let target = RecordedTarget.refine(Self.hit(5), at: CGPoint(x: 500, y: 267), tree: Self.page)
        #expect(target.node.role == "AXGroup")
    }

    @Test("outside web content a group is kept: native hit-testing already returns the control")
    func nativeGroupKept() {
        var tree = Self.page
        tree[1].role = "AXScrollArea"
        let target = RecordedTarget.refine(Self.hit(5, in: tree), at: CGPoint(x: 336, y: 267), tree: tree)
        #expect(target.node.role == "AXGroup")
    }

    @Test("a control that is not under the reported element is never taken (an overlay's backdrop)")
    func onlyDescendants() {
        var tree = Self.page
        tree.append(Self.node(9, 1, "AXGroup", description: "Backdrop", 0, 110, 1024, 600))
        let hit = AXHit(node: tree[9], ancestors: AXTreeBuilder.ancestors(of: 9, in: tree), pid: 1)
        let target = RecordedTarget.refine(hit, at: CGPoint(x: 336, y: 267), tree: tree)
        #expect(target.node.description == "Backdrop")
    }

    @Test("a reported control, and a part with no control above it, stay as reported")
    func keptAsReported() {
        #expect(RecordedTarget.refine(Self.hit(6), at: CGPoint(x: 336, y: 267), tree: Self.page).node.title == "CSV")
        var tree = Self.page
        tree[4].parent = 2  // text directly in the toolbar group
        let hit = AXHit(node: tree[4], ancestors: AXTreeBuilder.ancestors(of: 4, in: tree), pid: 1)
        #expect(RecordedTarget.refine(hit, at: CGPoint(x: 232, y: 193), tree: tree).node.role == "AXStaticText")
    }

    @Test("text in a button with no name of its own is kept: the text names the step and its risk")
    func unnamedButtonKeepsText() {
        var tree = Self.page
        tree[3].title = nil
        tree[4].value = "Delete"
        let hit = AXHit(node: tree[4], ancestors: AXTreeBuilder.ancestors(of: 4, in: tree), pid: 1)
        #expect(RecordedTarget.refine(hit, at: CGPoint(x: 232, y: 193), tree: tree).node.value == "Delete")
        tree[3].description = "Delete"
        let named = AXHit(node: tree[4], ancestors: AXTreeBuilder.ancestors(of: 4, in: tree), pid: 1)
        #expect(RecordedTarget.refine(named, at: CGPoint(x: 232, y: 193), tree: tree).node.description == "Delete")
    }

    /// Gemini review: a button whose name says something else than its words.
    @Test("text whose words the button's name does not say is kept: 'Delete account' is not 'Account action'")
    func neutralNameKeepsTheWords() {
        var tree = Self.page
        tree[3].title = nil
        tree[3].description = "Account action"
        tree[4].value = "Delete account"
        let hit = AXHit(node: tree[4], ancestors: AXTreeBuilder.ancestors(of: 4, in: tree), pid: 1)
        #expect(RecordedTarget.refine(hit, at: CGPoint(x: 232, y: 193), tree: tree).node.value == "Delete account")
        tree[3].description = "Delete   Account now"  // the name says the words: the button is recorded
        let named = AXHit(node: tree[4], ancestors: AXTreeBuilder.ancestors(of: 4, in: tree), pid: 1)
        #expect(RecordedTarget.refine(named, at: CGPoint(x: 232, y: 193), tree: tree).node.role == "AXButton")
    }

    @Test("text through two unnamed wrappers is the button; a named wrapper stops the walk")
    func wrappers() {
        let text = Self.node(0, -1, "AXStaticText", value: "Export", 210, 186, 44, 14)
        let inner = Self.node(0, -1, "AXGroup", 208, 184, 50, 18), outer = Self.node(0, -1, "AXGroup", 206, 183, 56, 20)
        let button = Self.node(0, -1, "AXButton", title: "Export", 192, 180, 80, 27)
        let hit = AXHit(node: text, ancestors: [inner, outer, button], pid: 1)
        #expect(RecordedTarget.refine(hit, at: CGPoint(x: 232, y: 193), tree: nil).node.role == "AXButton")
        var labelled = outer
        labelled.description = "Badge"
        let stopped = AXHit(node: text, ancestors: [inner, labelled, button], pid: 1)
        #expect(RecordedTarget.refine(stopped, at: CGPoint(x: 232, y: 193), tree: nil).node.role == "AXStaticText")
    }

    /// Gemini review: a backdrop the size of the page, beside an unnamed wrapper of the same size
    /// that holds a button under the point.
    @Test("a group that cannot be told apart from another in the tree is kept")
    func ambiguousGroupKept() {
        var tree = Array(Self.page.prefix(2))
        tree.append(Self.node(2, 1, "AXGroup", 0, 110, 1024, 600))  // the page's wrapper
        tree.append(Self.node(3, 2, "AXButton", title: "Delete account", 400, 300, 120, 30))
        tree.append(Self.node(4, 1, "AXGroup", 0, 110, 1024, 600))  // the backdrop, unnamed
        let hit = AXHit(node: tree[4], ancestors: AXTreeBuilder.ancestors(of: 4, in: tree), pid: 1)
        #expect(RecordedTarget.refine(hit, at: CGPoint(x: 450, y: 315), tree: tree).node.role == "AXGroup")
        // Its selector is not built from the wrapper either (second Gemini review): no index at all.
        let unsure = AXSelectorBuilder.selector(for: hit.node, ancestors: hit.ancestors, tree: tree)
        #expect(unsure.index == nil && unsure.description == nil)
        tree[4].description = "Backdrop"  // told apart by its name: still none of its own controls
        let named = AXHit(node: tree[4], ancestors: AXTreeBuilder.ancestors(of: 4, in: tree), pid: 1)
        #expect(RecordedTarget.refine(named, at: CGPoint(x: 450, y: 315), tree: tree).node.description == "Backdrop")
        let sure = AXSelectorBuilder.selector(for: named.node, ancestors: named.ancestors, tree: tree)
        #expect(sure.description == "Backdrop" && sure.index == 0)
    }

    @Test("a click in a web text area stays in the text area, even over a link in it")
    func textAreaKept() {
        var tree = Array(Self.page.prefix(2))
        tree.append(Self.node(2, 1, "AXTextArea", description: "Message", 24, 200, 600, 300))
        tree.append(Self.node(3, 2, "AXLink", title: "a link", 40, 220, 60, 16))
        let hit = AXHit(node: tree[2], ancestors: AXTreeBuilder.ancestors(of: 2, in: tree), pid: 1)
        #expect(RecordedTarget.refine(hit, at: CGPoint(x: 60, y: 228), tree: tree).node.role == "AXTextArea")
    }

    @Test("a disabled, zero-size or scrolled-away control under the point is not taken")
    func onlyUsableControls() {
        let point = CGPoint(x: 336, y: 267)
        var disabled = Self.page
        disabled[7].enabled = false
        #expect(RecordedTarget.refine(Self.hit(5, in: disabled), at: point, tree: disabled).node.role == "AXGroup")
        var flat = Self.page
        flat[7].frame = IPCRect(x: 336, y: 267, w: 0, h: 0)
        #expect(RecordedTarget.refine(Self.hit(5, in: flat), at: point, tree: flat).node.role == "AXGroup")
        var scrolled = Self.page
        scrolled[7].parent = 9
        scrolled.append(Self.node(9, 5, "AXScrollArea", 24, 225, 200, 70))  // shows x 24...224 only
        #expect(RecordedTarget.refine(Self.hit(5, in: scrolled), at: point, tree: scrolled).node.role == "AXGroup")
    }

    @Test("a scroll asks for its element as reported, a click for the control")
    func scrollCapture() {
        var r = RecorderCore()
        r.start()
        let p = CGPoint(x: 300, y: 260)
        let scroll = r.handle(TapEvent(id: 1, kind: .scroll, location: p, keyCode: 0, characters: nil, modifiers: [],
                                       clickState: 1, scrollDY: 20, timestamp: 1))
        #expect(scroll.capture == .scroll(p))
        let click = r.handle(TapEvent(id: 2, kind: .leftDown, location: p, keyCode: 0, characters: nil, modifiers: [],
                                      clickState: 1, scrollDY: 0, timestamp: 3))
        #expect(click.capture == .pointer(p))
    }

    /// Gemini review: Chrome names a group in description; the core matches ancestor names after
    /// copying description into title (observation.named), so a selector must carry the same.
    @Test("an ancestor named only by its description carries that name in the selector")
    func ancestorNamedByDescription() {
        var tree = Self.page
        tree[5].title = nil
        let s = AXSelectorBuilder.selector(forNodeAt: 7, in: tree)
        #expect(s.ancestorTitles.first == "Export options" && s.ancestorTitles[1] == "Exporter sandbox")
    }

    /// Second Gemini review: the name must hold each word whole, and a glyph says nothing.
    @Test("a button's name covers its text word by word: 'Descending' does not cover 'Send'")
    func wholeWords() {
        func refined(_ name: String, _ text: String, description: String? = nil) -> AXNode {
            var tree = Self.page
            tree[3].title = nil
            tree[3].description = name
            tree[4].value = text
            tree[4].description = description
            let hit = AXHit(node: tree[4], ancestors: AXTreeBuilder.ancestors(of: 4, in: tree), pid: 1)
            return RecordedTarget.refine(hit, at: CGPoint(x: 232, y: 193), tree: tree).node
        }
        #expect(refined("Descending", "Send").role == "AXStaticText")
        #expect(refined("Prepayment", "Pay").role == "AXStaticText")
        #expect(refined("Export as CSV", "Export CSV").role == "AXButton")
        #expect(refined("Export", "Export", description: "Export").role == "AXButton")  // the same word twice
        #expect(refined("Delete account", "×").description == "Delete account")  // a glyph: the button
        #expect(refined("Delete draft", "Confirm").role == "AXStaticText")
    }

    @Test("a part kept inside a named control still carries that control's name for the live check")
    func controlNameAbovePart() {
        let icon = Self.node(0, -1, "AXImage", description: "icon", 210, 186, 16, 16)
        let wrap = Self.node(0, -1, "AXGroup", 206, 183, 30, 22)
        let button = Self.node(0, -1, "AXButton", description: "Remove item", 192, 180, 80, 27)
        let hit = AXHit(node: icon, ancestors: [wrap, button], pid: 1)
        #expect(RecordedTarget.refine(hit, at: CGPoint(x: 215, y: 190), tree: nil).node.role == "AXImage")
        #expect(RecordedTarget.controlName(above: hit.ancestors) == "Remove item")
        var named = wrap
        named.description = "Badge"
        #expect(RecordedTarget.controlName(above: [named, button]) == nil)  // a named wrapper is not the control's part
    }

    @Test("a group over a button whose name does not cover its text gives the text, else the button")
    func groupOverTextInButton() {
        var tree = Array(Self.page.prefix(2))
        tree.append(Self.node(2, 1, "AXGroup", 380, 290, 160, 50))
        tree.append(Self.node(3, 2, "AXButton", description: "Account action", 400, 300, 120, 30))
        tree.append(Self.node(4, 3, "AXStaticText", value: "Delete account", 410, 306, 100, 18))
        let hit = AXHit(node: tree[2], ancestors: AXTreeBuilder.ancestors(of: 2, in: tree), pid: 1)
        let text = RecordedTarget.refine(hit, at: CGPoint(x: 450, y: 315), tree: tree)
        #expect(text.node.value == "Delete account" && text.ancestors.first?.role == "AXButton")
        #expect(RecordedTarget.refine(hit, at: CGPoint(x: 405, y: 302), tree: tree).node.role == "AXButton")  // off the text
        tree[3].description = "Delete account"
        let named = AXHit(node: tree[2], ancestors: AXTreeBuilder.ancestors(of: 2, in: tree), pid: 1)
        #expect(RecordedTarget.refine(named, at: CGPoint(x: 450, y: 315), tree: tree).node.role == "AXButton")
    }

    /// Third Gemini review: the click dismissed the backdrop before the tree was read.
    @Test("a tree node with the frame but other names is not the clicked element")
    func otherNamesAtTheFrame() {
        var tree = Array(Self.page.prefix(2))
        tree.append(Self.node(2, 1, "AXGroup", 0, 110, 1024, 600))  // the wrapper; the backdrop is gone
        tree.append(Self.node(3, 2, "AXButton", title: "Delete account", 400, 300, 120, 30))
        let backdrop = Self.node(9, 1, "AXGroup", description: "Backdrop", 0, 110, 1024, 600)
        let hit = AXHit(node: backdrop, ancestors: [tree[1], tree[0]], pid: 1)
        #expect(RecordedTarget.refine(hit, at: CGPoint(x: 450, y: 315), tree: tree).node.description == "Backdrop")
        #expect(AXSelectorBuilder.selector(for: hit.node, ancestors: hit.ancestors, tree: tree).index == nil)
        var undo = tree[3]
        undo.title = "Undo"  // a Delete that turned into Undo in place
        let delete = Self.node(3, 2, "AXButton", title: "Delete account", 400, 300, 120, 30)
        tree[3] = undo
        let s = AXSelectorBuilder.selector(for: delete, ancestors: [tree[2], tree[1], tree[0]], tree: tree)
        #expect(s.title == "Delete account" && s.index == nil)
    }

    @Test("a heading is a part: kept in a link whose name does not cover it, else the link")
    func headingInLink() {
        var tree = Array(Self.page.prefix(2))
        tree.append(Self.node(2, 1, "AXGroup", 380, 290, 160, 50))
        tree.append(Self.node(3, 2, "AXLink", description: "Account action", 400, 300, 120, 30))
        tree.append(Self.node(4, 3, "AXHeading", value: "Delete account", 410, 306, 100, 18))
        let group = AXHit(node: tree[2], ancestors: AXTreeBuilder.ancestors(of: 2, in: tree), pid: 1)
        #expect(RecordedTarget.refine(group, at: CGPoint(x: 450, y: 315), tree: tree).node.role == "AXHeading")
        tree[3].description = "Delete account"
        let heading = AXHit(node: tree[4], ancestors: AXTreeBuilder.ancestors(of: 4, in: tree), pid: 1)
        #expect(RecordedTarget.refine(heading, at: CGPoint(x: 450, y: 315), tree: nil).node.role == "AXLink")
    }

    @Test("what is at a point is found by walking down the page by frame")
    func deepestAtPoint() {
        typealias F = FixtureElement
        func el(_ role: String, _ value: String? = nil, _ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat,
                _ kids: [F] = []) -> F {
            F(.init(role: role, value: value, frame: CGRect(x: x, y: y, width: w, height: h)), kids)
        }
        let text = el("AXStaticText", "Remove account", 146, 215, 114, 19)
        let row = el("AXGroup", nil, 40, 210, 900, 28, [el("AXStaticText", "Old account", 40, 215, 90, 19), el("AXGroup", nil, 146, 215, 114, 19, [text])])
        let page = el("AXWebArea", nil, 0, 110, 1024, 600, [el("AXGroup", nil, 0, 110, 1024, 600, [el("AXHeading", "Accounts", 40, 150, 300, 40), row])])
        func find(_ p: CGPoint, under root: F, budget: Int = 150) -> F? {
            RecordedTarget.deepest(at: p, under: root, budget: budget, children: { $0.children() }, frame: { $0.snap.frame })
        }
        #expect(find(CGPoint(x: 203, y: 224), under: page)?.snap.value == "Remove account")
        #expect(find(CGPoint(x: 600, y: 650), under: page)?.snap.role == "AXGroup")  // only the page's wrapper is there
        #expect(find(CGPoint(x: 2000, y: 2000), under: page) == nil)
        // Cut short after the page's wrapper is read: as far as it got.
        #expect(find(CGPoint(x: 203, y: 224), under: page, budget: 4)?.snap.role == "AXGroup")
        // A dialog over the page: drawn after it.
        let dialog = el("AXGroup", nil, 100, 200, 400, 200, [el("AXButton", nil, 150, 210, 120, 30)])
        let covered = el("AXWebArea", nil, 0, 110, 1024, 600, [el("AXGroup", nil, 0, 110, 1024, 600, [row]), dialog])
        #expect(find(CGPoint(x: 203, y: 224), under: covered)?.snap.role == "AXButton")
    }

    @Test("the walk takes what is drawn on top, looks through boxless roots, and keeps what it found")
    func deepestPaintOrder() {
        typealias F = FixtureElement
        func el(_ role: String, _ value: String? = nil, _ r: CGRect?, _ kids: [F] = []) -> F {
            F(.init(role: role, value: value, frame: r), kids)
        }
        func rect(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat) -> CGRect { CGRect(x: x, y: y, width: w, height: h) }
        func find(_ root: F, budget: Int = 150, expired: () -> Bool = { false }) -> F? {
            RecordedTarget.deepest(at: CGPoint(x: 203, y: 224), under: root, budget: budget, expired: expired,
                                   children: { $0.children() }, frame: { $0.snap.frame })
        }
        let archive = el("AXStaticText", "Archive account", rect(146, 215, 114, 19))
        let main = el("AXGroup", nil, rect(62, 110, 900, 500), [archive])
        // A backdrop the size of the page, after the content and larger than it, holding a dialog.
        let delete = el("AXButton", "Delete account", rect(150, 210, 140, 30))
        let backdrop = el("AXGroup", nil, rect(0, 110, 1024, 600), [el("AXGroup", nil, rect(100, 180, 400, 200), [delete])])
        #expect(find(el("AXWebArea", nil, rect(0, 110, 1024, 600), [main, backdrop]))?.snap.value == "Delete account")
        // A portal root with no size, holding a fixed dialog.
        let portal = el("AXGroup", nil, rect(0, 0, 0, 0), [el("AXGroup", nil, rect(100, 180, 400, 200), [delete])])
        #expect(find(el("AXWebArea", nil, rect(0, 110, 1024, 600), [main, portal]))?.snap.value == "Delete account")
        let frameless = el("AXGroup", nil, nil, [el("AXGroup", nil, rect(100, 180, 400, 200), [delete])])
        #expect(find(el("AXWebArea", nil, rect(0, 110, 1024, 600), [main, frameless]))?.snap.value == "Delete account")
        // A long list: its first row holds the point; the rows after it are not read, and the row's
        // text is reached within the budget.
        let rows = [el("AXGroup", nil, rect(40, 210, 900, 28), [el("AXStaticText", "Remove account", rect(146, 215, 114, 19))])]
            + (1..<200).map { i in el("AXGroup", nil, rect(40, 210 + CGFloat(i) * 28, 900, 28)) }
        #expect(find(el("AXList", nil, rect(0, 110, 1024, 6000), rows))?.snap.value == "Remove account")
        // Out of budget inside the child that holds the point: that child is kept, not dropped.
        let here = el("AXGroup", "here", rect(40, 210, 900, 28), (0..<20).map { _ in el("AXGroup", nil, rect(0, 0, 10, 10)) })
        let level = (0..<8).map { _ in el("AXGroup", nil, rect(0, 0, 10, 10)) } + [here]
        #expect(find(el("AXWebArea", nil, rect(0, 110, 1024, 600), level), budget: 6)?.snap.value == "here")
        // Out of time just after `main`'s frame was read: kept.
        var late = false
        let timed = RecordedTarget.deepest(at: CGPoint(x: 203, y: 224), under: el("AXWebArea", nil, rect(0, 110, 1024, 600), [main]),
                                           expired: { late }, children: { $0.children() },
                                           frame: { if $0.snap.role == "AXGroup" { late = true }; return $0.snap.frame })
        #expect(timed?.snap.role == "AXGroup")
    }

    /// The walk with the live probe's layers.
    static func walk(_ root: FixtureElement, at point: CGPoint = CGPoint(x: 203, y: 224), budget: Int = 150,
                     reads: ((Int) -> Void)? = nil) -> FixtureElement? {
        var n = 0
        func count() { n += 1; reads?(n) }
        return RecordedTarget.deepest(at: point, under: root, budget: budget,
                                      children: { count(); return $0.children() },
                                      frame: { count(); return $0.snap.frame },
                                      layer: { count(); return RecordedTarget.layer(role: $0.snap.role ?? "", subrole: $0.snap.subrole) })
    }

    @Test("a plain layer with nothing under the point lets the walk find what is drawn under it")
    func passThroughLayer() {
        typealias F = FixtureElement
        func el(_ role: String, _ value: String? = nil, _ r: CGRect?, _ kids: [F] = []) -> F {
            F(.init(role: role, value: value, frame: r), kids)
        }
        let page = CGRect(x: 0, y: 110, width: 1024, height: 600)
        let delete = el("AXButton", "Delete account", CGRect(x: 150, y: 210, width: 140, height: 30))
        let main = el("AXGroup", nil, page, [delete])
        // A `pointer-events: none` layer over the whole page, its one toast elsewhere.
        let toasts = el("AXGroup", nil, page, [el("AXGroup", "Saved", CGRect(x: 780, y: 620, width: 200, height: 60))])
        #expect(Self.walk(el("AXWebArea", nil, page, [main, toasts]))?.snap.value == "Delete account")
        // Named or not: a toast region named "Notifications" over the whole page.
        let named = el("AXGroup", "Notifications", page)
        #expect(Self.walk(el("AXWebArea", nil, page, [main, named]))?.snap.value == "Delete account")
        // A dialog's blank area over the page: what is under it is judged (a Space too many at worst).
        let blank = el("AXGroup", "Confirm", CGRect(x: 100, y: 180, width: 400, height: 200))
        #expect(Self.walk(el("AXWebArea", nil, page, [main, blank]))?.snap.value == "Delete account")
        // Nothing solid anywhere: the topmost plain layer.
        let empty = el("AXGroup", nil, page)
        #expect(Self.walk(el("AXWebArea", nil, page, [el("AXGroup", nil, page), empty]))?.snap.role == "AXGroup")
        // A password field is not looked inside: it is found as itself (seventh Gemini review).
        let password = F(.init(role: "AXTextField", subrole: "AXSecureTextField", frame: CGRect(x: 150, y: 210, width: 300, height: 30)),
                         [el("AXStaticText", "Enter password", CGRect(x: 150, y: 210, width: 300, height: 20))])
        #expect(Self.walk(el("AXWebArea", nil, page, [password]))?.snap.subrole == "AXSecureTextField")
        #expect(RecordedTarget.layer(role: "AXTextField") == .solid && RecordedTarget.layer(role: "AXTextField", subrole: "AXSecureTextField") == .leaf)
        // A text editor is looked inside: its text is found (and judged as the editor, `judged`).
        let editor = el("AXTextArea", nil, page, [el("AXStaticText", "Please send the report", CGRect(x: 150, y: 210, width: 300, height: 20))])
        #expect(Self.walk(el("AXWebArea", nil, page, [editor]))?.snap.role == "AXStaticText")
    }

    @Test("a wide level finds a dialog appended last, a row far down a list, and a cell in a grid")
    func wideLevels() {
        typealias F = FixtureElement
        func el(_ role: String, _ value: String? = nil, _ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, _ kids: [F] = []) -> F {
            F(.init(role: role, value: value, frame: CGRect(x: x, y: y, width: w, height: h)), kids)
        }
        // 41 sections, then a backdrop holding a dialog with "Delete account" over the point.
        func section(_ i: Int) -> F {
            let y: CGFloat = 110 + CGFloat(i) * 100
            return el("AXGroup", nil, 0, y, 1024, 100, [el("AXStaticText", "Archive account", 146, y + 5, 114, 19)])
        }
        let sections = (0..<41).map(section)
        let dialog = el("AXGroup", nil, 0, 110, 1024, 600, [el("AXGroup", "Confirm", 100, 180, 400, 200, [el("AXButton", "Delete account", 150, 210, 140, 30)])])
        #expect(Self.walk(el("AXWebArea", nil, 0, 110, 1024, 4100, sections + [dialog]))?.snap.value == "Delete account")
        // A list of 200 rows scrolled down: the point is on row 160, found within the budget.
        func row(_ i: Int) -> F {
            let y: CGFloat = 110 + CGFloat(i) * 28
            return el("AXGroup", nil, 40, y, 900, 28, [el("AXStaticText", "Row \(i)", 146, y + 4, 114, 19)])
        }
        let list = el("AXList", nil, 0, 110, 1024, 5600, (0..<200).map(row))
        var most = 0
        let onRow160 = CGPoint(x: 203, y: 110 + 160 * 28 + 14)
        #expect(Self.walk(list, at: onRow160, reads: { most = $0 })?.snap.value == "Row 160")
        #expect(most < 40)
        // A grid of five cells a row: the first cell of row 30.
        func cell(_ i: Int) -> F {
            let x: CGFloat = 40 + CGFloat(i % 5) * 180
            let y: CGFloat = 110 + CGFloat(i / 5) * 40
            return el("AXGroup", nil, x, y, 170, 40, [el("AXStaticText", "Cell \(i)", x + 10, y + 5, 100, 19)])
        }
        let cells = (0..<300).map(cell)
        let grid = el("AXGroup", nil, 0, 110, 1024, 2400, cells)
        let firstOfRow30 = CGPoint(x: 100, y: 110 + 30 * 40 + 20)
        #expect(Self.walk(grid, at: firstOfRow30)?.snap.value == "Cell 150")
        // Rows in no order: found from the top, within the budget.
        let shuffled = el("AXGroup", nil, 0, 110, 1024, 5600, [45, 3, 30, 12, 0, 44, 7, 21].map(row) + (50..<90).map(row))
        let onRow7 = CGPoint(x: 203, y: 110 + 7 * 28 + 14)
        #expect(Self.walk(shuffled, at: onRow7)?.snap.value == "Row 7")
    }

    @Test("the walk never reads more than its budget")
    func walkBudget() {
        typealias F = FixtureElement
        func tree(_ depth: Int) -> F {
            F(.init(role: "AXGroup", frame: CGRect(x: 0, y: 0, width: 2000, height: 2000)), depth == 0 ? [] : (0..<6).map { _ in tree(depth - 1) })
        }
        for budget in [1, 2, 3, 7, 20, 60] {
            var most = 0
            _ = Self.walk(tree(5), at: CGPoint(x: 5, y: 5), budget: budget, reads: { most = $0 })
            #expect(most <= budget, "budget \(budget): \(most) reads")
        }
        // Out of time at any moment: nothing is read after `expired()` says so.
        let wideRows = (0..<300).map { i in F(.init(role: "AXGroup", frame: CGRect(x: 0, y: CGFloat(i) * 20, width: 900, height: 20))) }
        let wideList = F(.init(role: "AXList", frame: CGRect(x: 0, y: 0, width: 900, height: 6000)), wideRows)
        let cells = (0..<300).map { i in
            F(.init(role: "AXGroup", frame: CGRect(x: CGFloat(i % 5) * 180, y: CGFloat(i / 5) * 40, width: 170, height: 40)))
        }
        let grid = F(.init(role: "AXGroup", frame: CGRect(x: 0, y: 0, width: 900, height: 2400)), cells)
        for (root, point) in [(tree(4), CGPoint(x: 5, y: 5)), (wideList, CGPoint(x: 5, y: 3001)), (grid, CGPoint(x: 20, y: 1220))] {
            for at in 1...150 {
                var calls = 0, late = false, readsLate = 0, pollsLate = 0
                func read() { if late { readsLate += 1 } }
                _ = RecordedTarget.deepest(at: point, under: root,
                                           expired: {
                                               calls += 1
                                               if late { pollsLate += 1 }
                                               if calls >= at { late = true }
                                               return late
                                           },
                                           children: { read(); return $0.children() }, frame: { read(); return $0.snap.frame },
                                           layer: { read(); return RecordedTarget.layer(role: $0.snap.role ?? "") })
                #expect(readsLate == 0, "expired at call \(at): \(readsLate) reads after")
                // Each level stops once spent, rather than stepping through its remaining children
                // (seventh Gemini review: a `where` filter kept polling).
                #expect(pollsLate <= 30, "expired at call \(at): polled \(pollsLate) times after")
            }
        }
        // A wide level, read by halving and back through the point's band.
        let rows = (0..<300).map { i in F(.init(role: "AXGroup", frame: CGRect(x: 0, y: CGFloat(i) * 20, width: 900, height: 20))) }
        for budget in 1...60 {
            var most = 0
            _ = Self.walk(F(.init(role: "AXList", frame: CGRect(x: 0, y: 0, width: 900, height: 6000)), rows),
                          at: CGPoint(x: 5, y: 3001), budget: budget, reads: { most = $0 })
            #expect(most <= budget, "wide, budget \(budget): \(most) reads")
        }
    }

    @Test("an unnamed group inside a control is a click on that control")
    func unnamedGroupInControl() {
        let link = Self.node(8, 1, "AXLink", description: "Delete account", 600, 180, 200, 60)
        let card = Self.node(9, 8, "AXGroup", 600, 180, 200, 60)
        let hit = AXHit(node: card, ancestors: [link, Self.page[1], Self.page[0]], pid: 1)
        #expect(RecordedTarget.refine(hit, at: CGPoint(x: 700, y: 210), tree: nil).node.description == "Delete account")
        var badge = card
        badge.description = "Badge"
        let named = AXHit(node: badge, ancestors: [link, Self.page[1], Self.page[0]], pid: 1)
        #expect(RecordedTarget.refine(named, at: CGPoint(x: 700, y: 210), tree: nil).node.description == "Badge")
    }

    @Test("a click is judged by the control it activates, with that control's role")
    func judgedByControl() {
        typealias J = RecordedTarget.Judgement
        func node(_ role: String, title: String? = nil, description: String? = nil, value: String? = nil) -> AXNode {
            AXNode(idx: 0, parent: nil, depth: nil, role: role, title: title, description: description, value: value, frame: nil)
        }
        func judge(_ n: AXNode, in above: [AXNode]) -> J { RecordedTarget.judged(n, above: { above }) }
        // Chrome's unnamed group reports "" for its title and description: still unnamed.
        let blank = node("AXGroup", title: "", description: " ")
        #expect(judge(blank, in: [node("AXLink", description: "Delete account")]) == J("Delete account", "", "AXLink"))
        #expect(judge(node("AXButton", title: "", description: "Delete"), in: []) == J("Delete", "", "AXButton"))
        // Title and description both name a control; one that repeats the other is said once.
        let ok = node("AXButton", title: "OK", description: "Delete account")
        #expect(judge(node("AXStaticText", value: "OK"), in: [ok]) == J(["OK", "Delete account"], "", "AXButton"))
        #expect(judge(blank, in: [ok]) == J(["OK", "Delete account"], "", "AXButton"))
        #expect(judge(node("AXButton", title: "Save", description: "save"), in: []) == J("Save", "", "AXButton"))
        // Text whose words the control's name covers is that control, exemptions included.
        let toggle = judge(node("AXStaticText", value: "Toggle Replace"), in: [node("AXButton", description: "Toggle Replace")])
        #expect(toggle == J("Toggle Replace", "", "AXButton"))
        let menu = judge(node("AXStaticText", value: "Find and Replace…"), in: [node("AXMenuItem", title: "Find and Replace…")])
        #expect(menu == J("Find and Replace…", "", "AXMenuItem"))
        // Words the name does not cover are judged with their own role, the control with its own.
        let glass = judge(node("AXImage", description: "magnifier"), in: [node("AXMenuItem", title: "Find and Replace…")])
        #expect(glass == J("magnifier", "", "AXImage", control: "Find and Replace…", controlRole: "AXMenuItem"))
        let icon = judge(node("AXImage", description: "arrows"), in: [node("AXButton", title: "Replace All")])
        #expect(icon == J("arrows", "", "AXImage", control: "Replace All", controlRole: "AXButton"))
        let replaceAll = judge(node("AXStaticText", value: "Replace All"), in: [node("AXMenuItem", title: "More options…")])
        #expect(replaceAll == J("", "Replace All", "AXStaticText", control: "More options…", controlRole: "AXMenuItem"))
        let row = judge(node("AXStaticText", value: "Delete account"), in: [node("AXGroup"), node("AXButton", title: "Row 1")])
        #expect(row == J("", "Delete account", "AXStaticText", control: "Row 1", controlRole: "AXButton"))
        // Text in a rich text editor is what was typed; a control in the editor is that control.
        let editor = node("AXTextArea", description: "Message body")
        let typed = judge(node("AXStaticText", value: "Please send the report"), in: [node("AXGroup"), node("AXGroup"), node("AXGroup"), node("AXGroup"), editor])
        #expect(typed == J("Message body", "", "AXTextArea"))
        let chip = judge(node("AXStaticText", value: "Delete"), in: [node("AXButton", description: "Delete attachment"), editor])
        #expect(chip == J("Delete attachment", "", "AXButton"))
        // Text outside any control says its own words.
        #expect(judge(node("AXStaticText", value: "Remove account"), in: [node("AXGroup", description: "Row")]) == J("", "Remove account", "AXStaticText"))
        // The gate reads them so.
        func focus(_ j: J, hit: String) -> InputFocus {
            InputFocus(pid: 1, window: "w" as CFString, field: "f" as CFString, recordable: true, name: j.name, nameParts: j.nameParts,
                       words: j.words, judgedRole: j.role, control: j.control, controlParts: j.controlParts, controlRole: j.controlRole,
                       role: hit, editable: false)
        }
        #expect(!DestructiveGate.replacesSomething(focus(toggle, hit: "AXStaticText")))
        #expect(!DestructiveGate.replacesSomething(focus(menu, hit: "AXStaticText")))
        #expect(!DestructiveGate.replacesSomething(focus(glass, hit: "AXImage")))
        #expect(DestructiveGate.replacesSomething(focus(replaceAll, hit: "AXStaticText")))
        #expect(DestructiveGate.replacesSomething(focus(icon, hit: "AXImage")))
        #expect(!DestructiveGate.consequential(label: focus(typed, hit: "AXStaticText").said, text: nil, key: nil))
        #expect(DestructiveGate.consequential(label: focus(row, hit: "AXStaticText").said, text: nil, key: nil))
        #expect(DestructiveGate.consequential(label: focus(chip, hit: "AXStaticText").said, text: nil, key: nil))
        #expect(DestructiveGate.consequential(label: focus(judge(blank, in: [ok]), hit: "AXGroup").said, text: nil, key: nil))
        // Each part of a name is judged on its own: a description ending in "…" does not exempt a
        // title "Replace All", clicked or around its text; "Toggle" and "Replace All" are not "Toggle
        // Replace"; the exemptions stand where the part itself earns them (seventh Gemini review).
        let replaceItem = node("AXMenuItem", title: "Replace All", description: "Applies to all files...")
        for j in [judge(replaceItem, in: []), judge(node("AXStaticText", value: "Replace All"), in: [replaceItem]),
                  judge(blank, in: [replaceItem]), judge(node("AXImage", description: "arrows"), in: [replaceItem])] {
            #expect(DestructiveGate.replacesSomething(focus(j, hit: "AXStaticText")), "\(j)")
        }
        #expect(DestructiveGate.replacesSomething(focus(judge(node("AXButton", title: "Toggle", description: "Replace All"), in: []), hit: "AXButton")))
        #expect(!DestructiveGate.replacesSomething(focus(judge(node("AXButton", title: "Toggle Replace", description: "Toggle Replace"), in: []), hit: "AXButton")))
        let opener = node("AXMenuItem", title: "Find and Replace…", description: "Opens the find bar…")
        #expect(!DestructiveGate.replacesSomething(focus(judge(node("AXStaticText", value: "Find and Replace…"), in: [opener]), hit: "AXStaticText")))
        // Text in a password field is judged as a password field: never recorded.
        var password = node("AXTextField", title: "Password")
        password.subrole = "AXSecureTextField"
        #expect(judge(node("AXStaticText", value: "Enter password"), in: [node("AXGroup"), password]).role == "AXSecureTextField")
        #expect(judge(node("AXStaticText", value: "Search"), in: [node("AXTextField", title: "Search")]).role == "AXTextField")
    }

    @Test("a table's columns are skipped, a text editor is looked inside, an unread role is a container")
    func tablesAndEditors() {
        typealias F = FixtureElement
        func el(_ role: String, _ value: String? = nil, _ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, _ kids: [F] = []) -> F {
            F(.init(role: role, value: value, frame: CGRect(x: x, y: y, width: w, height: h)), kids)
        }
        // Chrome's table, from a capture in the guest: rows, then one column per column, each with
        // the whole table's frame and that column's cells.
        func cell(_ r: Int, _ c: Int) -> F {
            let x: CGFloat = 36 + CGFloat(c) * 163
            let y: CGFloat = 383 + CGFloat(r) * 40
            return el("AXCell", nil, x, y, 163, 40, [el("AXButton", c == 0 ? "Delete account \(r)" : "Cell \(r) \(c)", x + 4, y + 4, 120, 30)])
        }
        let rows = (0..<6).map { r in el("AXRow", nil, 36, 383 + CGFloat(r) * 40, 815, 40, (0..<5).map { cell(r, $0) }) }
        let columns = (0..<5).map { c in el("AXColumn", nil, 36, 383, 815, 240, (0..<6).map { cell($0, c) }) }
        let table = el("AXTable", nil, 36, 383, 815, 240, rows + columns)
        #expect(Self.walk(table, at: CGPoint(x: 60, y: 383 + 2 * 40 + 20))?.snap.value == "Delete account 2")
        #expect(Self.walk(table, at: CGPoint(x: 36 + 4 * 163 + 20, y: 383 + 5 * 40 + 20))?.snap.value == "Cell 5 4")
        // A button inside a message body is found; the body's text is (judged as the editor).
        let body = el("AXTextArea", nil, 0, 110, 1024, 600,
                      [el("AXStaticText", "Please send", 20, 120, 300, 20), el("AXButton", "Delete attachment", 150, 210, 140, 30)])
        #expect(Self.walk(body)?.snap.value == "Delete attachment")
        #expect(Self.walk(body, at: CGPoint(x: 40, y: 125))?.snap.value == "Please send")
        // An element whose role could not be read holds what is under the point, as a container.
        let unread = el("", nil, 0, 110, 1024, 600)
        #expect(Self.walk(el("AXWebArea", nil, 0, 110, 1024, 600, [el("AXGroup", nil, 0, 110, 1024, 600, [el("AXButton", "Delete account", 150, 210, 140, 30)]), unread]))?.snap.value == "Delete account")
    }

    @Test("a wide grid with rows of mixed height, and a find the budget cut short beats an empty layer")
    func gridBandsAndCutOffs() {
        typealias F = FixtureElement
        func el(_ role: String, _ value: String? = nil, _ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, _ kids: [F] = []) -> F {
            F(.init(role: role, value: value, frame: CGRect(x: x, y: y, width: w, height: h)), kids)
        }
        // Two items a band, 400 items: band 74 is 200 high, its item 148 tall and 149 short; the
        // point is in 148 below 149's bottom. Read from the end, 148 is past the budget.
        func item(_ i: Int) -> F {
            let band = i / 2
            let x: CGFloat = 40 + CGFloat(i % 2) * 400
            let y: CGFloat = 110 + CGFloat(band) * 40 + (band > 74 ? 160 : 0)
            let h: CGFloat = i == 148 ? 200 : 30
            return el("AXGroup", nil, x, y, 380, h, [el("AXButton", "Item \(i)", x + 4, y + 4, 200, h - 8)])
        }
        let grid = el("AXGroup", nil, 0, 110, 1024, 16000, (0..<400).map(item))
        let inTallItem = CGPoint(x: 100, y: 110 + 74 * 40 + 150)
        #expect(Self.walk(grid, at: inTallItem)?.snap.value == "Item 148")
        // Three columns, each row's items centred on it: the first is tallest, the middle one is
        // shorter, the last shortest; the point is low in the first (seventh Gemini review).
        func centred(_ i: Int) -> F {
            let band = i / 3, column = i % 3
            let h: CGFloat = band == 70 ? [200, 160, 140][column] : 30
            let x: CGFloat = 40 + CGFloat(column) * 300
            let y: CGFloat = 110 + CGFloat(band) * 40 + (band > 70 ? 170 : 0) + (band == 70 ? (200 - h) / 2 : 0)
            return el("AXGroup", nil, x, y, 280, h, [el("AXButton", "Item \(i)", x + 4, y + 4, 200, h - 8)])
        }
        let centredGrid = el("AXGroup", nil, 0, 110, 1024, 16000, (0..<600).map(centred))
        #expect(Self.walk(centredGrid, at: CGPoint(x: 100, y: 110 + 70 * 40 + 190))?.snap.value == "Item 210")
        // Two overlapping children past the tail, where halving cannot go (a child with no frame in
        // the middle): the one drawn later is found.
        var level = (0..<45).map { i in el("AXGroup", nil, 0, 2000 + CGFloat(i) * 30, 1024, 30) }
        level[10] = el("AXButton", "Archive account", 150, 210, 140, 30)
        level[11] = el("AXButton", "Delete account", 150, 210, 140, 30)
        level[22] = F(.init(role: "AXGroup", frame: nil))
        #expect(Self.walk(el("AXGroup", nil, 0, 110, 1024, 4000, level))?.snap.value == "Delete account")
        // Rows in no order: found, the last first.
        func row(_ i: Int) -> F {
            let y: CGFloat = 110 + CGFloat(i) * 28
            return el("AXGroup", nil, 40, y, 900, 28, [el("AXStaticText", "Row \(i)", 146, y + 4, 114, 19)])
        }
        let shuffled = el("AXGroup", nil, 0, 110, 1024, 5600, [45, 3, 30, 12, 0, 44, 7, 21].map(row) + (50..<90).map(row))
        let onRow7 = CGPoint(x: 203, y: 110 + 7 * 28 + 14)
        #expect(Self.walk(shuffled, at: onRow7)?.snap.value == "Row 7")
        // An empty layer over the page, and `main` under it holding the button two levels down. When
        // the budget ends the walk inside `main`, what it reached there is the answer, not the layer.
        let page = CGRect(x: 0, y: 110, width: 1024, height: 600)
        let button = el("AXButton", "Delete account", 150, 210, 140, 30)
        let mainLayer = F(.init(role: "AXGroup", value: "main layer", frame: page))
        let elsewhere = F(.init(role: "AXGroup", value: "elsewhere", frame: CGRect(x: 900, y: 650, width: 50, height: 50)))
        let inner = F(.init(role: "AXGroup", value: "inner", frame: page), [button])
        let main = F(.init(role: "AXGroup", value: "main", frame: page), [inner, elsewhere, mainLayer])
        let toasts = F(.init(role: "AXGroup", value: "toasts", frame: page))
        let root = F(.init(role: "AXWebArea", frame: page), [main, toasts])
        for budget in 5...14 {
            let found = Self.walk(root, budget: budget)?.snap.value
            #expect(["main", "inner", "main layer", "Delete account"].contains(found), "budget \(budget): \(found ?? "nil")")
        }
        #expect(Self.walk(root)?.snap.value == "Delete account")
    }

    @Test("an unnamed wrapper inside a control keeps text under the point that the control's name does not cover")
    func wrapperInControlKeepsText() {
        var tree = Array(Self.page.prefix(2))
        tree.append(Self.node(2, 1, "AXButton", title: "Row 1", 380, 290, 300, 50))
        tree.append(Self.node(3, 2, "AXGroup", 380, 290, 300, 50))
        tree.append(Self.node(4, 3, "AXStaticText", value: "Delete account", 400, 306, 100, 18))
        let hit = AXHit(node: tree[3], ancestors: AXTreeBuilder.ancestors(of: 3, in: tree), pid: 1)
        #expect(RecordedTarget.refine(hit, at: CGPoint(x: 450, y: 315), tree: tree).node.value == "Delete account")
        tree[2].title = "Delete account"
        let covered = AXHit(node: tree[3], ancestors: AXTreeBuilder.ancestors(of: 3, in: tree), pid: 1)
        #expect(RecordedTarget.refine(covered, at: CGPoint(x: 450, y: 315), tree: tree).node.role == "AXButton")
        // Off the text, the wrapper is the button.
        tree[2].title = "Row 1"
        let padding = AXHit(node: tree[3], ancestors: AXTreeBuilder.ancestors(of: 3, in: tree), pid: 1)
        #expect(RecordedTarget.refine(padding, at: CGPoint(x: 650, y: 330), tree: tree).node.role == "AXButton")
    }

    @Test("a text node whose words changed at its frame is not the clicked one")
    func textValueAtTheFrame() {
        var tree = Self.page
        tree[4].value = "Undo"  // the Export text, read after it changed in place
        let clicked = Self.node(4, 3, "AXStaticText", value: "Export", 210, 186, 44, 14)
        #expect(AXSelectorBuilder.findIndex(of: clicked, ancestors: [tree[3], tree[2], tree[1], tree[0]], in: tree) == nil)
        #expect(AXSelectorBuilder.findIndex(of: Self.page[4], ancestors: [tree[3], tree[2], tree[1], tree[0]], in: Self.page) == 4)
    }

    @Test("without a tree a group is kept")
    func noTree() {
        #expect(RecordedTarget.refine(Self.hit(5), at: CGPoint(x: 336, y: 267), tree: nil).node.role == "AXGroup")
    }
}

/// Gemini review: the daemon's own check of what is under a step's point read only title and
/// description, and the text a click in a web button hits keeps its words in its value.
@MainActor
@Suite("Words under a step's point")
struct LiveWordsTests {
    static func text(_ words: String) -> InputFocus {
        InputFocus(pid: 1, window: "window" as CFString, field: "text" as CFString, recordable: true,
                   words: words, role: "AXStaticText", editable: false)
    }

    @Test("a safe autopilot click on the text 'Delete account' waits for Space; on 'Export' it does not")
    func previewReadsTheWords() async {
        for (words, waits) in [("Delete account", true), ("Export", false)] {
            let h = Harness()
            h.probe.simulatedPointFocus = Self.text(words)
            h.deliver(previewJSON(plan: "w1", autoConfirm: true, risks: [.safe]))
            if waits {
                #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })
                #expect(h.sink.confirms.isEmpty)
            } else {
                #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
            }
        }
    }

    @Test("a live Replace is judged on the words under the point too")
    func replaceInWords() {
        func focus(_ words: String, role: String) -> InputFocus {
            InputFocus(pid: 1, window: "w" as CFString, field: "f" as CFString, recordable: true, name: "", words: words,
                       role: role, editable: false)
        }
        #expect(DestructiveGate.replacesSomething(focus("Replace", role: "AXStaticText")))
        #expect(DestructiveGate.replacesSomething(focus("× Replace all", role: "AXImage")))
        #expect(!DestructiveGate.replacesSomething(focus("Export", role: "AXStaticText")))
        // The Toggle Replace exemption is the toggle control's, by its whole name (glyphs aside):
        // text inside it is judged as it (`judged`); text saying so elsewhere, or a longer name, is
        // a Replace (eighth Gemini review).
        #expect(!DestructiveGate.replacesSomething(focus("▸ Toggle Replace", role: "AXButton")))
        #expect(!DestructiveGate.replacesSomething(focus("Toggle Replace", role: "AXCheckBox")))
        #expect(DestructiveGate.replacesSomething(focus("Toggle Replace", role: "AXStaticText")))
        for role in ["AXButton", "AXMenuItem", "AXStaticText"] {
            #expect(DestructiveGate.replacesSomething(focus("Toggle Replace All", role: role)), "\(role)")
            #expect(DestructiveGate.replacesSomething(focus("Toggle Replace in Files", role: role)), "\(role)")
        }
    }

    @Test("in a web page the Replace exemptions go by the element found under the point")
    func replaceByJudgedRole() {
        func found(_ role: String, _ name: String) -> InputFocus {
            InputFocus(pid: 1, window: "w" as CFString, field: "page" as CFString, recordable: true, name: name,
                       judgedRole: role, role: "AXWebArea", editable: false)
        }
        #expect(!DestructiveGate.replacesSomething(found("AXTextField", "Replace")))
        #expect(!DestructiveGate.replacesSomething(found("AXMenuItem", "Find and Replace…")))
        #expect(DestructiveGate.replacesSomething(found("AXButton", "Replace All")))
    }

    nonisolated static func web(_ words: String) -> InputFocus {
        InputFocus(pid: 1, window: "window" as CFString, field: "text" as CFString, recordable: true,
                   words: words, role: "AXStaticText", inWebArea: true, editable: false)
    }

    @Test("at a web target the element is read again after the page's accessibility lag")
    func webSettle() async {
        // What the pointer's arrival set off shows in the page's tree only on the second read.
        let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        probe.onPointRead = { n in n == 1 ? Self.web("Archive account") : Self.web("Delete account") }
        let poster = RecordingPoster(probe: probe)
        let step = ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0)
        let clock = ContinuousClock()
        let start = clock.now
        let r = await InputActuator(poster: poster, probe: probe).perform(step, press: PressJudgement(judged: nil, approved: false, pid: 1))
        #expect(r == .aborted(.consequential))
        #expect(clock.now - start >= .milliseconds(80))
        #expect(!poster.events.contains { if case .mouseDown = $0 { true } else { false } })
        // Approved by Space, or unchanged: pressed after the second read.
        for (approved, later) in [(true, "Delete account"), (false, "Archive account")] {
            let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
            probe.onPointRead = { n in n == 1 ? Self.web("Archive account") : Self.web(later) }
            let r = await InputActuator(poster: RecordingPoster(probe: probe), probe: probe)
                .perform(step, press: PressJudgement(judged: nil, approved: approved, pid: 1))
            #expect(r == .completed(cursor: CGPoint(x: 600, y: 0)))
            #expect(probe.pointReadCount == 2)
        }
        // Outside a web page: read once, no wait.
        let native = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        native.simulatedPointFocus = InputFocus(pid: 1, window: "w" as CFString, field: "b" as CFString, recordable: true,
                                                name: "Export", role: "AXButton", editable: false)
        _ = await InputActuator(poster: RecordingPoster(probe: native), probe: native)
            .perform(step, press: PressJudgement(judged: nil, approved: false, pid: 1))
        #expect(native.pointReadCount == 1)
    }

    @Test("a takeover during a slow first read at a web target ends the press without a second read")
    func takeoverDuringSlowRead() async {
        let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        let latch = probe.latch
        probe.onPointRead = { _ in
            Thread.sleep(forTimeInterval: 0.1)  // longer than the settle
            latch.escape()
            return Self.web("Archive account")
        }
        let step = ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0)
        let r = await InputActuator(poster: RecordingPoster(probe: probe), probe: probe)
            .perform(step, press: PressJudgement(judged: nil, approved: false, pid: 1))
        #expect(r == .aborted(.escape))
        #expect(probe.pointReadCount == 1)
    }

    @Test("a takeover during a tick of the press check ends it without another read")
    func takeoverDuringTick() async {
        // A 20 ms tick; the takeover lands 5 ms into one (seventh Gemini review): in the wait for
        // the page's lag, and in the retries of an unreadable element.
        var config = InputActuator.Config()
        config.tick = 0.02
        config.webSettle = 0.005
        for unreadable in [false, true] {
            let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
            let latch = probe.latch
            probe.onPointRead = { n in
                if n == 1 { DispatchQueue.global().asyncAfter(deadline: .now() + 0.005) { latch.escape() } }
                return unreadable ? nil : Self.web("Archive account")
            }
            if unreadable { probe.unreadablePointReads = 50 }
            let step = ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0)
            let r = await InputActuator(poster: RecordingPoster(probe: probe), probe: probe, config: config)
                .perform(step, press: PressJudgement(judged: nil, approved: false, pid: 1))
            #expect(r == .aborted(.escape))
            #expect(probe.pointReadCount == 1, "unreadable \(unreadable)")
        }
    }

    @Test("a hand on the mouse while the press is judged stops it before any key goes down")
    func takeoverDuringPressCheck() async {
        for web in [false, true] {
            let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
            let latch = probe.latch
            probe.onPointRead = { _ in
                latch.escape()
                return web ? Self.web("Archive account") : nil
            }
            // Unreadable, as AX is for a moment: the retries stop at the takeover too.
            if !web { probe.unreadablePointReads = 50 }
            let poster = RecordingPoster(probe: probe)
            var step = ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0)
            step.modifiers = [.shift]
            let r = await InputActuator(poster: poster, probe: probe).perform(step, press: PressJudgement(judged: nil, approved: false, pid: 1))
            #expect(r == .aborted(.escape))
            #expect(poster.events.allSatisfy { if case .mouseMove = $0 { true } else { false } })
            #expect(probe.pointReadCount == 1)  // no retries and no second read after the takeover
        }
    }

    @Test("a refused click holds no modifier key while it is judged or after")
    func refusedClickHoldsNoKey() async {
        let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        probe.simulatedPointFocus = Self.text("Remove account")
        let poster = RecordingPoster(probe: probe)
        var step = ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0)
        step.modifiers = [.shift]
        let r = await InputActuator(poster: poster, probe: probe).perform(step, press: PressJudgement(judged: nil, approved: false, pid: 1))
        #expect(r == .aborted(.consequential))
        #expect(!poster.events.contains { if case .key = $0 { true } else { false } })
    }

    @Test("a safe autopilot click on a live Replace All waits for Space instead of failing at dispatch")
    func previewReadsReplace() async {
        let h = Harness()
        h.probe.simulatedPointFocus = InputFocus(pid: 1, window: "window" as CFString, field: "b" as CFString, recordable: true,
                                                 name: "Replace All", role: "AXButton", editable: false)
        h.deliver(previewJSON(plan: "w3", autoConfirm: true, risks: [.safe]))
        #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })
        #expect(h.sink.confirms.isEmpty)
    }

    @Test("during the glide, words that came under the point stop an unapproved press")
    func glideReadsTheWords() {
        let press = PressJudgement(judged: nil, approved: false, pid: 1)
        #expect(press.refusal(Self.text("Delete account")) != nil)
        #expect(press.refusal(Self.text("Export")) == nil)
        #expect(PressJudgement(judged: nil, approved: true, pid: 1).refusal(Self.text("Delete account")) == nil)
    }

    @Test("words that came under the point during the glide end the step as DESTRUCTIVE_NOT_CONFIRMED")
    func glideRefusalIsReportedAsDestructive() async {
        let h = Harness()
        h.probe.simulatedPointFocus = Self.text("Archive account")
        h.deliver(previewJSON(plan: "w4", autoConfirm: true, risks: [.safe]))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.actuator.outcome = .aborted(.consequential)  // the actuator's press check (SafetyTests)
        h.deliver(stepJSON(plan: "w4", step: "s1", confirmed: false))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        #expect(h.sink.results[0].errorCode == .destructiveNotConfirmed)
    }

    @Test("clicked names use the core's word list; typed text keeps the short one")
    func namedAndTypedWords() {
        for label in ["Remove account", "Discard draft", "Submit order", "Buy now", "Sending…", "Empty Trash", "Confirm payment"] {
            #expect(DestructiveGate.consequential(label: label, text: nil, key: nil), "\(label)")
        }
        for label in ["Toggle Replace", "Find and Replace…", "Empty area", "Display", "Export"] {
            #expect(!DestructiveGate.consequential(label: label, text: nil, key: nil), "\(label)")
        }
        #expect(!DestructiveGate.consequential(label: "Type text", text: "remove the duplicates", key: nil))
        #expect(DestructiveGate.consequential(label: "Type text", text: "rm -rf build", key: nil))
    }

    @Test("a click whose point turned into the text 'Delete account' is refused without Space")
    func dispatchReadsTheWords() async {
        let h = Harness()
        h.probe.simulatedPointFocus = Self.text("Export")
        h.deliver(previewJSON(plan: "w2", autoConfirm: true, risks: [.safe]))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.probe.simulatedPointFocus = Self.text("Delete account")
        h.deliver(stepJSON(plan: "w2", step: "s1", confirmed: false))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        #expect(h.sink.results[0].errorCode == .destructiveNotConfirmed && h.actuator.performed.isEmpty)
    }
}
