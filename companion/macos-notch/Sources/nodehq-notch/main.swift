import AppKit
import Foundation
import NodeHQNotchCore

enum CLIAction {
    case version
    case check
    case help
    case runGUI
}

func parseCLIAction(arguments: [String]) -> CLIAction {
    let args = Set(arguments.dropFirst())
    if args.contains("--version") || args.contains("-v") {
        return .version
    }
    if args.contains("--check") || args.contains("--dry-run") {
        return .check
    }
    if args.contains("--help") || args.contains("-h") {
        return .help
    }
    return .runGUI
}

func runCheckAndExit() -> Never {
    let config = NotchConfig.load()
    let semaphore = DispatchSemaphore(value: 0)
    let box = ResultBox()

    Task {
        let aggregator = TelemetryAggregator()
        let snapshot = await aggregator.collect(config: config)
        let summary = DryRunSummary(config: config, snapshot: snapshot)
        do {
            box.output = try summary.encodedJSON()
        } catch {
            box.error = error
        }
        semaphore.signal()
    }

    semaphore.wait()

    if let output = box.output {
        print(output)
        exit(0)
    } else {
        let message = box.error?.localizedDescription ?? "Unknown encoding error"
        FileHandle.standardError.write(Data("error: \(message)\n".utf8))
        exit(1)
    }
}

private final class ResultBox: @unchecked Sendable {
    var output: String?
    var error: Error?
}

func printUsage() {
    let usage = """
    \(NodeHQNotchVersion.versionLine) — Lightweight native macOS notch HUD for NodeHQ

    Usage:
      nodehq-notch             Launch the floating Glacier Liquid Glass notch HUD
      nodehq-notch --version   Print version and exit
      nodehq-notch --check     Run a single non-interactive telemetry snapshot as JSON and exit
      nodehq-notch --dry-run   Alias for --check
      nodehq-notch --help      Show this help message

    Environment variables (override saved UI settings):
      NODEHQ_URL               NodeHQ base URL (default: http://127.0.0.1:8840)
      NODEHQ_LLM_URL           Local LLM runtime URL (default: http://127.0.0.1:11435)
      NODEHQ_API_TOKEN         Optional Bearer token for NodeHQ API (memory only)
      NODEHQ_POLL_INTERVAL     Poll interval in seconds, 1-60 (default: 3)
      LLAMA_MODEL_ALIAS        Optional friendly name when llama-server loads a sha256 blob
    """
    print(usage)
}

switch parseCLIAction(arguments: CommandLine.arguments) {
case .version:
    print(NodeHQNotchVersion.versionLine)
    exit(0)
case .check:
    runCheckAndExit()
case .help:
    printUsage()
    exit(0)
case .runGUI:
    MainActor.assumeIsolated {
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.run()
    }
}
