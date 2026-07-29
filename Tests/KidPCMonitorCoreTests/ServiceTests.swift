import Foundation
import XCTest
@testable import KidPCMonitorCore

final class ServiceTests: XCTestCase {
    func testCoreAppliesLimitAndLocks() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let policyURL = directory.appendingPathComponent("policy.json")
        let stateURL = directory.appendingPathComponent("state.json")
        var messages: [JSONValue] = []
        var lockedUsers: [[String]] = []
        let now = ISO8601.parse("2026-06-27T12:00:00Z")!
        let core = try KidServiceCore(
            policyURL: policyURL,
            stateURL: stateURL,
            usernameProvider: { "kid" },
            nowProvider: { now },
            helperSender: { messages.append($0) },
            sessionLocker: { lockedUsers.append($0) }
        )
        let response = try core.handleCommand(.object([
            "command": .string("set_limit"),
            "minutes": .integer(0),
        ]))
        XCTAssertEqual(response.objectValue?["daily_limit_minutes"], .integer(0))
        var policy = try XCTUnwrap(core.loadPolicy())
        policy.monitoredUsers = ["kid"]
        try core.savePolicy(policy)
        try core.tick()
        XCTAssertEqual(messages.last?.objectValue?["type"], .string("lock"))
        XCTAssertEqual(lockedUsers, [["kid"]])
    }

    func testApplyPolicyCommandAcceptsServerJSON() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let core = try KidServiceCore(
            policyURL: directory.appendingPathComponent("policy.json"),
            stateURL: directory.appendingPathComponent("state.json"),
            usernameProvider: { "kid" },
            helperSender: { _ in }
        )
        let policy = Policy(deviceID: "device", policyVersion: 4, dailyLimitMinutes: 45, monitoredUsers: ["kid"])
        let response = try core.handleCommand(.object([
            "command": .string("apply_policy"),
            "policy": try JSONValue.encode(policy),
        ]))
        XCTAssertEqual(response.objectValue?["accepted_policy_version"], .integer(4))
        XCTAssertEqual(try core.loadPolicy()?.dailyLimitMinutes, 45)
    }

    func testLockRetriesAreThrottledAndUnlockDetectionRearmsImmediately() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        var now = ISO8601.parse("2026-06-27T12:00:00Z")!
        var uptime: TimeInterval = 100
        var username = "kid"
        var lockCount = 0
        let core = try KidServiceCore(
            policyURL: directory.appendingPathComponent("policy.json"),
            stateURL: directory.appendingPathComponent("state.json"),
            usernameProvider: { username },
            nowProvider: { now },
            helperSender: { _ in },
            sessionLocker: { _ in lockCount += 1 },
            lockRetryInterval: 30,
            uptimeProvider: { uptime }
        )
        try core.savePolicy(Policy(
            deviceID: "device",
            policyVersion: 1,
            dailyLimitMinutes: 0,
            monitoredUsers: ["kid"]
        ))

        try core.tick()
        let persisted = try StateStore(url: directory.appendingPathComponent("state.json")).load(now: now)
        XCTAssertEqual(persisted.activeLockReason, "daily_limit")
        now.addTimeInterval(1)
        try core.tick()
        XCTAssertEqual(lockCount, 1)

        username = ""
        try core.tick()
        username = "kid"
        now.addTimeInterval(1)
        uptime += 1
        try core.tick()
        XCTAssertEqual(lockCount, 2)

        now.addTimeInterval(30)
        uptime += 30
        try core.tick()
        XCTAssertEqual(lockCount, 3)
    }

    func testUsageUsesUptimeAndDiscardsLongTickGaps() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let calendar = Calendar.current
        var now = try XCTUnwrap(calendar.date(
            byAdding: .hour,
            value: 12,
            to: calendar.startOfDay(for: ISO8601.parse("2026-07-29T12:00:00Z")!)
        ))
        var uptime: TimeInterval = 100
        var events: [String] = []
        let core = try KidServiceCore(
            policyURL: directory.appendingPathComponent("policy.json"),
            stateURL: directory.appendingPathComponent("state.json"),
            usernameProvider: { "kid" },
            nowProvider: { now },
            helperSender: { _ in },
            eventLogger: { type, _ in events.append(type) },
            uptimeProvider: { uptime }
        )
        try core.savePolicy(Policy(
            deviceID: "device",
            policyVersion: 1,
            dailyLimitMinutes: 120,
            monitoredUsers: ["kid"]
        ))

        try core.tick()
        now.addTimeInterval(8 * 60 * 60)
        uptime += 1
        try core.tick()
        XCTAssertEqual(core.state.usageSecondsByUser["kid"], 1)

        now.addTimeInterval(1)
        uptime += 60 * 60
        try core.tick()
        XCTAssertEqual(core.state.usageSecondsByUser["kid"], 1)
        XCTAssertEqual(events, ["usage.interval_discarded"])
    }

    func testUsageBaselineResetsAtTheStartOfANewDay() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let calendar = Calendar.current
        let dayStart = calendar.startOfDay(for: ISO8601.parse("2026-07-29T12:00:00Z")!)
        var now = try XCTUnwrap(calendar.date(byAdding: .second, value: 86_399, to: dayStart))
        let expectedNextDate = AgentState.dayString(try XCTUnwrap(calendar.date(byAdding: .day, value: 1, to: dayStart)))
        var uptime: TimeInterval = 100
        let core = try KidServiceCore(
            policyURL: directory.appendingPathComponent("policy.json"),
            stateURL: directory.appendingPathComponent("state.json"),
            usernameProvider: { "kid" },
            nowProvider: { now },
            helperSender: { _ in },
            uptimeProvider: { uptime }
        )
        try core.savePolicy(Policy(
            deviceID: "device",
            policyVersion: 1,
            dailyLimitMinutes: 120,
            monitoredUsers: ["kid"]
        ))

        try core.tick()
        now.addTimeInterval(2)
        uptime += 2
        try core.tick()

        XCTAssertEqual(core.state.currentDate, expectedNextDate)
        XCTAssertEqual(core.state.usageSecondsByUser, [:])
    }

    func testTrustedClockIgnoresLocalDateAndTimezoneChanges() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        var localNow = ISO8601.parse("2035-01-01T00:00:00Z")!
        var uptime: TimeInterval = 100
        let serverNow = ISO8601.parse("2026-07-29T12:00:00Z")!
        let core = try KidServiceCore(
            policyURL: directory.appendingPathComponent("policy.json"),
            stateURL: directory.appendingPathComponent("state.json"),
            usernameProvider: { "kid" },
            nowProvider: { localNow },
            helperSender: { _ in },
            uptimeProvider: { uptime },
            requireTrustedTime: true
        )
        try core.savePolicy(Policy(
            deviceID: "device",
            policyVersion: 1,
            dailyLimitMinutes: 120,
            monitoredUsers: ["kid"]
        ))
        try core.synchronizeTime(
            serverTime: Int64(serverNow.timeIntervalSince1970),
            timezone: "UTC"
        )

        try core.tick()
        localNow = ISO8601.parse("2045-12-31T23:59:59Z")!
        uptime += 1
        try core.tick()

        XCTAssertEqual(core.state.currentDate, "2026-07-29")
        XCTAssertEqual(core.state.usageSecondsByUser["kid"], 1)
        XCTAssertTrue(core.hasTrustedTime)
    }

    func testTrustedTimezoneDrivesBedtimeEnforcement() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let uptime: TimeInterval = 100
        var messages: [JSONValue] = []
        let serverNow = ISO8601.parse("2026-07-29T14:00:00Z")!
        let core = try KidServiceCore(
            policyURL: directory.appendingPathComponent("policy.json"),
            stateURL: directory.appendingPathComponent("state.json"),
            usernameProvider: { "kid" },
            nowProvider: { ISO8601.parse("2045-01-01T00:00:00Z")! },
            helperSender: { messages.append($0) },
            uptimeProvider: { uptime },
            requireTrustedTime: true
        )
        try core.savePolicy(Policy(
            deviceID: "device",
            policyVersion: 1,
            dailyLimitMinutes: nil,
            bedtimeWindows: [BedtimeWindow(start: "21:00", end: "23:00")],
            monitoredUsers: ["kid"]
        ))
        try core.synchronizeTime(
            serverTime: Int64(serverNow.timeIntervalSince1970),
            timezone: "Asia/Shanghai"
        )

        try core.tick()

        XCTAssertEqual(messages.last?.objectValue?["reason"], .string("bedtime"))
    }

    func testMissingTrustedTimeFailsClosedForBedtimePolicy() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        var messages: [JSONValue] = []
        let core = try KidServiceCore(
            policyURL: directory.appendingPathComponent("policy.json"),
            stateURL: directory.appendingPathComponent("state.json"),
            usernameProvider: { "kid" },
            nowProvider: { ISO8601.parse("2045-01-01T00:00:00Z")! },
            helperSender: { messages.append($0) },
            uptimeProvider: { 100 },
            requireTrustedTime: true
        )
        try core.savePolicy(Policy(
            deviceID: "device",
            policyVersion: 1,
            dailyLimitMinutes: nil,
            bedtimeWindows: [BedtimeWindow(start: "21:00", end: "23:00")],
            monitoredUsers: ["kid"]
        ))

        try core.tick()

        XCTAssertEqual(messages.last?.objectValue?["reason"], .string("untrusted_time"))
        XCTAssertFalse(core.hasTrustedTime)
    }

    func testPersistedTimeAnchorIsRejectedAfterAgentRestart() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let policyURL = directory.appendingPathComponent("policy.json")
        let stateURL = directory.appendingPathComponent("state.json")
        var uptime: TimeInterval = 100
        let first = try KidServiceCore(
            policyURL: policyURL,
            stateURL: stateURL,
            usernameProvider: { "kid" },
            helperSender: { _ in },
            uptimeProvider: { uptime },
            requireTrustedTime: true,
            runtimeSessionID: "first-session"
        )
        try first.savePolicy(Policy(
            deviceID: "device",
            policyVersion: 1,
            dailyLimitMinutes: nil,
            bedtimeWindows: [BedtimeWindow(start: "21:00", end: "23:00")],
            monitoredUsers: ["kid"]
        ))
        try first.synchronizeTime(
            serverTime: Int64(ISO8601.parse("2026-07-29T12:00:00Z")!.timeIntervalSince1970),
            timezone: "UTC"
        )
        uptime += 10

        var messages: [JSONValue] = []
        let restarted = try KidServiceCore(
            policyURL: policyURL,
            stateURL: stateURL,
            usernameProvider: { "kid" },
            helperSender: { messages.append($0) },
            uptimeProvider: { uptime },
            requireTrustedTime: true,
            runtimeSessionID: "second-session"
        )
        try restarted.tick()

        XCTAssertFalse(restarted.hasTrustedTime)
        XCTAssertEqual(messages.last?.objectValue?["reason"], .string("untrusted_time"))
    }
}
