import Foundation

public struct EnforcementDecision: Equatable, Sendable {
    public var shouldLock: Bool
    public var reason: String?
    public var warningMinutes: Int?

    public init(shouldLock: Bool, reason: String?, warningMinutes: Int?) {
        self.shouldLock = shouldLock
        self.reason = reason
        self.warningMinutes = warningMinutes
    }
}

public enum Enforcement {
    public static func userIsMonitored(policy: Policy, username: String) -> Bool {
        let variants = usernameVariants(username)
        if policy.exemptUsers.contains(where: { nameMatches($0, variants) }) { return false }
        if policy.monitorAllUsers { return true }
        return policy.monitoredUsers.contains(where: { nameMatches($0, variants) })
    }

    public static func remainingDailyLimitMinutes(policy: Policy, state: AgentState, username: String) -> Int? {
        guard let limit = policy.dailyLimitMinutes, userIsMonitored(policy: policy, username: username) else { return nil }
        let variants = usernameVariants(username)
        let used = state.usageSecondsByUser.first(where: { nameMatches($0.key, variants) })?.value ?? 0
        let remaining = limit * 60 - used
        return remaining <= 0 ? 0 : Int(ceil(Double(remaining) / 60.0))
    }

    public static func evaluate(
        policy: Policy,
        state: AgentState,
        username: String,
        now: Date,
        calendar: Calendar = .current
    ) throws -> EnforcementDecision {
        if state.activeLockReason == "manual" {
            return EnforcementDecision(shouldLock: true, reason: "manual", warningMinutes: nil)
        }
        if let value = state.temporaryUnlockUntil, let deadline = ISO8601.parse(value), now < deadline {
            return EnforcementDecision(shouldLock: false, reason: nil, warningMinutes: nil)
        }
        guard userIsMonitored(policy: policy, username: username) else {
            return EnforcementDecision(shouldLock: false, reason: nil, warningMinutes: nil)
        }

        let components = calendar.dateComponents([.hour, .minute], from: now)
        let current = (components.hour ?? 0) * 60 + (components.minute ?? 0)
        for window in policy.bedtimeWindows {
            let start = try ClockTime(window.start).minutes
            let end = try ClockTime(window.end).minutes
            let inside = start <= end ? (start <= current && current < end) : (current >= start || current < end)
            if inside { return EnforcementDecision(shouldLock: true, reason: "bedtime", warningMinutes: nil) }
        }

        if policy.dailyLimitMinutes != nil {
            let remaining = remainingDailyLimitMinutes(policy: policy, state: state, username: username) ?? 0
            if remaining <= 0 { return EnforcementDecision(shouldLock: true, reason: "daily_limit", warningMinutes: nil) }
            let warnings = policy.warningMinutes.sorted(by: >).filter { remaining <= $0 }
            if let warning = warnings.min() {
                return EnforcementDecision(shouldLock: false, reason: nil, warningMinutes: warning)
            }
        }
        return EnforcementDecision(shouldLock: false, reason: nil, warningMinutes: nil)
    }

    public static func evaluateWithoutTrustedTime(
        policy: Policy,
        state: AgentState,
        username: String
    ) -> EnforcementDecision {
        if state.activeLockReason == "manual" {
            return EnforcementDecision(shouldLock: true, reason: "manual", warningMinutes: nil)
        }
        guard userIsMonitored(policy: policy, username: username) else {
            return EnforcementDecision(shouldLock: false, reason: nil, warningMinutes: nil)
        }
        if state.temporaryUnlockUntil != nil || !policy.bedtimeWindows.isEmpty {
            return EnforcementDecision(shouldLock: true, reason: "untrusted_time", warningMinutes: nil)
        }
        if policy.dailyLimitMinutes != nil {
            let remaining = remainingDailyLimitMinutes(policy: policy, state: state, username: username) ?? 0
            if remaining <= 0 {
                return EnforcementDecision(shouldLock: true, reason: "daily_limit", warningMinutes: nil)
            }
            let warnings = policy.warningMinutes.sorted(by: >).filter { remaining <= $0 }
            if let warning = warnings.min() {
                return EnforcementDecision(shouldLock: false, reason: nil, warningMinutes: warning)
            }
        }
        return EnforcementDecision(shouldLock: false, reason: nil, warningMinutes: nil)
    }

    public static func usernameVariants(_ username: String) -> Set<String> {
        let normalized = username.trimmingCharacters(in: .whitespacesAndNewlines)
        var variants: Set<String> = [normalized, normalized.lowercased()]
        if let short = normalized.split(separator: "\\").last { variants.insert(String(short)); variants.insert(short.lowercased()) }
        if let short = normalized.split(separator: "@").first { variants.insert(String(short)); variants.insert(short.lowercased()) }
        return variants
    }

    private static func nameMatches(_ configured: String, _ actual: Set<String>) -> Bool {
        let value = configured.trimmingCharacters(in: .whitespacesAndNewlines)
        return actual.contains(value) || actual.contains(value.lowercased())
    }
}
