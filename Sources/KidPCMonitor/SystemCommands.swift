import Foundation
import KidPCMonitorCore
#if canImport(IOKit)
import IOKit
#endif

struct ProcessResult {
    var status: Int32
    var stdout: Data
    var stderr: Data
}

private final class PipeDrain: @unchecked Sendable {
    private(set) var data = Data()

    func read(_ handle: FileHandle) {
        data = handle.readDataToEndOfFile()
    }
}

enum SystemCommands {
    static let cgSession = "/System/Library/CoreServices/Menu Extras/User.menu/Contents/Resources/CGSession"
    static let pmset = "/usr/bin/pmset"

    @discardableResult
    static func run(_ executable: String, _ arguments: [String], check: Bool = false) throws -> ProcessResult {
        let process = Process()
        let output = Pipe(), error = Pipe()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        process.standardOutput = output
        process.standardError = error
        try process.run()

        let drains = DispatchGroup()
        let outputDrain = PipeDrain()
        let errorDrain = PipeDrain()
        drains.enter()
        DispatchQueue.global().async {
            outputDrain.read(output.fileHandleForReading)
            drains.leave()
        }
        drains.enter()
        DispatchQueue.global().async {
            errorDrain.read(error.fileHandleForReading)
            drains.leave()
        }
        process.waitUntilExit()
        drains.wait()
        let result = ProcessResult(
            status: process.terminationStatus,
            stdout: outputDrain.data,
            stderr: errorDrain.data
        )
        if check, result.status != 0 { throw SystemCommandError.failed(executable, result.status) }
        return result
    }

    static func currentConsoleUsername() -> String {
        let attributes = try? FileManager.default.attributesOfItem(atPath: "/dev/console")
        let username = (attributes?[.ownerAccountName] as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return ["", "root", "loginwindow", "_mbsetupuser"].contains(username.lowercased()) ? "" : username
    }

    static func currentInteractiveUsername() -> String {
        let username = currentConsoleUsername()
        return username.isEmpty || screenIsLocked() ? "" : username
    }

    static func screenIsLocked() -> Bool {
        #if canImport(IOKit)
        let root = IORegistryGetRootEntry(kIOMainPortDefault)
        guard root != IO_OBJECT_NULL else { return false }
        defer { IOObjectRelease(root) }
        guard let property = IORegistryEntryCreateCFProperty(
            root,
            "IOConsoleLocked" as CFString,
            kCFAllocatorDefault,
            0
        )?.takeRetainedValue() else { return false }
        return (property as? NSNumber)?.boolValue ?? false
        #else
        return false
        #endif
    }

    static func lockActiveSession(users: [String]) throws {
        let username = currentConsoleUsername()
        guard !username.isEmpty else { return }
        if !users.isEmpty, !users.contains(where: { !Enforcement.usernameVariants($0).isDisjoint(with: Enforcement.usernameVariants(username)) }) {
            return
        }
        let uidResult = try run("/usr/bin/id", ["-u", username], check: true)
        guard let uid = String(data: uidResult.stdout, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) else { return }
        let command = lockCommand()
        _ = try run(
            "/bin/launchctl",
            ["asuser", uid, "/usr/bin/sudo", "-u", username, "--", command.executable] + command.arguments,
            check: true
        )
    }

    static func lockCurrentSession() throws {
        let command = lockCommand()
        _ = try run(command.executable, command.arguments, check: true)
    }

    static func scheduleShutdown(seconds: Int) throws {
        let delay = seconds <= 0 ? "now" : "+\(Int(ceil(Double(seconds) / 60.0)))"
        _ = try run("/sbin/shutdown", ["-h", delay], check: true)
    }

    static func showNotification(_ text: String, title: String = "Kid PC Monitor") {
        let script = "display notification (item 1 of argv) with title (item 2 of argv)"
        _ = try? run("/usr/bin/osascript", ["-e", "on run argv", "-e", script, "-e", "end run", text, title])
    }

    private static func lockCommand() -> (executable: String, arguments: [String]) {
        if FileManager.default.isExecutableFile(atPath: cgSession) {
            return (cgSession, ["-suspend"])
        }
        return (pmset, ["displaysleepnow"])
    }
}

enum SystemCommandError: Error {
    case failed(String, Int32)
}
