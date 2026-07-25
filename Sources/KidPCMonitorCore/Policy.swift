import Foundation

public struct BedtimeWindow: Codable, Equatable, Sendable {
    public var start: String
    public var end: String

    public init(start: String, end: String) {
        self.start = start
        self.end = end
    }

    public func validate() throws {
        _ = try ClockTime(start)
        _ = try ClockTime(end)
    }
}

public struct Policy: Codable, Equatable, Sendable {
    public var deviceID: String
    public var policyVersion: Int
    public var dailyLimitMinutes: Int?
    public var bedtimeWindows: [BedtimeWindow]
    public var monitoredUsers: [String]
    public var monitorAllUsers: Bool
    public var exemptUsers: [String]
    public var warningMinutes: [Int]
    public var temporaryExtensions: [String: Int]
    public var parentPanelAllowedIPs: [String]
    public var updatedAt: String

    enum CodingKeys: String, CodingKey {
        case deviceID = "device_id"
        case policyVersion = "policy_version"
        case dailyLimitMinutes = "daily_limit_minutes"
        case bedtimeWindows = "bedtime_windows"
        case monitoredUsers = "monitored_users"
        case monitorAllUsers = "monitor_all_users"
        case exemptUsers = "exempt_users"
        case warningMinutes = "warning_minutes"
        case temporaryExtensions = "temporary_extensions"
        case parentPanelAllowedIPs = "parent_panel_allowed_ips"
        case updatedAt = "updated_at"
    }

    public init(
        deviceID: String,
        policyVersion: Int,
        dailyLimitMinutes: Int?,
        bedtimeWindows: [BedtimeWindow] = [],
        monitoredUsers: [String] = [],
        monitorAllUsers: Bool = false,
        exemptUsers: [String] = [],
        warningMinutes: [Int] = [10],
        temporaryExtensions: [String: Int] = [:],
        parentPanelAllowedIPs: [String] = [],
        updatedAt: String = ""
    ) {
        self.deviceID = deviceID
        self.policyVersion = policyVersion
        self.dailyLimitMinutes = dailyLimitMinutes
        self.bedtimeWindows = bedtimeWindows
        self.monitoredUsers = monitoredUsers
        self.monitorAllUsers = monitorAllUsers
        self.exemptUsers = exemptUsers
        self.warningMinutes = warningMinutes
        self.temporaryExtensions = temporaryExtensions
        self.parentPanelAllowedIPs = parentPanelAllowedIPs
        self.updatedAt = updatedAt
    }

    public init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        deviceID = try values.decode(String.self, forKey: .deviceID)
        policyVersion = try values.decode(Int.self, forKey: .policyVersion)
        dailyLimitMinutes = try values.decodeIfPresent(Int.self, forKey: .dailyLimitMinutes)
        bedtimeWindows = try values.decodeIfPresent([BedtimeWindow].self, forKey: .bedtimeWindows) ?? []
        monitoredUsers = try values.decodeIfPresent([String].self, forKey: .monitoredUsers) ?? []
        monitorAllUsers = try values.decodeIfPresent(Bool.self, forKey: .monitorAllUsers) ?? false
        exemptUsers = try values.decodeIfPresent([String].self, forKey: .exemptUsers) ?? []
        warningMinutes = try values.decodeIfPresent([Int].self, forKey: .warningMinutes) ?? [10]
        temporaryExtensions = try values.decodeIfPresent([String: Int].self, forKey: .temporaryExtensions) ?? [:]
        parentPanelAllowedIPs = try values.decodeIfPresent([String].self, forKey: .parentPanelAllowedIPs) ?? []
        updatedAt = try values.decodeIfPresent(String.self, forKey: .updatedAt) ?? ""
        try validate()
    }

    public func validate() throws {
        guard !deviceID.isEmpty else { throw PolicyError.missingDeviceID }
        guard policyVersion >= 1 else { throw PolicyError.invalidPolicyVersion }
        if let dailyLimitMinutes, dailyLimitMinutes < 0 { throw PolicyError.invalidDailyLimit }
        guard Set(monitoredUsers).isDisjoint(with: exemptUsers) else { throw PolicyError.overlappingUsers }
        guard !(monitorAllUsers && !monitoredUsers.isEmpty) else { throw PolicyError.ambiguousMonitoring }
        guard warningMinutes.allSatisfy({ $0 >= 1 }) else { throw PolicyError.invalidWarning }
        try bedtimeWindows.forEach { try $0.validate() }
        if !updatedAt.isEmpty, ISO8601.parse(updatedAt) == nil { throw PolicyError.invalidTimestamp }
    }
}

public enum PolicyError: Error, Equatable {
    case invalidClock
    case missingDeviceID
    case invalidPolicyVersion
    case invalidDailyLimit
    case overlappingUsers
    case ambiguousMonitoring
    case invalidWarning
    case invalidTimestamp
}

public struct ClockTime: Comparable, Equatable, Sendable {
    public let minutes: Int

    public init(_ value: String) throws {
        let parts = value.split(separator: ":", omittingEmptySubsequences: false)
        guard parts.count == 2, parts[0].count == 2, parts[1].count == 2,
              let hour = Int(parts[0]), let minute = Int(parts[1]),
              (0...23).contains(hour), (0...59).contains(minute) else {
            throw PolicyError.invalidClock
        }
        minutes = hour * 60 + minute
    }

    public static func < (lhs: ClockTime, rhs: ClockTime) -> Bool { lhs.minutes < rhs.minutes }
}

public enum ISO8601 {
    public static func parse(_ value: String) -> Date? {
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = fractional.date(from: value) { return date }
        let standard = ISO8601DateFormatter()
        standard.formatOptions = [.withInternetDateTime]
        return standard.date(from: value)
    }

    public static func string(_ date: Date) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.string(from: date)
    }
}
