import Foundation

enum Paths {
    static let programDirectory = URL(fileURLWithPath: "/Library/Application Support/KidPCMonitor", isDirectory: true)
    static let dataDirectory = programDirectory.appendingPathComponent("data", isDirectory: true)
    static let executable = programDirectory.appendingPathComponent("kidpc-monitor")
    static let policy = dataDirectory.appendingPathComponent("policy.json")
    static let state = dataDirectory.appendingPathComponent("state.json")
    static let secret = dataDirectory.appendingPathComponent("agent.secret")
    static let deviceID = dataDirectory.appendingPathComponent("device.id")
    static let serverURL = dataDirectory.appendingPathComponent("server.url")
    static let commandResults = dataDirectory.appendingPathComponent("command_results.json")
    static let helperCommands = dataDirectory.appendingPathComponent("helper_commands.jsonl")
    static let events = dataDirectory.appendingPathComponent("events.jsonl")
    static let uninstallHash = dataDirectory.appendingPathComponent("uninstall.sha256")
}
