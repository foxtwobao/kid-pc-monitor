import Foundation
import KidPCMonitorCore

enum HelperRuntime {
    static func run(commandFile: URL = Paths.helperCommands, pollSeconds: Double = 1) async throws -> Never {
        let offsetFile = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/KidPCMonitor/helper.offset")
        var offset = loadOffset(offsetFile)
        while true {
            if FileManager.default.fileExists(atPath: commandFile.path) {
                let attributes = try FileManager.default.attributesOfItem(atPath: commandFile.path)
                let fileSize = (attributes[.size] as? NSNumber)?.intValue ?? 0
                if offset > fileSize { offset = 0 }
                if offset < fileSize {
                    let fileHandle = try FileHandle(forReadingFrom: commandFile)
                    defer { try? fileHandle.close() }
                    try fileHandle.seek(toOffset: UInt64(offset))
                    let newData = try fileHandle.readToEnd() ?? Data()
                    for line in newData.split(separator: 0x0a) where !line.isEmpty {
                        if let message = try? JSONDecoder.kidPC.decode(JSONValue.self, from: Data(line)) {
                            handle(message)
                        }
                    }
                    offset += newData.count
                    try saveOffset(offset, offsetFile)
                }
            }
            try await Task.sleep(nanoseconds: UInt64(max(0.1, pollSeconds) * 1_000_000_000))
        }
    }

    static func handle(_ message: JSONValue) {
        guard let object = message.objectValue, targetsCurrentUser(object), let type = object["type"]?.stringValue else { return }
        switch type {
        case "lock":
            try? SystemCommands.lockCurrentSession()
        case "warning":
            let minutes = object["minutes"]?.intValue ?? 0
            SystemCommands.showNotification("Computer will lock in \(minutes) \(minutes == 1 ? "minute" : "minutes").")
        case "message":
            SystemCommands.showNotification(object["text"]?.stringValue ?? "")
        default:
            break
        }
    }

    private static func targetsCurrentUser(_ object: [String: JSONValue]) -> Bool {
        guard let users = object["users"]?.arrayValue, !users.isEmpty else { return true }
        let current = Enforcement.usernameVariants(NSUserName())
        return users.compactMap(\.stringValue).contains { !Enforcement.usernameVariants($0).isDisjoint(with: current) }
    }

    private static func loadOffset(_ url: URL) -> Int {
        guard let value = try? String(contentsOf: url, encoding: .utf8) else { return 0 }
        return Int(value.trimmingCharacters(in: .whitespacesAndNewlines)) ?? 0
    }

    private static func saveOffset(_ offset: Int, _ url: URL) throws {
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(String(offset).utf8).write(to: url, options: .atomic)
    }
}
