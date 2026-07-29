import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

public struct CommandResult: Codable, Equatable, Sendable {
    public var commandID: String
    public var success: Bool
    public var body: JSONValue?
    public var error: String?

    enum CodingKeys: String, CodingKey {
        case commandID = "command_id"
        case success, body, error
    }
}

private struct ResultState: Codable {
    var pendingResults: [CommandResult]
    var completedCommandIDs: [String]

    enum CodingKeys: String, CodingKey {
        case pendingResults = "pending_results"
        case completedCommandIDs = "completed_command_ids"
    }
}

public final class AgentPoller {
    public typealias StatusProvider = () throws -> JSONValue
    public typealias CommandHandler = (JSONValue) throws -> JSONValue
    public typealias UpdateHandler = (JSONValue) async throws -> Void
    public typealias TimeSyncHandler = (Int64, String) throws -> Void

    private let serverURL: URL
    private let deviceID: String
    private let secret: Data
    private let agentVersion: String
    private let runtime: String
    private let architecture: String
    private let statusProvider: StatusProvider
    private let commandHandler: CommandHandler
    private let updateHandler: UpdateHandler?
    private let timeSyncHandler: TimeSyncHandler?
    private let session: URLSession
    private let resultURL: URL?
    private let responseNonces = NonceStore()
    private var pendingResults: [CommandResult] = []
    private var completedCommandIDs = Set<String>()

    public init(
        serverURL: URL,
        deviceID: String,
        secret: Data,
        agentVersion: String,
        runtime: String = "swift",
        architecture: String,
        statusProvider: @escaping StatusProvider,
        commandHandler: @escaping CommandHandler,
        updateHandler: UpdateHandler? = nil,
        timeSyncHandler: TimeSyncHandler? = nil,
        session: URLSession = .shared,
        resultURL: URL? = nil
    ) throws {
        self.serverURL = serverURL
        self.deviceID = deviceID
        self.secret = secret
        self.agentVersion = agentVersion
        self.runtime = runtime
        self.architecture = architecture
        self.statusProvider = statusProvider
        self.commandHandler = commandHandler
        self.updateHandler = updateHandler
        self.timeSyncHandler = timeSyncHandler
        self.session = session
        self.resultURL = resultURL
        try loadResults()
    }

    @discardableResult
    public func pollOnce(now: Int64 = Int64(Date().timeIntervalSince1970)) async throws -> Bool {
        let sentResults = pendingResults
        let body: JSONValue = .object([
            "device_id": .string(deviceID),
            "agent_version": .string(agentVersion),
            "runtime": .string(runtime),
            "architecture": .string(architecture),
            "status": try statusProvider(),
            "results": .array(try sentResults.map(JSONValue.encode)),
        ])
        let envelope = try AgentAuth.sign(body: body, secret: secret, now: now)
        var request = URLRequest(url: serverURL.appendingPathComponent("api/agent/poll"))
        request.httpMethod = "POST"
        request.timeoutInterval = 30
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("KidPCMonitor/\(agentVersion) Swift", forHTTPHeaderField: "User-Agent")
        request.httpBody = try JSONEncoder.kidPC.encode(envelope)
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw PollerError.httpFailure((response as? HTTPURLResponse)?.statusCode ?? 0)
        }
        let responseEnvelope = try JSONDecoder.kidPC.decode(SignedEnvelope.self, from: data)
        let responseBody = try AgentAuth.verify(
            responseEnvelope,
            secret: secret,
            now: now,
            nonceStore: responseNonces
        )
        try applyTrustedTime(responseBody, envelopeTimestamp: responseEnvelope.timestamp)
        if !sentResults.isEmpty {
            pendingResults.removeFirst(min(sentResults.count, pendingResults.count))
            sentResults.forEach { completedCommandIDs.remove($0.commandID) }
            try saveResults()
        }
        if let update = responseBody.objectValue?["update"],
           update != .null,
           let candidate = update.objectValue?["version"]?.stringValue,
           isNewerVersion(candidate, than: agentVersion),
           let updateHandler {
            try await updateHandler(update)
        }
        if let command = responseBody.objectValue?["command"], command != .null {
            try execute(command)
        }
        return true
    }

    public func synchronizeTime(localNow: Int64 = Int64(Date().timeIntervalSince1970)) async throws {
        let challenge = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        let body: JSONValue = .object([
            "device_id": .string(deviceID),
            "challenge": .string(challenge),
        ])
        let envelope = try AgentAuth.sign(body: body, secret: secret, now: localNow)
        var request = URLRequest(url: serverURL.appendingPathComponent("api/agent/time"))
        request.httpMethod = "POST"
        request.timeoutInterval = 30
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("KidPCMonitor/\(agentVersion) Swift", forHTTPHeaderField: "User-Agent")
        request.httpBody = try JSONEncoder.kidPC.encode(envelope)
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw PollerError.httpFailure((response as? HTTPURLResponse)?.statusCode ?? 0)
        }
        let responseEnvelope = try JSONDecoder.kidPC.decode(SignedEnvelope.self, from: data)
        let responseBody = try AgentAuth.verify(
            responseEnvelope,
            secret: secret,
            now: localNow,
            nonceStore: responseNonces,
            maxSkewSeconds: nil
        )
        guard responseBody.objectValue?["challenge"]?.stringValue == challenge else {
            throw PollerError.invalidTimeResponse
        }
        try applyTrustedTime(responseBody, envelopeTimestamp: responseEnvelope.timestamp)
    }

    private func applyTrustedTime(_ body: JSONValue, envelopeTimestamp: Int64) throws {
        guard let object = body.objectValue,
              let serverTime = object["server_time"]?.intValue,
              let timezone = object["timezone"]?.stringValue,
              Int64(serverTime) == envelopeTimestamp else {
            throw PollerError.invalidTimeResponse
        }
        try timeSyncHandler?(Int64(serverTime), timezone)
    }

    private func execute(_ command: JSONValue) throws {
        guard let object = command.objectValue,
              let commandID = object["id"]?.stringValue,
              let body = object["body"] else { throw PollerError.invalidCommand }
        guard !completedCommandIDs.contains(commandID) else { return }
        let result: CommandResult
        do {
            result = CommandResult(commandID: commandID, success: true, body: try commandHandler(body), error: nil)
        } catch {
            result = CommandResult(commandID: commandID, success: false, body: nil, error: String(describing: error))
        }
        completedCommandIDs.insert(commandID)
        pendingResults.append(result)
        try saveResults()
    }

    private func loadResults() throws {
        guard let resultURL, FileManager.default.fileExists(atPath: resultURL.path) else { return }
        let stored = try JSONDecoder.kidPC.decode(ResultState.self, from: Data(contentsOf: resultURL))
        pendingResults = stored.pendingResults
        completedCommandIDs = Set(stored.completedCommandIDs)
    }

    private func saveResults() throws {
        guard let resultURL else { return }
        let stored = ResultState(
            pendingResults: pendingResults,
            completedCommandIDs: Array(completedCommandIDs).suffix(100).map { $0 }
        )
        try AtomicFile.write(try JSONEncoder.kidPC.encode(stored), to: resultURL)
    }
}

public func isNewerVersion(_ candidate: String, than current: String) -> Bool {
    let candidateParts = versionParts(candidate)
    let currentParts = versionParts(current)
    let width = max(candidateParts.count, currentParts.count)
    let paddedCandidate = candidateParts + Array(repeating: 0, count: width - candidateParts.count)
    let paddedCurrent = currentParts + Array(repeating: 0, count: width - currentParts.count)
    return paddedCurrent.lexicographicallyPrecedes(paddedCandidate)
}

private func versionParts(_ value: String) -> [Int] {
    value.split(separator: ".", omittingEmptySubsequences: false).map { part in
        Int(part.filter(\.isNumber)) ?? 0
    }
}

public enum PollerError: Error, Equatable {
    case httpFailure(Int)
    case invalidCommand
    case invalidTimeResponse
}
