import CoreGraphics
import Foundation

/// Options for `--dump-observation`.
public struct DumpOptions: Sendable, Equatable {
    public enum Target: Sendable, Equatable {
        case frontmost
        case bundle(String)
        case pid(Int32)
    }

    public var include: Set<ObserveInclude> = Set(ObserveInclude.allCases)
    public var target: Target = .frontmost
    public var maxDepth = ObserveRequestPayload.defaultMaxDepth
    public var maxNodes = ObserveRequestPayload.defaultMaxNodes
    /// Print counts only (no titles, values or images), safe to run against whatever is open.
    public var summary = false
    /// Also set `AXManualAccessibility` on the app before dumping (writes to that app).
    public var enableWebAX = false
    /// Number of dumps, `intervalMs` apart (the web tree of Chromium arrives asynchronously).
    public var repeatCount = 1
    public var intervalMs = 1000

    public init() {}
}

/// Command-line modes. Pure parsing, so it can be tested.
public enum DaemonArguments {
    public enum Mode: Sendable, Equatable {
        case agent(headless: Bool)
        case selftest
        case emitFixtures(String)
        case dumpObservation(DumpOptions)
        /// Diagnostics: what the typing and click checks read, with AX error codes and timings.
        case probeFocus(points: [CGPoint], enableWebAX: Bool)
        case help
        case invalid(String)
    }

    public static let usage = """
    usage: HandiworkDaemon [--no-overlay | --selftest | --emit-fixtures DIR | --dump-observation [options]]
      (no flags)            run the menu-bar agent
      --no-overlay          run headless: no panels, no status item
      --selftest            print permissions, screens and hotkeys as JSON, exit 0
      --emit-fixtures DIR   write one example JSON per outgoing message type, exit 0
      --dump-observation    print one observation envelope, exit 0 (read-only by default)
        --bundle ID | --pid N   inspect this app instead of the frontmost one (not brought to front)
        --include LIST          ax_tree,window,crop (default: all three)
        --max-depth N           tree depth limit (default \(ObserveRequestPayload.defaultMaxDepth))
        --max-nodes N           tree node limit (default \(ObserveRequestPayload.defaultMaxNodes))
        --summary               print counts only: no titles, values or images
        --enable-web-ax         set AXManualAccessibility on the app first (writes to that app)
        --repeat N              dump N times (default 1)
        --interval-ms N         wait between repeats (default 1000)
      --probe-focus         print what the focus and click checks read (AX errors, timings), exit 0
        --at X,Y                also probe this point (repeatable)
        --enable-web-ax         set AXManualAccessibility on the frontmost app first, then probe again
    """

    public static func parse(_ args: [String]) -> Mode {
        var it = args.dropFirst().makeIterator()
        var mode: Mode = .agent(headless: false)
        var dump = DumpOptions()
        var wantsDump = false
        var wantsProbe = false
        var points: [CGPoint] = []
        var dumpOnly: [String] = []

        func positiveInt(_ value: String?, max: Int) -> Int? {
            guard let value, let n = Int(value), n >= 1, n <= max else { return nil }
            return n
        }

        while let a = it.next() {
            switch a {
            case "--selftest": mode = .selftest
            case "--emit-fixtures":
                guard let dir = it.next() else { return .invalid("--emit-fixtures needs a directory") }
                mode = .emitFixtures(dir)
            case "--dump-observation": wantsDump = true
            case "--probe-focus": wantsProbe = true
            case "--at":
                let parts = (it.next() ?? "").split(separator: ",").compactMap { Double($0) }
                guard parts.count == 2 else { return .invalid("--at needs X,Y in points") }
                points.append(CGPoint(x: parts[0], y: parts[1]))
            case "--no-overlay": mode = .agent(headless: true)
            case "-h", "--help": return .help
            case "--include":
                dumpOnly.append(a)
                guard let list = it.next() else { return .invalid("--include needs a list like ax_tree,window,crop") }
                var set = Set<ObserveInclude>()
                for part in list.split(separator: ",") {
                    guard let v = ObserveInclude(rawValue: String(part)) else { return .invalid("unknown --include value '\(part)'") }
                    set.insert(v)
                }
                dump.include = set
            case "--bundle":
                dumpOnly.append(a)
                guard let id = it.next(), !id.isEmpty, !id.hasPrefix("--") else { return .invalid("--bundle needs a bundle id") }
                guard dump.target == .frontmost else { return .invalid("use only one of --bundle and --pid") }
                dump.target = .bundle(id)
            case "--pid":
                dumpOnly.append(a)
                guard let v = it.next(), let p = Int32(v), p > 0 else { return .invalid("--pid needs a process id") }
                guard dump.target == .frontmost else { return .invalid("use only one of --bundle and --pid") }
                dump.target = .pid(p)
            case "--max-depth":
                dumpOnly.append(a)
                guard let n = positiveInt(it.next(), max: 200) else { return .invalid("--max-depth needs an integer from 1 to 200") }
                dump.maxDepth = n
            case "--max-nodes":
                dumpOnly.append(a)
                guard let n = positiveInt(it.next(), max: 20000) else { return .invalid("--max-nodes needs an integer from 1 to 20000") }
                dump.maxNodes = n
            case "--repeat":
                dumpOnly.append(a)
                guard let n = positiveInt(it.next(), max: 20) else { return .invalid("--repeat needs an integer from 1 to 20") }
                dump.repeatCount = n
            case "--interval-ms":
                dumpOnly.append(a)
                guard let n = positiveInt(it.next(), max: 60000) else { return .invalid("--interval-ms needs an integer from 1 to 60000") }
                dump.intervalMs = n
            case "--summary":
                dumpOnly.append(a)
                dump.summary = true
            case "--enable-web-ax":
                dumpOnly.append(a)
                dump.enableWebAX = true
            default: return .invalid("unknown argument '\(a)'")
            }
        }
        if wantsProbe {
            guard !wantsDump, dumpOnly.allSatisfy({ $0 == "--enable-web-ax" }) else {
                return .invalid("--probe-focus takes only --at and --enable-web-ax")
            }
            return .probeFocus(points: points, enableWebAX: dump.enableWebAX)
        }
        if !points.isEmpty { return .invalid("--at only works with --probe-focus") }
        if wantsDump { return .dumpObservation(dump) }
        if let flag = dumpOnly.first { return .invalid("\(flag) only works with --dump-observation") }
        return mode
    }
}
