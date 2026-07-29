import Foundation

public struct SignedEnvelope: Codable, Equatable, Sendable {
    public let body: JSONValue
    public let timestamp: Int64
    public let nonce: String
    public let signature: String

    public init(body: JSONValue, timestamp: Int64, nonce: String, signature: String) {
        self.body = body
        self.timestamp = timestamp
        self.nonce = nonce
        self.signature = signature
    }
}

public final class NonceStore: @unchecked Sendable {
    private var seen = Set<String>()
    private let lock = NSLock()

    public init() {}

    public func accept(_ nonce: String) throws {
        lock.lock()
        defer { lock.unlock() }
        guard seen.insert(nonce).inserted else { throw AgentAuthError.replayDetected }
        if seen.count > 10_000 { seen.removeAll(keepingCapacity: true) }
    }
}

public enum AgentAuth {
    public static func sign(
        body: JSONValue,
        secret: Data,
        now: Int64 = Int64(Date().timeIntervalSince1970),
        nonce: String = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
    ) throws -> SignedEnvelope {
        SignedEnvelope(
            body: body,
            timestamp: now,
            nonce: nonce,
            signature: try signature(body: body, secret: secret, timestamp: now, nonce: nonce)
        )
    }

    public static func verify(
        _ envelope: SignedEnvelope,
        secret: Data,
        now: Int64 = Int64(Date().timeIntervalSince1970),
        nonceStore: NonceStore,
        maxSkewSeconds: Int64? = 300
    ) throws -> JSONValue {
        if let maxSkewSeconds, abs(now - envelope.timestamp) > maxSkewSeconds {
            throw AgentAuthError.staleTimestamp
        }
        let expected = try signature(
            body: envelope.body,
            secret: secret,
            timestamp: envelope.timestamp,
            nonce: envelope.nonce
        )
        guard constantTimeEqual(expected, envelope.signature) else { throw AgentAuthError.invalidSignature }
        try nonceStore.accept(envelope.nonce)
        return envelope.body
    }

    private static func signature(body: JSONValue, secret: Data, timestamp: Int64, nonce: String) throws -> String {
        let payload: JSONValue = .object([
            "body": body,
            "nonce": .string(nonce),
            "timestamp": .integer(timestamp),
        ])
        return SHA256.hmac(key: secret, message: try CanonicalJSON.data(for: payload)).hexString
    }

    private static func constantTimeEqual(_ left: String, _ right: String) -> Bool {
        let lhs = Array(left.utf8), rhs = Array(right.utf8)
        guard lhs.count == rhs.count else { return false }
        var difference: UInt8 = 0
        for index in lhs.indices { difference |= lhs[index] ^ rhs[index] }
        return difference == 0
    }
}

public enum AgentAuthError: Error, Equatable {
    case replayDetected
    case staleTimestamp
    case invalidSignature
}
