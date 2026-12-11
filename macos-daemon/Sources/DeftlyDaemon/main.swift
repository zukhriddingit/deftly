import AppKit
import DeftlyKit

// Thin entry point: parse the mode, then either run a one-shot command or the agent.

switch CLI.parse(CommandLine.arguments) {
case .help:
    print(CLI.usage)
    exit(0)
case .invalid(let why):
    FileHandle.standardError.write(Data("\(why)\n\(CLI.usage)\n".utf8))
    exit(2)
case .selftest:
    exit(CLI.selftest())
case .emitFixtures(let dir):
    exit(CLI.emitFixtures(to: dir))
case .dumpObservation(let options):
    exit(await CLI.dumpObservation(options))
case .probeFocus(let points, let enableWebAX):
    let report = await FocusDiagnostics.report(points: points, enableWebAX: enableWebAX)
    let data = try JSONSerialization.data(withJSONObject: report, options: [.prettyPrinted, .sortedKeys])
    FileHandle.standardOutput.write(data + Data("\n".utf8))
    exit(0)
case .agent(let headless):
    let app = NSApplication.shared
    let delegate = DaemonApp(headless: headless)
    app.delegate = delegate
    withExtendedLifetime(delegate) {
        app.run()
    }
}
