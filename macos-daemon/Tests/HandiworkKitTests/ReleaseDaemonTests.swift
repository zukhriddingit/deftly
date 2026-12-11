import AppKit
import Foundation
@testable import HandiworkDaemon
@testable import HandiworkKit
import Testing

@Suite("Daemon release contracts")
struct ReleaseDaemonTests {
    @Test("only one of the 32 confirmation combinations permits autopilot", arguments: 0..<32)
    func ceiling(_ mask: Int) {
        let requested = mask & 1 != 0
        let allowed = mask & 2 != 0
        let destructive = mask & 4 != 0
        let sensitive = mask & 8 != 0
        let notice = mask & 16 != 0
        let step = PlanStep(stepID: "step", index: 1, action: .click, label: "Choose",
                            riskLevel: destructive ? .destructive : .safe)
        let preview = FlightPathPreviewPayload(planID: "plan", source: .compiledSkill, autoConfirm: requested,
                                               steps: [step], notice: notice ? "Site changed" : "")
        let policy = ConfirmationPolicy.decide(preview, autopilotAllowed: allowed,
                                               frontmostBundleID: sensitive ? "com.apple.Terminal" : "com.apple.Safari")
        let expected: ConfirmationPolicy
        if destructive { expected = .awaitUser(.destructive) }
        else if !allowed { expected = .awaitUser(.autopilotOff) }
        else if sensitive { expected = .awaitUser(.sensitiveApp) }
        else if notice { expected = .awaitUser(.notice) }
        else if !requested { expected = .awaitUser(.autopilotOff) }
        else { expected = .autoConfirm(delay: 0.4) }
        #expect(policy == expected)
    }

    @Test("the release sensitive app list covers terminals, credential stores and System Settings")
    func sensitiveApps() {
        #expect(ConfirmationPolicy.isSensitive("com.apple.KeychainAccess"))
        #expect(ConfirmationPolicy.sensitiveBundleIDs == [
            "com.apple.Terminal", "com.googlecode.iterm2", "dev.warp.Warp-Stable", "com.mitchellh.ghostty",
            "net.kovidgoyal.kitty", "io.alacritty", "com.github.wez.wezterm", "com.1password.1password",
            "com.agilebits.onepassword7", "com.bitwarden.desktop", "com.apple.keychainaccess",
            "com.apple.Passwords", "com.apple.systempreferences",
            "org.keepassxc.keepassxc", "com.apple.DiskUtility", "com.apple.ActivityMonitor",
        ])
    }

    @MainActor @Test("a decoded notice and sensitive app appear on the manual confirmation bar")
    func noticeBar() {
        let h = Harness()
        h.observer.frontmostApp = ("com.apple.Terminal", "Terminal")
        let notice = "Learned on https://example.org; this page is unknown"
        h.deliver(previewJSON(autoConfirm: true).replacingOccurrences(of: #""steps":"#,
                                                                   with: #""notice":"\#(notice)","steps":"#))
        #expect(h.overlay.confirmBar?.automatic == false)
        #expect(h.overlay.confirmBar?.message.contains(notice) == true)
        #expect(h.overlay.confirmBar?.message.contains("Terminal is a sensitive app") == true)
        #expect(h.hotkeys.registered == [.space, .escape])
        h.pressSpace()
        #expect(h.sink.confirms.last?.reason == .space)
        #expect(h.sink.confirms.last?.heldFor == .sensitiveApp)
    }

    @MainActor @Test("autopilot rechecks a changed preference or frontmost app before approval", arguments: [true, false])
    func recheck(_ changePreference: Bool) async {
        let h = Harness { $0.physicalSpaceWindow = 5 }
        h.deliver(previewJSON(autoConfirm: true))
        #expect(h.overlay.confirmBar?.automatic == true)
        h.probe.latch.spaceKeyDown(pid: 0, state: 1, at: h.clock.now())
        if changePreference { h.preference.autopilotAllowed = false }
        else { h.observer.frontmostApp = ("com.apple.Passwords", "Passwords") }
        #expect(await h.waitUntil { h.hotkeys.registered.contains(.space) })
        #expect(h.overlay.confirmBar?.automatic == false)
        h.core.hotkeyPressed(.space)  // the countdown key cannot back this hotkey
        #expect(h.sink.confirms.isEmpty)
        h.pressSpace()
        #expect(h.sink.confirms.last?.heldFor == .changed)
    }

    @MainActor @Test("autopilot reads the defaults key at decision time and defaults to off")
    func defaultsPreference() throws {
        let defaults = try #require(UserDefaults(suiteName: UUID().uuidString))
        #expect(!defaults.autopilotAllowed)
        defaults.setVolatileDomain(["autopilotAllowed": true], forName: UserDefaults.argumentDomain)
        #expect(defaults.autopilotAllowed)
        defaults.setVolatileDomain(["autopilotAllowed": false], forName: UserDefaults.argumentDomain)
        #expect(!defaults.autopilotAllowed)
    }

    @MainActor @Test("daemon invocations read the current preference even before the next settings poll")
    func invokePreference() async {
        let h = Harness()
        for allowed in [false, true] {
            h.preference.autopilotAllowed = allowed
            await h.core.invoke(mode: .act, prompt: "test")
            guard case .userInvoke(let invoke) = h.sink.messages("user_invoke").last?.message else {
                Issue.record("missing user_invoke")
                return
            }
            #expect(invoke.autopilot == allowed)
        }
    }

    @MainActor @Test("permission grants start both taps once, request relaunch, and update hello on each change")
    func permissionChanges() {
        let h = Harness(trusted: false, screenRecording: false)
        var tapStarts = 0
        h.core.startInputTaps = { tapStarts += 1 }
        h.core.refreshLocalState()
        #expect(tapStarts == 0)
        #expect(!h.core.needsScreenRecordingRelaunch)
        h.permissions.axTrusted = true
        h.core.refreshLocalState()
        h.core.refreshLocalState()
        #expect(tapStarts == 1)
        h.permissions.screenCaptureOK = true
        h.core.refreshLocalState()
        #expect(h.core.needsScreenRecordingRelaunch)
        h.preference.autopilotAllowed = false
        h.core.refreshLocalState()
        h.core.refreshLocalState()
        let hellos = h.sink.sent.compactMap { if case .hello(let p) = $0.message { p } else { nil as HelloPayload? } }
        #expect(hellos.map(\.axTrusted) == [true, true, true])
        #expect(hellos.map(\.screenCaptureOK) == [false, true, true])
        #expect(hellos.map(\.autopilotAllowed) == [true, true, false])
        #expect(tapStarts == 1)
    }

    @MainActor @Test("the detached status menu exposes Handiwork, both permissions, relaunch, and the autopilot checkmark")
    func statusMenu() {
        let h = Harness(trusted: false, screenRecording: false)
        h.preference.autopilotAllowed = false
        let button = NSButton()
        let menu = NSMenu()
        let controller = StatusItemController(core: h.core, shortcuts: HotkeySettings(), button: button, menu: menu)
        let toggle = "Autopilot: run safe steps without Space"
        let relaunch = "Relaunch Handiwork to finish setup"
        #expect(menu.item(withTitle: toggle)?.state == .off)
        #expect(menu.item(withTitle: "Quit Handiwork")?.action != nil)
        #expect(button.accessibilityLabel()?.contains("Handiwork") == true)
        #expect(menu.item(withTitle: "Accessibility: missing") != nil)
        #expect(menu.item(withTitle: "Screen Recording: missing") != nil)
        #expect(menu.item(withTitle: "Open Accessibility Settings…")?.action != nil)
        #expect(menu.item(withTitle: "Open Screen Recording Settings…")?.action != nil)
        #expect(menu.item(withTitle: relaunch) == nil)
        h.preference.autopilotAllowed = true
        h.permissions.axTrusted = true
        h.permissions.screenCaptureOK = true
        h.core.refreshLocalState()
        controller.refresh()
        #expect(menu.item(withTitle: toggle)?.state == .on)
        #expect(menu.item(withTitle: "Accessibility: granted") != nil)
        #expect(menu.item(withTitle: "Screen Recording: granted") != nil)
        #expect(menu.item(withTitle: relaunch)?.action != nil)
    }

    @Test("origin parsing ignores the page path, query and fragment")
    func origins() {
        let cases: [(String?, String?)] = [
            ("https://app.example.com/items?filter[status]=open", "https://app.example.com"),
            ("https://en.wikipedia.org/wiki/Café", "https://en.wikipedia.org"),
            ("https://good.example/\u{0301}@evil.example", "https://good.example"),
            ("https://a.example/x|y", "https://a.example"),
            ("https://a.example/#/route{1}", "https://a.example"),
            ("hTtPs://Example.org:8443", "https://example.org:8443"),
            ("https://name:password@example.org/path?q=private#section", "https://example.org"),
            ("http://[::1]:8080/page", "http://[::1]:8080"),
            ("HTTP://[2001:DB8::1]:80", "http://[2001:db8::1]"),
            ("https://A.example:443", "https://a.example"),
            ("https://xn--caf-dma.example:65535", "https://xn--caf-dma.example:65535"),
            ("https://good.example.evil.example", "https://good.example.evil.example"),
            ("https://user:pw@evil.example@good.example/", nil),
            ("https://bad host/", nil), ("https://tab\thost", nil), ("https://h%41", nil),
            ("javascript:alert(1)", nil), ("file:///file", nil), ("https:///path", nil),
            ("https://example.org:0", nil), ("https://example.org:70000", nil),
            ("https://host:", nil), ("https://[invalid]", nil), ("https://café.example", nil),
            ("https://" + String(repeating: "x", count: 293), nil), (nil, nil),
        ]
        for (input, expected) in cases { #expect(PageOrigin.extract(input) == expected) }
    }

    @Test("full and origin-only walks choose the largest visible page with a readable HTTP origin")
    func mainPage() {
        func area(_ url: String, _ size: Int, hidden: Bool = false) -> FixtureElement {
            FixtureElement(.init(role: "AXWebArea", title: url,
                                 frame: CGRect(x: 0, y: 0, width: size, height: size), hidden: hidden))
        }
        let pages = [area("chrome://settings", 900), area("https://sidebar.example", 20),
                     area("https://hidden.example", 800, hidden: true), area("https://zero.example", 0),
                     area("https://main.example", 500)]
        let offscreen = FixtureElement(.init(role: "AXWebArea", title: "https://offscreen.example",
                                             frame: CGRect(x: 1200, y: 800, width: 900, height: 900)))
        let window = FixtureElement(.init(role: "AXWindow", frame: CGRect(x: 0, y: 0, width: 800, height: 600)),
                                    [offscreen] + pages)
        for originOnly in [true, false] {
            let page = WindowPage.read(window, windowSnapshot: window.snap, maxDepth: 6, maxNodes: 100, originOnly: originOnly)
            #expect(page.origin == "https://main.example")
        }
        // The normal walk spends its visit budget reading siblings before descending.
        let noise = Array(repeating: FixtureElement(.init(role: "AXButton")), count: 205)
        let crowded = FixtureElement(window.snap, noise + pages)
        let page = WindowPage.read(crowded, windowSnapshot: crowded.snap, maxDepth: 2, maxNodes: 1, originOnly: false)
        #expect(page.tree.truncated && page.tree.nodes.count == 1)
        #expect(page.origin == "https://main.example")
    }

    @Test("only the visible area of a top-level page counts", arguments: [true, false])
    func nestedPages(originOnly: Bool) {
        let windowFrame = CGRect(x: 50, y: 50, width: 800, height: 600)
        func area(_ url: String, frame: CGRect, children: [FixtureElement] = []) -> FixtureElement {
            FixtureElement(.init(role: "AXWebArea", title: url, frame: frame), children)
        }
        func read(_ children: [FixtureElement], frame: CGRect? = nil) -> (tree: AXTreeBuilder.Result, origin: String?) {
            let window = FixtureElement(.init(role: "AXWindow", frame: frame), children)
            return WindowPage.read(window, windowSnapshot: window.snap, maxDepth: 10, maxNodes: 100,
                                   originOnly: originOnly)
        }
        let pixel = area("https://target.example", frame: CGRect(x: 100, y: 100, width: 1, height: 1))
        let blank = area("about:blank", frame: windowFrame, children: [pixel])
        #expect(read([blank], frame: windowFrame).origin == nil)

        let oversized = area("https://iframe.example", frame: CGRect(x: 0, y: 0, width: 3000, height: 3000))
        let main = area("https://main.example", frame: windowFrame.insetBy(dx: 100, dy: 100), children: [oversized])
        let sliver = area("https://sidebar.example", frame: CGRect(x: 849, y: 50, width: 3000, height: 3000))
        let result = read([sliver, main], frame: windowFrame)
        #expect(result.origin == "https://main.example")
        if !originOnly {
            #expect(result.tree.nodes.contains { $0.title == "https://iframe.example" })
        }
        #expect(read([main]).origin == nil)
    }

    @Test("a browser's own pages have a site; pages a website can fill have none")
    func browserPages() {
        let cases: [(String?, PageSite)] = [
            ("https://a.example/x?q#f", .web("https://a.example")),
            ("chrome://settings/appearance?x#y", .browser("chrome://settings")),
            ("EDGE://Settings/", .browser("edge://settings")), ("arc://extensions", .browser("arc://extensions")),
            ("about:preferences#privacy", .browser("about:preferences")), ("About:Config", .browser("about:config")),
            ("about:blank", .none), ("about:blank#x", .none), ("about:blank?x", .none), ("about://blank", .none),
            ("about:srcdoc", .none), ("about:reader?url=https://evil.example", .none),
            ("data:text/html,<b>Settings</b>", .none), ("blob:https://evil.example/1-2", .none),
            ("file:///tmp/page.html", .none), ("chrome-extension://abc/popup.html", .none),
            ("devtools://devtools/bundled/inspector.html", .none), ("chrome-untrusted://print/", .none),
            ("view-source:https://a.example", .none), ("javascript:alert(1)", .none),
            ("chrome://", .none), ("chrome://sett ings", .none), ("chrome://séttings", .none),
            ("chrome://" + String(repeating: "x", count: 101), .none), ("", .none), (nil, .none),
        ]
        for (input, expected) in cases { #expect(PageOrigin.classify(input) == expected, "\(input ?? "nil")") }
    }

    @Test("a window's site: web pages first, then no site if a siteless page shows, then browser pages",
          arguments: [true, false])
    func windowSiteOrder(originOnly: Bool) {
        let frame = CGRect(x: 0, y: 0, width: 800, height: 600)
        func area(_ url: String?, _ size: CGFloat) -> FixtureElement {
            FixtureElement(.init(role: "AXWebArea", title: url, frame: CGRect(x: 0, y: 0, width: size, height: size)))
        }
        func site(_ pages: [FixtureElement]) -> String? {
            let window = FixtureElement(.init(role: "AXWindow", frame: frame), pages)
            return WindowPage.read(window, windowSnapshot: window.snap, maxDepth: 6, maxNodes: 100,
                                   originOnly: originOnly).origin
        }
        #expect(site([area("chrome://settings/people", 600)]) == "chrome://settings")
        #expect(site([area("about:preferences", 600)]) == "about:preferences")
        // A side panel of the browser's own (Reading list) does not change it; the larger page wins.
        #expect(site([area("chrome://read-later.top-chrome", 200), area("chrome://settings", 500)]) == "chrome://settings")
        // A page a website filled, or one whose address cannot be read, next to a browser page: no site.
        #expect(site([area("chrome://settings", 600), area("about:blank", 100)]) == nil)
        #expect(site([area("chrome://settings", 600), area(nil, 100)]) == nil)
        // An http(s) page still wins over both, as before.
        #expect(site([area("about:blank", 600), area("chrome://settings", 500), area("https://a.example", 50)])
                == "https://a.example")
    }

    @Test("a click in a browser page takes that page's site")
    func clickInBrowserPage() {
        let button = FixtureElement(.init(role: "AXButton", title: "Appearance"))
        let path = [FixtureElement(.init(role: "AXGroup")), FixtureElement(.init(role: "AXWebArea", title: "chrome://settings/appearance")),
                    FixtureElement(.init(role: "AXWindow"))]
        var parents = path.makeIterator()
        let hit = AXHit.read(button, pid: 1, includePage: true, parent: { _ in parents.next() })
        #expect(hit.targetPage.origin(window: "https://other.example") == "chrome://settings")
        var blank = [FixtureElement(.init(role: "AXWebArea", title: "about:blank")), FixtureElement(.init(role: "AXWindow"))].makeIterator()
        let siteless = AXHit.read(button, pid: 1, includePage: true, parent: { _ in blank.next() })
        #expect(siteless.targetPage.origin(window: "chrome://settings") == nil)
    }

    @Test("a sidebar's DOM cannot exhaust the bounded page search", arguments: [true, false])
    func crowdedSidebar(originOnly: Bool) {
        let frame = CGRect(x: 0, y: 0, width: 600, height: 600)
        let dom = Array(repeating: FixtureElement(.init(role: "AXStaticText")), count: 600)
        let sidebar = FixtureElement(.init(role: "AXWebArea", title: "https://sidebar.example",
                                          frame: frame.insetBy(dx: 250, dy: 0)), dom)
        let main = FixtureElement(.init(role: "AXWebArea", title: "https://main.example", frame: frame))
        let window = FixtureElement(.init(role: "AXWindow", frame: frame),
                                    [sidebar, FixtureElement(.init(role: "AXGroup"), [main])])
        let page = WindowPage.read(window, windowSnapshot: window.snap, maxDepth: 2, maxNodes: 1, originOnly: originOnly)
        #expect(page.origin == "https://main.example")
    }

    @Test("origin-only reads retry after enabling web accessibility")
    func retryOrigin() {
        var reads = 0
        let result = settleAfterWake(originOnly: true) {
            reads += 1
            var tree = AXTree(bundleID: "browser", appName: nil, pid: nil, windowTitle: nil,
                              windowFrame: nil, nodes: [], truncated: false)
            if reads == 2 { tree.pageOrigin = "https://main.example" }
            return tree
        }
        #expect(reads == 2 && result.pageOrigin != nil)
    }

    @MainActor @Test("an unidentified front app waits for Space")
    func unknownApp() {
        let h = Harness()
        h.observer.frontmostApp = nil
        h.deliver(previewJSON(autoConfirm: false))
        h.pressSpace()
        #expect(h.sink.confirms.last?.heldFor == .unknownApp)
    }

    @Test("upgrade requests reread the token in precedence order and preserve unrelated query items")
    func upgradeRequests() throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let directory = home.appendingPathComponent(".config/handiwork")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let url = try #require(URL(string: "ws://localhost:18420/ws?to%6ben=ignored&k=a%26b&TOKEN=x#unused"))
        let file = directory.appendingPathComponent("token")
        func request(_ env: [String: String] = [:]) -> URLRequest? {
            IPCClient.upgradeRequest(url: url, environment: env, home: home)
        }
        #expect(request() == nil)
        let first = UUID().uuidString
        let second = UUID().uuidString
        try (first + "\n").write(to: file, atomically: true, encoding: .utf8)
        let upgrade = try #require(request())
        let fileUsed = upgrade.value(forHTTPHeaderField: "x-handiwork-token") == first
        #expect(fileUsed)
        #expect(upgrade.url?.absoluteString == "ws://localhost:18420/ws?k=a%26b")
        #expect(upgrade.value(forHTTPHeaderField: "Origin") == nil)
        try second.write(to: file, atomically: true, encoding: .utf8)
        for path in ["", "  ", " ~/.config/handiwork "] {
            let usesDefault = request(["HANDIWORK_CONFIG_DIR": path])?.value(forHTTPHeaderField: "x-handiwork-token") == second
            #expect(usesDefault)
        }
        for (host, local) in [("[::1]", true), ("127.0.0.1", true), ("localhost.example", false),
                              ("192.168.64.1", false)] {
            let endpoint = try #require(URL(string: "ws://" + host + "/ws"))
            let req = IPCClient.upgradeRequest(url: endpoint, environment: [:], home: home)
            if local {
                let fileUsed = req?.value(forHTTPHeaderField: "x-handiwork-token") == second
                #expect(fileUsed)
            } else {
                #expect(req == nil)
            }
            let remote = IPCClient.upgradeRequest(url: endpoint, environment: ["HANDIWORK_API_TOKEN": first], home: home)
            let overrideUsed = remote?.value(forHTTPHeaderField: "x-handiwork-token") == first
            #expect(overrideUsed)
        }
        let rotated = request()?.value(forHTTPHeaderField: "x-handiwork-token") == second
        #expect(rotated)
        let overridden = request(["HANDIWORK_API_TOKEN": first])?.value(forHTTPHeaderField: "x-handiwork-token") == first
        #expect(overridden)
        let custom = ["HANDIWORK_CONFIG_DIR": home.path]
        #expect(request(custom) == nil)
        try first.write(to: home.appendingPathComponent("token"), atomically: true, encoding: .utf8)
        let customUsed = request(custom)?.value(forHTTPHeaderField: "x-handiwork-token") == first
        #expect(customUsed)
    }
}

extension FixtureElement: PageTreeElement {
    public func originSnapshot() -> AXElementSnapshot { snap }
    public func webURL() -> String? { snap.title }
    public func children(limit: Int) -> [FixtureElement] { Array(kids.prefix(limit)) }
}
