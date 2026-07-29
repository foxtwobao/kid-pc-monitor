import Foundation

private struct TrustedTimeContext {
    let now: Date
    let calendar: Calendar
}

public final class KidServiceCore {
    public typealias HelperSender = (JSONValue) throws -> Void
    public typealias SessionLocker = ([String]) throws -> Void
    public typealias EventLogger = (String, JSONValue) -> Void

    private let policyURL: URL
    private let stateStore: StateStore
    private let usernameProvider: () -> String
    private let nowProvider: () -> Date
    private let helperSender: HelperSender
    private let helperClearer: () throws -> Void
    private let sessionLocker: SessionLocker
    private let shutdownSender: (Int) throws -> Void
    private let eventLogger: EventLogger
    private let lockRetryInterval: TimeInterval
    private let stateSaveInterval: TimeInterval
    private let uptimeProvider: () -> TimeInterval
    private let maximumUsageTickInterval: TimeInterval
    private let requireTrustedTime: Bool
    private let runtimeSessionID: String

    public private(set) var state: AgentState
    private var persistedState: AgentState
    private var lastStateSaveUptime: TimeInterval
    private var sentWarnings = Set<Int>()
    private var lastUsageTickUptime: TimeInterval?
    private var lastTickUsername: String?
    private var lastRemainingMinutes: Int?
    private var remainingWasLimited = false
    private var lastLockRequestUptime: TimeInterval?
    private var lastLockReason: String?

    public init(
        policyURL: URL,
        stateURL: URL,
        usernameProvider: @escaping () -> String,
        nowProvider: @escaping () -> Date = Date.init,
        helperSender: @escaping HelperSender,
        helperClearer: @escaping () throws -> Void = {},
        sessionLocker: @escaping SessionLocker = { _ in },
        shutdownSender: @escaping (Int) throws -> Void = { _ in },
        eventLogger: @escaping EventLogger = { _, _ in },
        lockRetryInterval: TimeInterval = 30,
        stateSaveInterval: TimeInterval = 30,
        uptimeProvider: @escaping () -> TimeInterval = ContinuousUptime.now,
        maximumUsageTickInterval: TimeInterval = 60,
        requireTrustedTime: Bool = false,
        runtimeSessionID: String = UUID().uuidString
    ) throws {
        self.policyURL = policyURL
        self.stateStore = StateStore(url: stateURL)
        self.usernameProvider = usernameProvider
        self.nowProvider = nowProvider
        self.helperSender = helperSender
        self.helperClearer = helperClearer
        self.sessionLocker = sessionLocker
        self.shutdownSender = shutdownSender
        self.eventLogger = eventLogger
        self.lockRetryInterval = lockRetryInterval
        self.stateSaveInterval = stateSaveInterval
        self.uptimeProvider = uptimeProvider
        self.maximumUsageTickInterval = maximumUsageTickInterval
        self.requireTrustedTime = requireTrustedTime
        self.runtimeSessionID = runtimeSessionID
        let loadedState = try stateStore.load(now: requireTrustedTime ? nil : nowProvider())
        state = loadedState
        persistedState = loadedState
        lastStateSaveUptime = uptimeProvider()
    }

    public var hasTrustedTime: Bool {
        trustedTimeContext(uptime: uptimeProvider()) != nil
    }

    public func trustedUnixTime() -> Int64? {
        guard let context = trustedTimeContext(uptime: uptimeProvider()) else { return nil }
        return Int64(context.now.timeIntervalSince1970)
    }

    public func synchronizeTime(serverTime: Int64, timezone: String) throws {
        guard TimeZone(identifier: timezone) != nil else { throw ServiceError.invalidTrustedTimezone }
        let uptime = uptimeProvider()
        let wasTrusted = trustedTimeContext(uptime: uptime) != nil
        state.trustedServerTime = serverTime
        state.trustedUptimeSeconds = uptime
        state.trustedTimezone = timezone
        state.trustedSessionID = runtimeSessionID
        let previousDate = state.currentDate
        guard let context = trustedTimeContext(uptime: uptime) else { throw ServiceError.untrustedTime }
        state = state.forToday(context.now, calendar: context.calendar)
        if state.currentDate != previousDate {
            resetUsageBaseline()
        }
        try persistState(force: !wasTrusted)
    }

    public func loadPolicy() throws -> Policy? {
        guard FileManager.default.fileExists(atPath: policyURL.path) else { return nil }
        return try JSONDecoder.kidPC.decode(Policy.self, from: Data(contentsOf: policyURL))
    }

    public func savePolicy(_ policy: Policy) throws {
        try policy.validate()
        try AtomicFile.write(try JSONEncoder.kidPC.encode(policy), to: policyURL)
    }

    public func tick() throws {
        guard let policy = try loadPolicy() else { return }
        let uptime = uptimeProvider()
        let timeContext = effectiveTimeContext(uptime: uptime)
        let previousDate = state.currentDate
        if let timeContext {
            state = state.forToday(timeContext.now, calendar: timeContext.calendar)
        } else {
            state = state.repairingImpossibleUsage()
        }
        if state.currentDate != previousDate {
            resetUsageBaseline()
        }
        let username = usernameProvider()
        guard !username.isEmpty else {
            resetUsageBaseline()
            lastLockRequestUptime = nil
            lastLockReason = nil
            try persistState()
            return
        }
        accountUsage(username: username, uptime: uptime)
        try sendRemainingIfChanged(policy: policy, username: username)
        let previousActiveLockReason = state.activeLockReason
        let decision = try timeContext.map {
            try Enforcement.evaluate(
                policy: policy,
                state: state,
                username: username,
                now: $0.now,
                calendar: $0.calendar
            )
        } ?? Enforcement.evaluateWithoutTrustedTime(policy: policy, state: state, username: username)
        if decision.shouldLock {
            if decision.reason == "manual", !policyHasTargets(policy) {
                try helperClearer()
                state.activeLockReason = nil
                state.lastPolicyVersion = policy.policyVersion
                resetLockRequest()
                try persistState(force: true)
                return
            }
            let users = decision.reason == "manual" ? lockTargets(policy: policy, username: username) : [username]
            let reason = decision.reason ?? "unknown"
            if shouldRequestLock(reason: reason, uptime: uptime) {
                try requestLock(reason: reason, users: users)
            }
            if state.activeLockReason != decision.reason {
                eventLogger("lock.requested", .object(["reason": .string(reason)]))
            }
            state.activeLockReason = decision.reason
            state.lastPolicyVersion = policy.policyVersion
        } else if let warning = decision.warningMinutes, sentWarnings.insert(warning).inserted {
            try helperSender(.object([
                "type": .string("warning"),
                "minutes": .integer(Int64(warning)),
                "users": .array([.string(username)]),
            ]))
        } else if state.activeLockReason == "manual" {
            if shouldRequestLock(reason: "manual", uptime: uptime) {
                try requestLock(reason: "manual", users: lockTargets(policy: policy, username: username))
            }
        } else if state.activeLockReason != nil {
            try helperClearer()
            state.activeLockReason = nil
            state.lastPolicyVersion = policy.policyVersion
            resetLockRequest()
        }
        try persistState(force: state.activeLockReason != previousActiveLockReason)
    }

    public func status() throws -> JSONValue {
        let policy = try loadPolicy()
        return .object([
            "policy_version": .integer(Int64(policy?.policyVersion ?? 0)),
            "policy": try policy.map(JSONValue.encode) ?? .null,
            "state": try JSONValue.encode(state),
            "current_user": .string(usernameProvider()),
            "time_trusted": .bool(hasTrustedTime),
        ])
    }

    public func handleCommand(_ body: JSONValue) throws -> JSONValue {
        guard let object = body.objectValue, let command = object["command"]?.stringValue else {
            throw ServiceError.invalidCommand
        }
        switch command {
        case "status": return try status()
        case "apply_policy":
            guard let value = object["policy"] else { throw ServiceError.invalidCommand }
            return try acceptPolicy(value.decode(Policy.self))
        case "set_limit":
            guard let minutes = object["minutes"]?.intValue else { throw ServiceError.invalidCommand }
            var policy = try nextPolicy()
            policy.dailyLimitMinutes = minutes
            sentWarnings.removeAll()
            var response = try acceptedObject(acceptPolicy(policy))
            response["daily_limit_minutes"] = .integer(Int64(minutes))
            return .object(response)
        case "add_lock_time":
            guard let time = object["time"]?.stringValue else { throw ServiceError.invalidCommand }
            var policy = try nextPolicy()
            policy.bedtimeWindows.append(BedtimeWindow(start: time, end: "23:59"))
            var response = try acceptedObject(acceptPolicy(policy))
            response["lock_times"] = .array(policy.bedtimeWindows.map { .string($0.start) })
            return .object(response)
        case "clear_usage_limit":
            var policy = try nextPolicy(); policy.dailyLimitMinutes = nil
            return try acceptPolicy(policy)
        case "clear_lock_times":
            var policy = try nextPolicy(); policy.bedtimeWindows = []
            return try acceptPolicy(policy)
        case "clear_all":
            var policy = try nextPolicy(); policy.dailyLimitMinutes = nil; policy.bedtimeWindows = []
            let response = try acceptPolicy(policy)
            try helperClearer()
            state.activeLockReason = nil
            state.temporaryUnlockUntil = nil
            resetLockRequest()
            try persistState(force: true)
            return response
        case "temporary_unlock":
            let deadline = try temporaryUnlockDeadline(object)
            try helperClearer()
            state.activeLockReason = nil
            state.temporaryUnlockUntil = ISO8601.string(deadline)
            resetLockRequest()
            try persistState(force: true)
            eventLogger("temporary_unlock.granted", .object(["until": .string(state.temporaryUnlockUntil!)]))
            return .object(["temporary_unlock_until": .string(state.temporaryUnlockUntil!)])
        case "cancel_temporary_unlock":
            state.temporaryUnlockUntil = nil
            try persistState(force: true)
            eventLogger("temporary_unlock.cancelled", .object([:]))
            return .object(["temporary_unlock_cancelled": .bool(true)])
        case "lock":
            let reason = object["reason"]?.stringValue ?? "manual"
            guard let policy = try loadPolicy(), policyHasTargets(policy) else {
                return .object(["lock_requested": .bool(false), "reason": .string(reason)])
            }
            try requestLock(reason: reason, users: lockTargets(policy: policy, username: usernameProvider()))
            state.activeLockReason = reason
            state.temporaryUnlockUntil = nil
            try persistState(force: true)
            eventLogger("lock.requested", .object(["reason": .string(reason)]))
            return .object(["lock_requested": .bool(true), "reason": .string(reason)])
        case "message":
            let text = object["message"]?.stringValue ?? ""
            guard let policy = try loadPolicy(), policyHasTargets(policy) else {
                return .object(["message_sent": .bool(false)])
            }
            let users = lockTargets(policy: policy, username: usernameProvider())
            guard !users.isEmpty else { return .object(["message_sent": .bool(false)]) }
            try helperSender(.object([
                "type": .string("message"),
                "text": .string(text),
                "users": .array(users.map(JSONValue.string)),
            ]))
            eventLogger("message.sent", .object(["length": .integer(Int64(text.count))]))
            return .object(["message_sent": .bool(true)])
        case "shutdown":
            let seconds = object["seconds"]?.intValue ?? 60
            try shutdownSender(seconds)
            eventLogger("shutdown.requested", .object(["seconds": .integer(Int64(seconds))]))
            return .object(["shutdown_requested": .bool(true), "seconds": .integer(Int64(seconds))])
        default:
            throw ServiceError.unknownCommand(command)
        }
    }

    private func nextPolicy() throws -> Policy {
        var policy = try loadPolicy() ?? Policy(deviceID: "local-device", policyVersion: 0, dailyLimitMinutes: nil)
        policy.policyVersion += 1
        policy.updatedAt = ISO8601.string(try commandTimeContext().now)
        return policy
    }

    private func acceptPolicy(_ policy: Policy) throws -> JSONValue {
        try savePolicy(policy)
        state.lastPolicyVersion = policy.policyVersion
        if !policyHasTargets(policy), state.activeLockReason == "manual" {
            try helperClearer()
            state.activeLockReason = nil
            resetLockRequest()
        }
        try persistState(force: true)
        eventLogger("policy.accepted", .object(["version": .integer(Int64(policy.policyVersion))]))
        return .object(["accepted_policy_version": .integer(Int64(policy.policyVersion))])
    }

    private func acceptedObject(_ value: JSONValue) throws -> [String: JSONValue] {
        guard let object = value.objectValue else { throw ServiceError.invalidCommand }
        return object
    }

    private func policyHasTargets(_ policy: Policy?) -> Bool {
        guard let policy else { return true }
        return policy.monitorAllUsers || !policy.monitoredUsers.isEmpty
    }

    private func lockTargets(policy: Policy, username: String) -> [String] {
        if policy.monitorAllUsers {
            return !username.isEmpty && Enforcement.userIsMonitored(policy: policy, username: username) ? [username] : []
        }
        return policy.monitoredUsers
    }

    private func requestLock(reason: String, users: [String]) throws {
        guard !users.isEmpty else { return }
        lastLockRequestUptime = uptimeProvider()
        lastLockReason = reason
        try helperSender(.object([
            "type": .string("lock"),
            "reason": .string(reason),
            "users": .array(users.map(JSONValue.string)),
        ]))
        do { try sessionLocker(users) }
        catch { eventLogger("lock.session_locker_failed", .object(["error": .string(String(describing: error))])) }
    }

    private func shouldRequestLock(reason: String, uptime: TimeInterval) -> Bool {
        guard lastLockReason == reason, let lastLockRequestUptime else { return true }
        return uptime - lastLockRequestUptime >= lockRetryInterval
    }

    private func resetLockRequest() {
        lastLockRequestUptime = nil
        lastLockReason = nil
    }

    private func persistState(force: Bool = false) throws {
        guard state != persistedState else { return }
        let uptime = uptimeProvider()
        guard force || uptime - lastStateSaveUptime >= stateSaveInterval else { return }
        try stateStore.save(state)
        persistedState = state
        lastStateSaveUptime = uptime
    }

    private func accountUsage(username: String, uptime: TimeInterval) {
        guard let previous = lastUsageTickUptime, lastTickUsername == username else {
            lastUsageTickUptime = uptime
            lastTickUsername = username
            return
        }
        lastUsageTickUptime = uptime
        lastTickUsername = username
        let elapsed = uptime - previous
        guard elapsed.isFinite, elapsed > 0, elapsed <= maximumUsageTickInterval else {
            if elapsed.isFinite, elapsed > maximumUsageTickInterval {
                eventLogger("usage.interval_discarded", .object([
                    "seconds": .integer(Int64(elapsed.rounded(.down))),
                ]))
            }
            return
        }
        state.usageSecondsByUser[username, default: 0] += Int(elapsed)
    }

    private func resetUsageBaseline() {
        lastUsageTickUptime = nil
        lastTickUsername = nil
    }

    private func sendRemainingIfChanged(policy: Policy, username: String) throws {
        let remaining = Enforcement.remainingDailyLimitMinutes(policy: policy, state: state, username: username)
        guard let remaining else {
            if remainingWasLimited {
                remainingWasLimited = false
                lastRemainingMinutes = nil
                try helperSender(.object(["type": .string("remaining"), "minutes": .null, "users": .array([.string(username)])]))
            }
            return
        }
        guard remaining != lastRemainingMinutes || !remainingWasLimited else { return }
        lastRemainingMinutes = remaining
        remainingWasLimited = true
        try helperSender(.object([
            "type": .string("remaining"),
            "minutes": .integer(Int64(remaining)),
            "users": .array([.string(username)]),
        ]))
    }

    private func temporaryUnlockDeadline(_ body: [String: JSONValue]) throws -> Date {
        let context = try commandTimeContext()
        let now = context.now
        if let minutes = body["minutes"]?.intValue {
            guard minutes >= 1, let deadline = context.calendar.date(byAdding: .minute, value: minutes, to: now) else {
                throw ServiceError.invalidTemporaryUnlock
            }
            return deadline
        }
        if body["until"]?.stringValue == "bedtime", let policy = try loadPolicy() {
            let calendar = context.calendar
            let deadlines = policy.bedtimeWindows.compactMap { window -> Date? in
                guard let clock = try? ClockTime(window.start) else { return nil }
                return calendar.date(bySettingHour: clock.minutes / 60, minute: clock.minutes % 60, second: 0, of: now)
            }.filter { $0 > now }
            if let deadline = deadlines.min() { return deadline }
        }
        if body["until"]?.stringValue == "bedtime" || body["until"]?.stringValue == "end_of_day" {
            return context.calendar.date(bySettingHour: 23, minute: 59, second: 59, of: now) ?? now
        }
        throw ServiceError.invalidTemporaryUnlock
    }

    private func effectiveTimeContext(uptime: TimeInterval) -> TrustedTimeContext? {
        if requireTrustedTime {
            return trustedTimeContext(uptime: uptime)
        }
        return TrustedTimeContext(now: nowProvider(), calendar: .current)
    }

    private func trustedTimeContext(uptime: TimeInterval) -> TrustedTimeContext? {
        guard let serverTime = state.trustedServerTime,
              let anchorUptime = state.trustedUptimeSeconds,
              let timezoneName = state.trustedTimezone,
              state.trustedSessionID == runtimeSessionID,
              let timezone = TimeZone(identifier: timezoneName),
              uptime.isFinite,
              anchorUptime.isFinite,
              uptime >= anchorUptime else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timezone
        let now = Date(timeIntervalSince1970: Double(serverTime) + uptime - anchorUptime)
        return TrustedTimeContext(now: now, calendar: calendar)
    }

    private func commandTimeContext() throws -> TrustedTimeContext {
        if let context = effectiveTimeContext(uptime: uptimeProvider()) { return context }
        throw ServiceError.untrustedTime
    }
}

public enum ServiceError: Error, Equatable {
    case invalidCommand
    case unknownCommand(String)
    case invalidTemporaryUnlock
    case invalidTrustedTimezone
    case untrustedTime
}
