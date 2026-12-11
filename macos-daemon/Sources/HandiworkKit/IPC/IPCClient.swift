import Foundation

/// WebSocket client to the core. Connects, reconnects forever with backoff (0.5 s doubling to 5 s),
/// and never crashes when the core is not running.
///
/// Events are delivered through `events`. Outgoing messages sent while disconnected are dropped
/// (the core re-learns state from `hello` on every connect).
public actor IPCClient {
    public enum Event: Sendable {
        case connected(UUID)
        case disconnected(reason: String)
        case message(Data)
    }

    public static let defaultURL = URL(string: "ws://127.0.0.1:18420/ws")!

    /// `HANDIWORK_WS_URL`, or the default.
    public static func urlFromEnvironment(_ env: [String: String] = ProcessInfo.processInfo.environment) -> URL {
        if let s = env["HANDIWORK_WS_URL"], let u = URL(string: s), let scheme = u.scheme, ["ws", "wss"].contains(scheme) {
            return u
        }
        return defaultURL
    }

    /// The URL as logs and the self-test may show it: the value of any `token` query item is
    /// replaced, so the core's API token (`HANDIWORK_WS_URL=...?token=...`) never reaches a log file.
    public static func redacted(_ url: URL) -> String {
        if var parts = URLComponents(url: url, resolvingAgainstBaseURL: false) {
            if let items = parts.queryItems {
                parts.queryItems = items.map {
                    $0.name.lowercased() == "token" ? URLQueryItem(name: $0.name, value: "redacted") : $0
                }
            }
            parts.fragment = nil
            if let shown = parts.string { return shown }
        }
        // Unparseable: show no query at all rather than risk the token.
        return "\(url.scheme ?? "ws")://\(url.host ?? "?")\(url.port.map { ":\($0)" } ?? "")\(url.path)"
    }

    /// Built anew for each attempt so setup can create or rotate the file while we wait.
    static func upgradeRequest(url: URL, environment: [String: String] = ProcessInfo.processInfo.environment,
                               home: URL = FileManager.default.homeDirectoryForCurrentUser) -> URLRequest? {
        guard var parts = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return nil }
        let loopback = ["127.0.0.1", "localhost", "[::1]", "::1"].contains(parts.percentEncodedHost?.lowercased() ?? "")
        var token = environment["HANDIWORK_API_TOKEN"]?.trimmingCharacters(in: .whitespacesAndNewlines)
        if token?.isEmpty == true { token = nil }
        if token == nil, loopback {
            let override = environment["HANDIWORK_CONFIG_DIR"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let directory: URL
            if override.isEmpty {
                directory = home.appendingPathComponent(".config/handiwork")
            } else if override == "~" || override.hasPrefix("~/") {
                directory = home.appendingPathComponent(String(override.dropFirst(2)))
            } else {
                directory = URL(fileURLWithPath: (override as NSString).expandingTildeInPath, isDirectory: true)
            }
            guard let line = try? String(contentsOf: directory.appendingPathComponent("token"), encoding: .utf8)
            else { return nil }
            token = line.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        guard let token, !token.isEmpty, token.rangeOfCharacter(from: .controlCharacters) == nil else { return nil }
        if let items = parts.percentEncodedQueryItems {
            let kept = items.filter { $0.name.removingPercentEncoding?.lowercased() != "token" }
            parts.percentEncodedQueryItems = kept.isEmpty ? nil : kept
        }
        parts.fragment = nil
        guard let endpoint = parts.url else { return nil }
        var request = URLRequest(url: endpoint)
        request.setValue(token, forHTTPHeaderField: "x-handiwork-token")
        return request
    }

    private var deliver: @MainActor @Sendable (Event) -> Void = { _ in }
    private var generation = UUID()
    public let url: URL
    private let session: URLSession
    private var backoff: Backoff
    private var task: URLSessionWebSocketTask?
    private var runner: Task<Void, Never>?
    public private(set) var isConnected = false
    public private(set) var connectAttempts = 0
    private let environment: @Sendable () -> [String: String]
    private let handshakeTimeout: Duration
    private let keepAliveInterval: Duration

    public init(url: URL, backoff: Backoff = Backoff(), handshakeTimeout: Duration = .seconds(3), keepAliveInterval: Duration = .seconds(10),
                environment: @escaping @Sendable () -> [String: String] = { ProcessInfo.processInfo.environment }) {
        self.environment = environment
        self.url = url
        self.backoff = backoff
        self.handshakeTimeout = handshakeTimeout
        self.keepAliveInterval = keepAliveInterval
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 3600
        config.timeoutIntervalForResource = .infinity
        config.waitsForConnectivity = false
        session = URLSession(configuration: config)
    }

    public func start(deliver: @escaping @MainActor @Sendable (Event) -> Void = { _ in }) {
        guard runner == nil else { return }
        self.deliver = deliver
        runner = Task { await self.runLoop() }
    }

    public func stop() async {
        runner?.cancel()
        runner = nil
        task?.cancel(with: .goingAway, reason: nil)
        task = nil
        if isConnected {
            isConnected = false
            await deliver(.disconnected(reason: "stopped"))
        }
    }

    /// Sends one text frame. Returns false when not connected or the send failed.
    @discardableResult
    public func send(_ data: Data, generation expected: UUID? = nil) async -> Bool {
        guard expected == nil || expected == generation, isConnected, let task, let text = String(data: data, encoding: .utf8) else { return false }
        do {
            try await task.send(.string(text))
            return true
        } catch {
            task.cancel(with: .abnormalClosure, reason: nil)
            return false
        }
    }

    public func failConnection(_ expected: UUID) {
        if generation == expected { task?.cancel(with: .abnormalClosure, reason: nil) }
    }

    private func runLoop() async {
        var reportedMissingToken = false
        while !Task.isCancelled {
            connectAttempts += 1
            guard let request = Self.upgradeRequest(url: url, environment: environment()) else {
                if !reportedMissingToken {
                    HandiworkLog.info("Waiting for a usable Handiwork API token to connect")
                    reportedMissingToken = true
                }
                try? await Task.sleep(for: .seconds(backoff.next()))
                continue
            }
            let t = session.webSocketTask(with: request)
            t.maximumMessageSize = 64 * 1024 * 1024
            task = t
            t.resume()
            if await Self.ping(t, timeout: handshakeTimeout) {
                isConnected = true
                backoff.reset()
                generation = UUID()
                await deliver(.connected(generation))
                let keepAlive = Task { [keepAliveInterval] in
                    while !Task.isCancelled {
                        try? await Task.sleep(for: keepAliveInterval)
                        if Task.isCancelled { break }
                        if !(await Self.ping(t, timeout: .seconds(5))) {
                            t.cancel(with: .abnormalClosure, reason: nil)
                            break
                        }
                    }
                }
                let reason = await receiveLoop(t)
                keepAlive.cancel()
                isConnected = false
                await deliver(.disconnected(reason: reason))
            }
            t.cancel(with: .goingAway, reason: nil)
            if task === t { task = nil }
            if Task.isCancelled { break }
            try? await Task.sleep(for: .seconds(backoff.next()))
        }
    }

    private func receiveLoop(_ t: URLSessionWebSocketTask) async -> String {
        while !Task.isCancelled {
            do {
                switch try await t.receive() {
                case .string(let s): await deliver(.message(Data(s.utf8)))
                case .data(let d): await deliver(.message(d))
                @unknown default: break
                }
            } catch {
                return error.localizedDescription
            }
        }
        return "cancelled"
    }

    /// Sends a ping and waits for the pong, at most `timeout`. Whichever comes first (pong, error
    /// or timeout) resumes the continuation exactly once; on timeout the task is cancelled.
    private static func ping(_ t: URLSessionWebSocketTask, timeout: Duration) async -> Bool {
        let once = OnceFlag()
        return await withCheckedContinuation { (cont: CheckedContinuation<Bool, Never>) in
            let timer = Task {
                try? await Task.sleep(for: timeout)
                if once.claim() == false {
                    t.cancel(with: .goingAway, reason: nil)
                    cont.resume(returning: false)
                }
            }
            t.sendPing { error in
                if once.claim() == false {
                    timer.cancel()
                    cont.resume(returning: error == nil)
                }
            }
        }
    }
}

/// A tiny thread-safe flag: the first `claim()` returns false, every later one returns true.
final class OnceFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var claimed = false

    func claim() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        let was = claimed
        claimed = true
        return was
    }
}
