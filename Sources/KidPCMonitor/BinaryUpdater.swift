import Foundation
import KidPCMonitorCore
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
#if canImport(Darwin)
import Darwin
#else
import Glibc
#endif

enum BinaryUpdater {
    static func apply(_ manifest: JSONValue) async throws {
        guard let object = manifest.objectValue,
              let version = object["version"]?.stringValue,
              let urlValue = object["url"]?.stringValue,
              let url = URL(string: urlValue),
              let expectedSHA256 = object["sha256"]?.stringValue?.lowercased(),
              expectedSHA256.count == 64 else {
            throw BinaryUpdateError.invalidManifest
        }

        let (data, response) = try await URLSession.shared.data(from: url)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw BinaryUpdateError.downloadFailed((response as? HTTPURLResponse)?.statusCode ?? 0)
        }
        guard SHA256.digest(data).hexString == expectedSHA256 else {
            throw BinaryUpdateError.checksumMismatch
        }

        let temporary = Paths.programDirectory.appendingPathComponent(".kidpc-monitor-\(UUID().uuidString).new")
        do {
            try data.write(to: temporary, options: .atomic)
            _ = try SystemCommands.run("/bin/chmod", ["0755", temporary.path], check: true)
            let versionResult = try SystemCommands.run(temporary.path, ["version"], check: true)
            let embeddedVersion = String(data: versionResult.stdout, encoding: .utf8)?
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard embeddedVersion == version else { throw BinaryUpdateError.versionMismatch }
            _ = try SystemCommands.run("/bin/mv", ["-f", temporary.path, Paths.executable.path], check: true)
        } catch {
            try? FileManager.default.removeItem(at: temporary)
            throw error
        }

        AgentRuntime.logEvent("agent.update_applied", ["version": .string(version)])
        restartCurrentUserHelper()
        exit(75)
    }

    private static func restartCurrentUserHelper() {
        let username = SystemCommands.currentConsoleUsername()
        guard !username.isEmpty,
              let uidResult = try? SystemCommands.run("/usr/bin/id", ["-u", username], check: true),
              let uid = String(data: uidResult.stdout, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines)
        else { return }
        _ = try? SystemCommands.run(
            "/bin/launchctl",
            ["kickstart", "-k", "gui/\(uid)/com.kidpcmonitor.helper"]
        )
    }
}

enum BinaryUpdateError: Error, Equatable {
    case invalidManifest
    case downloadFailed(Int)
    case checksumMismatch
    case versionMismatch
}
