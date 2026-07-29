import Foundation
import KidPCMonitorCore

enum AgentRuntime {
    static let version = "0.4.8"
    private static let maximumHelperCommandBytes = 256 * 1024
    private static let maximumEventLogBytes = 1024 * 1024

    static func run(pollSeconds: Int = 5) async throws -> Never {
        let core = try makeCore()
        let parent = try requiredString(Paths.serverURL)
        guard let serverURL = URL(string: parent) else { throw RuntimeError.invalidServerURL }
        guard let secret = Data(hex: try requiredString(Paths.secret)) else { throw RuntimeError.invalidSecret }
        let poller = try AgentPoller(
            serverURL: serverURL,
            deviceID: try requiredString(Paths.deviceID),
            secret: secret,
            agentVersion: version,
            architecture: architecture(),
            statusProvider: { try core.status() },
            commandHandler: { try core.handleCommand($0) },
            updateHandler: BinaryUpdater.apply,
            timeSyncHandler: core.synchronizeTime,
            resultURL: Paths.commandResults
        )
        var nextPollUptime: TimeInterval = 0
        var lastError = ""
        while true {
            if !core.hasTrustedTime, ContinuousUptime.now() >= nextPollUptime {
                do {
                    try await poller.synchronizeTime()
                    lastError = ""
                } catch {
                    let value = String(describing: error)
                    if value != lastError { logEvent("agent.time_sync_failed", ["error": .string(value)]) }
                    lastError = value
                    nextPollUptime = ContinuousUptime.now() + TimeInterval(pollSeconds)
                }
            }
            do { try core.tick() }
            catch { logEvent("agent.tick_failed", ["error": .string(String(describing: error))]) }
            if core.hasTrustedTime, ContinuousUptime.now() >= nextPollUptime {
                do {
                    guard let now = core.trustedUnixTime() else { throw ServiceError.untrustedTime }
                    _ = try await poller.pollOnce(now: now)
                    lastError = ""
                } catch {
                    let value = String(describing: error)
                    if value != lastError { logEvent("agent.poll_failed", ["error": .string(value)]) }
                    lastError = value
                }
                nextPollUptime = ContinuousUptime.now() + TimeInterval(pollSeconds)
            }
            try await Task.sleep(nanoseconds: 1_000_000_000)
        }
    }

    static func makeCore() throws -> KidServiceCore {
        try KidServiceCore(
            policyURL: Paths.policy,
            stateURL: Paths.state,
            usernameProvider: SystemCommands.currentInteractiveUsername,
            helperSender: appendHelperCommand,
            helperClearer: { try Data().write(to: Paths.helperCommands, options: .atomic) },
            sessionLocker: SystemCommands.lockActiveSession,
            shutdownSender: SystemCommands.scheduleShutdown,
            eventLogger: { type, value in logEvent(type, value.objectValue ?? [:]) },
            requireTrustedTime: true
        )
    }

    private static func appendHelperCommand(_ message: JSONValue) throws {
        try FileManager.default.createDirectory(at: Paths.dataDirectory, withIntermediateDirectories: true)
        let line = try CanonicalJSON.data(for: message) + Data([0x0a])
        let attributes = try? FileManager.default.attributesOfItem(atPath: Paths.helperCommands.path)
        let currentSize = (attributes?[.size] as? NSNumber)?.intValue ?? 0
        if currentSize + line.count > maximumHelperCommandBytes {
            try AtomicFile.write(line, to: Paths.helperCommands)
        } else {
            if !FileManager.default.fileExists(atPath: Paths.helperCommands.path) {
                _ = FileManager.default.createFile(atPath: Paths.helperCommands.path, contents: nil)
            }
            let handle = try FileHandle(forWritingTo: Paths.helperCommands)
            defer { try? handle.close() }
            try handle.seekToEnd()
            try handle.write(contentsOf: line)
        }
        _ = try? SystemCommands.run("/bin/chmod", ["0644", Paths.helperCommands.path])
    }

    static func logEvent(_ type: String, _ values: [String: JSONValue]) {
        var object = values
        object["type"] = .string(type)
        object["timestamp"] = .string(ISO8601.string(Date()))
        try? appendLine(try CanonicalJSON.data(for: .object(object)), to: Paths.events)
    }

    static func appendLine(_ data: Data, to url: URL) throws {
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        let line = data + Data([0x0a])
        let attributes = try? FileManager.default.attributesOfItem(atPath: url.path)
        let currentSize = (attributes?[.size] as? NSNumber)?.intValue ?? 0
        if currentSize + line.count > maximumEventLogBytes {
            let archive = url.appendingPathExtension("1")
            try? FileManager.default.removeItem(at: archive)
            if FileManager.default.fileExists(atPath: url.path) {
                try FileManager.default.moveItem(at: url, to: archive)
            }
        }
        if !FileManager.default.fileExists(atPath: url.path) { _ = FileManager.default.createFile(atPath: url.path, contents: nil) }
        let handle = try FileHandle(forWritingTo: url)
        defer { try? handle.close() }
        try handle.seekToEnd()
        try handle.write(contentsOf: line)
    }

    static func requiredString(_ url: URL) throws -> String {
        let value = try String(contentsOf: url, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty else { throw RuntimeError.missingConfiguration(url.path) }
        return value
    }

    static func architecture() -> String {
        #if arch(arm64)
        return "arm64"
        #elseif arch(x86_64)
        return "x86_64"
        #else
        return "unknown"
        #endif
    }
}

enum RuntimeError: Error {
    case invalidServerURL
    case invalidSecret
    case missingConfiguration(String)
}
