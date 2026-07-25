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

struct LocalUser {
    var name: String
    var uid: Int
    var home: String
    var isAdmin: Bool
}

enum Installation {
    static let agentLabel = "com.kidpcmonitor.agent"
    static let helperLabel = "com.kidpcmonitor.helper"
    static let daemonPlist = URL(fileURLWithPath: "/Library/LaunchDaemons/\(agentLabel).plist")
    static let helperPlist = URL(fileURLWithPath: "/Library/LaunchAgents/\(helperLabel).plist")

    static func install(parentURL rawParentURL: String, pairingToken: String) async throws {
        try requireMacOSRoot()
        let parentURL = normalizedParentURL(rawParentURL)
        guard let parent = URL(string: parentURL) else { throw InstallationError.invalidParentURL }
        let users = try selectableUsers()
        try stopServices(users: users)
        try FileManager.default.createDirectory(at: Paths.dataDirectory, withIntermediateDirectories: true)
        try removeLegacyPythonFiles()

        let secret = try persistentSecret()
        let deviceID = try persistentDeviceID()
        try AtomicFile.write(Data(parentURL.utf8), to: Paths.serverURL)
        try AtomicFile.write(Data(SHA256.digest(Data(pairingToken.utf8)).hexString.utf8), to: Paths.uninstallHash)
        try updateInitialPolicy(hostname: hostname(), admins: users.filter(\.isAdmin).map(\.name))
        if !FileManager.default.fileExists(atPath: Paths.helperCommands.path) {
            _ = FileManager.default.createFile(atPath: Paths.helperCommands.path, contents: nil)
        }
        try applyPermissions()
        try writeLaunchdPlists()
        try await pair(
            parent: parent,
            pairingToken: pairingToken,
            secret: secret,
            deviceID: deviceID,
            availableUsers: users.filter { !$0.isAdmin }.map(\.name)
        )
        try startServices(users: users)
        print("Kid PC Monitor Swift service installed and paired.")
        print("Parent: \(parentURL)")
    }

    static func uninstall(token: String) throws {
        try requireMacOSRoot()
        let expected = try AgentRuntime.requiredString(Paths.uninstallHash)
        let actual = SHA256.digest(Data(token.utf8)).hexString
        guard constantTimeEqual(expected, actual) else { throw InstallationError.invalidUninstallToken }
        let users = (try? selectableUsers()) ?? []
        try stopServices(users: users)
        try? FileManager.default.removeItem(at: daemonPlist)
        try? FileManager.default.removeItem(at: helperPlist)
        try FileManager.default.removeItem(at: Paths.programDirectory)
        print("Kid PC Monitor macOS child service removed.")
    }

    static func selectableUsers() throws -> [LocalUser] {
        let result = try SystemCommands.run("/usr/bin/dscl", [".", "-list", "/Users", "UniqueID"], check: true)
        guard let output = String(data: result.stdout, encoding: .utf8) else { return [] }
        return output.split(separator: "\n").compactMap { line in
            let fields = line.split(whereSeparator: \Character.isWhitespace)
            guard fields.count >= 2, let uid = Int(fields.last!), (500..<60_000).contains(uid) else { return nil }
            let name = String(fields[0])
            let details = try? SystemCommands.run("/usr/bin/dscl", [".", "-read", "/Users/\(name)", "NFSHomeDirectory", "UserShell"])
            let text = details.flatMap { String(data: $0.stdout, encoding: .utf8) } ?? ""
            guard let homeLine = text.split(separator: "\n").first(where: { $0.hasPrefix("NFSHomeDirectory:") }),
                  let shellLine = text.split(separator: "\n").first(where: { $0.hasPrefix("UserShell:") }) else { return nil }
            let home = homeLine.dropFirst("NFSHomeDirectory:".count).trimmingCharacters(in: .whitespaces)
            let shell = shellLine.dropFirst("UserShell:".count).trimmingCharacters(in: .whitespaces)
            guard home.hasPrefix("/Users/"), !shell.hasSuffix("false"), !shell.hasSuffix("nologin") else { return nil }
            let membership = try? SystemCommands.run("/usr/bin/dsmemberutil", ["checkmembership", "-U", name, "-G", "admin"])
            let membershipText = membership.flatMap { String(data: $0.stdout, encoding: .utf8) } ?? ""
            return LocalUser(name: name, uid: uid, home: home, isAdmin: membershipText.contains("is a member"))
        }.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }

    static func writeLaunchdPlists() throws {
        let daemon: [String: Any] = [
            "Label": agentLabel,
            "ProgramArguments": [Paths.executable.path, "agent"],
            "RunAtLoad": true,
            "KeepAlive": true,
            "ProcessType": "Background",
            "ThrottleInterval": 10,
            "StandardOutPath": Paths.dataDirectory.appendingPathComponent("agent.stdout.log").path,
            "StandardErrorPath": Paths.dataDirectory.appendingPathComponent("agent.stderr.log").path,
        ]
        let helper: [String: Any] = [
            "Label": helperLabel,
            "ProgramArguments": [Paths.executable.path, "helper", "--command-file", Paths.helperCommands.path],
            "RunAtLoad": true,
            "KeepAlive": true,
            "LimitLoadToSessionType": "Aqua",
            "ProcessType": "Interactive",
            "ThrottleInterval": 10,
        ]
        try writePlist(daemon, to: daemonPlist)
        try writePlist(helper, to: helperPlist)
        _ = try SystemCommands.run("/usr/sbin/chown", ["root:wheel", daemonPlist.path, helperPlist.path], check: true)
        _ = try SystemCommands.run("/bin/chmod", ["0644", daemonPlist.path, helperPlist.path], check: true)
    }

    private static func writePlist(_ value: [String: Any], to url: URL) throws {
        let data = try PropertyListSerialization.data(fromPropertyList: value, format: .xml, options: 0)
        try AtomicFile.write(data, to: url)
    }

    private static func updateInitialPolicy(hostname: String, admins: [String]) throws {
        let policy: Policy
        if FileManager.default.fileExists(atPath: Paths.policy.path) {
            var existing = try JSONDecoder.kidPC.decode(Policy.self, from: Data(contentsOf: Paths.policy))
            let adminNames = Set(admins.map { $0.lowercased() })
            existing.exemptUsers = Array(Set(existing.exemptUsers).union(admins)).sorted()
            existing.monitoredUsers.removeAll { adminNames.contains($0.lowercased()) }
            existing.policyVersion += 1
            existing.updatedAt = ISO8601.string(Date())
            policy = existing
        } else {
            policy = Policy(
                deviceID: hostname,
                policyVersion: 1,
                dailyLimitMinutes: nil,
                exemptUsers: admins.sorted(),
                updatedAt: ISO8601.string(Date())
            )
        }
        try AtomicFile.write(try JSONEncoder.kidPC.encode(policy), to: Paths.policy)
    }

    private static func persistentSecret() throws -> String {
        if FileManager.default.fileExists(atPath: Paths.secret.path) { return try AgentRuntime.requiredString(Paths.secret) }
        var generator = SystemRandomNumberGenerator()
        let value = Data((0..<32).map { _ in UInt8.random(in: .min ... .max, using: &generator) }).hexString
        try AtomicFile.write(Data(value.utf8), to: Paths.secret)
        return value
    }

    private static func persistentDeviceID() throws -> String {
        if FileManager.default.fileExists(atPath: Paths.deviceID.path) { return try AgentRuntime.requiredString(Paths.deviceID) }
        let value = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        try AtomicFile.write(Data(value.utf8), to: Paths.deviceID)
        return value
    }

    private static func pair(
        parent: URL,
        pairingToken: String,
        secret: String,
        deviceID: String,
        availableUsers: [String]
    ) async throws {
        let body: JSONValue = .object([
            "token": .string(pairingToken),
            "device_id": .string(deviceID),
            "hostname": .string(hostname()),
            "secret": .string(secret),
            "monitored_users": .array([]),
            "available_users": .array(availableUsers.map(JSONValue.string)),
            "platform": .string("macos"),
            "runtime": .string("swift"),
            "architecture": .string(AgentRuntime.architecture()),
        ])
        var request = URLRequest(url: parent.appendingPathComponent("api/pair"))
        request.httpMethod = "POST"
        request.timeoutInterval = 15
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder.kidPC.encode(body)
        let (data, response) = try await URLSession.shared.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
              let payload = try? JSONDecoder.kidPC.decode(JSONValue.self, from: data),
              payload.objectValue?["success"]?.boolValue == true else {
            throw InstallationError.pairingFailed
        }
    }

    private static func stopServices(users: [LocalUser]) throws {
        _ = try? SystemCommands.run("/bin/launchctl", ["bootout", "system/\(agentLabel)"])
        for user in users { _ = try? SystemCommands.run("/bin/launchctl", ["bootout", "gui/\(user.uid)/\(helperLabel)"]) }
    }

    private static func startServices(users: [LocalUser]) throws {
        _ = try SystemCommands.run("/bin/launchctl", ["bootstrap", "system", daemonPlist.path], check: true)
        _ = try SystemCommands.run("/bin/launchctl", ["enable", "system/\(agentLabel)"], check: true)
        _ = try SystemCommands.run("/bin/launchctl", ["kickstart", "-k", "system/\(agentLabel)"], check: true)
        for user in users {
            _ = try? SystemCommands.run("/bin/launchctl", ["bootstrap", "gui/\(user.uid)", helperPlist.path])
            _ = try? SystemCommands.run("/bin/launchctl", ["enable", "gui/\(user.uid)/\(helperLabel)"])
        }
    }

    private static func applyPermissions() throws {
        _ = try SystemCommands.run("/usr/sbin/chown", ["-R", "root:wheel", Paths.programDirectory.path], check: true)
        _ = try SystemCommands.run("/bin/chmod", ["0755", Paths.programDirectory.path, Paths.dataDirectory.path, Paths.executable.path], check: true)
        _ = try SystemCommands.run("/bin/chmod", ["0600", Paths.secret.path, Paths.uninstallHash.path], check: true)
        _ = try SystemCommands.run("/bin/chmod", ["0644", Paths.policy.path, Paths.serverURL.path, Paths.deviceID.path, Paths.helperCommands.path], check: true)
    }

    private static func removeLegacyPythonFiles() throws {
        for name in ["src", "scripts", "requirements.txt"] {
            let url = Paths.programDirectory.appendingPathComponent(name)
            if FileManager.default.fileExists(atPath: url.path) { try FileManager.default.removeItem(at: url) }
        }
    }

    private static func requireMacOSRoot() throws {
        #if os(macOS)
        guard geteuid() == 0 else { throw InstallationError.requiresRoot }
        #else
        throw InstallationError.requiresMacOS
        #endif
    }

    private static func normalizedParentURL(_ value: String) -> String {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        let prefixed = trimmed.hasPrefix("http://") || trimmed.hasPrefix("https://") ? trimmed : "http://\(trimmed)"
        return prefixed.hasSuffix("/") ? String(prefixed.dropLast()) : prefixed
    }

    private static func hostname() -> String {
        guard let result = try? SystemCommands.run("/bin/hostname", []),
              let value = String(data: result.stdout, encoding: .utf8) else { return "Mac" }
        return value.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func constantTimeEqual(_ left: String, _ right: String) -> Bool {
        let lhs = Array(left.utf8), rhs = Array(right.utf8)
        guard lhs.count == rhs.count else { return false }
        var difference: UInt8 = 0
        for index in lhs.indices { difference |= lhs[index] ^ rhs[index] }
        return difference == 0
    }
}

enum InstallationError: Error {
    case requiresMacOS
    case requiresRoot
    case invalidParentURL
    case pairingFailed
    case invalidUninstallToken
}
