import Foundation

public struct AgentState: Codable, Equatable, Sendable {
    public var currentDate: String
    public var usageSecondsByUser: [String: Int]
    public var activeLockReason: String?
    public var lastPolicyVersion: Int
    public var unsentEventCursor: Int
    public var helperLastSeenAt: String?
    public var temporaryUnlockUntil: String?
    public var trustedServerTime: Int64?
    public var trustedUptimeSeconds: Double?
    public var trustedTimezone: String?
    public var trustedSessionID: String?

    enum CodingKeys: String, CodingKey {
        case currentDate = "current_date"
        case usageSecondsByUser = "usage_seconds_by_user"
        case activeLockReason = "active_lock_reason"
        case lastPolicyVersion = "last_policy_version"
        case unsentEventCursor = "unsent_event_cursor"
        case helperLastSeenAt = "helper_last_seen_at"
        case temporaryUnlockUntil = "temporary_unlock_until"
        case trustedServerTime = "trusted_server_time"
        case trustedUptimeSeconds = "trusted_uptime_seconds"
        case trustedTimezone = "trusted_timezone"
        case trustedSessionID = "trusted_session_id"
    }

    public init(
        currentDate: String,
        usageSecondsByUser: [String: Int] = [:],
        activeLockReason: String? = nil,
        lastPolicyVersion: Int = 0,
        unsentEventCursor: Int = 0,
        helperLastSeenAt: String? = nil,
        temporaryUnlockUntil: String? = nil,
        trustedServerTime: Int64? = nil,
        trustedUptimeSeconds: Double? = nil,
        trustedTimezone: String? = nil,
        trustedSessionID: String? = nil
    ) {
        self.currentDate = currentDate
        self.usageSecondsByUser = usageSecondsByUser
        self.activeLockReason = activeLockReason
        self.lastPolicyVersion = lastPolicyVersion
        self.unsentEventCursor = unsentEventCursor
        self.helperLastSeenAt = helperLastSeenAt
        self.temporaryUnlockUntil = temporaryUnlockUntil
        self.trustedServerTime = trustedServerTime
        self.trustedUptimeSeconds = trustedUptimeSeconds
        self.trustedTimezone = trustedTimezone
        self.trustedSessionID = trustedSessionID
    }

    public static func `default`(now: Date = Date(), calendar: Calendar = .current) -> AgentState {
        AgentState(currentDate: dayString(now, calendar: calendar))
    }

    public func forToday(_ now: Date = Date(), calendar: Calendar = .current) -> AgentState {
        let today = Self.dayString(now, calendar: calendar)
        if currentDate != today {
            return AgentState(
                currentDate: today,
                lastPolicyVersion: lastPolicyVersion,
                unsentEventCursor: unsentEventCursor,
                trustedServerTime: trustedServerTime,
                trustedUptimeSeconds: trustedUptimeSeconds,
                trustedTimezone: trustedTimezone,
                trustedSessionID: trustedSessionID
            )
        }

        guard usageIsPossible else {
            var repaired = self
            repaired.usageSecondsByUser = [:]
            return repaired
        }
        return self
    }

    public func repairingImpossibleUsage() -> AgentState {
        guard usageIsPossible else {
            var repaired = self
            repaired.usageSecondsByUser = [:]
            return repaired
        }
        return self
    }

    private var usageIsPossible: Bool {
        let maximumUsage = 25 * 60 * 60
        var totalUsage = 0
        for seconds in usageSecondsByUser.values {
            guard seconds >= 0 else { return false }
            let (nextTotal, overflowed) = totalUsage.addingReportingOverflow(seconds)
            guard !overflowed, nextTotal <= maximumUsage else { return false }
            totalUsage = nextTotal
        }
        return true
    }

    public static func dayString(_ date: Date, calendar: Calendar = .current) -> String {
        let components = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", components.year ?? 0, components.month ?? 0, components.day ?? 0)
    }
}

public final class StateStore {
    public let url: URL

    public init(url: URL) { self.url = url }

    public func load(now: Date? = Date()) throws -> AgentState {
        guard FileManager.default.fileExists(atPath: url.path) else { return .default(now: now ?? Date()) }
        let data = try Data(contentsOf: url)
        let stored = try JSONDecoder.kidPC.decode(AgentState.self, from: data)
        let repaired = stored.repairingImpossibleUsage()
        let current = now.map { repaired.forToday($0) } ?? repaired
        if current != stored {
            try save(current)
        }
        return current
    }

    public func save(_ state: AgentState) throws {
        try AtomicFile.write(try JSONEncoder.kidPC.encode(state), to: url)
    }
}

public enum AtomicFile {
    public static func write(_ data: Data, to url: URL) throws {
        let directory = url.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        try data.write(to: url, options: .atomic)
    }
}
