import Foundation
import XCTest
@testable import KidPCMonitorCore

final class PolicyTests: XCTestCase {
    private func policy(limit: Int? = 60) -> Policy {
        Policy(
            deviceID: "kid-pc-1",
            policyVersion: 1,
            dailyLimitMinutes: limit,
            bedtimeWindows: [BedtimeWindow(start: "21:00", end: "07:00")],
            monitoredUsers: ["kid"],
            warningMinutes: [15, 5, 1],
            updatedAt: "2026-06-27T00:00:00Z"
        )
    }

    private func state(seconds: Int, unlock: String? = nil, reason: String? = nil) -> AgentState {
        AgentState(
            currentDate: "2026-06-27",
            usageSecondsByUser: ["kid": seconds],
            activeLockReason: reason,
            lastPolicyVersion: 1,
            temporaryUnlockUntil: unlock
        )
    }

    func testPolicyRoundTripUsesServerFieldNames() throws {
        let data = try JSONEncoder.kidPC.encode(policy(limit: 45))
        let object = try JSONSerialization.jsonObject(with: data) as! [String: Any]
        XCTAssertEqual(object["device_id"] as? String, "kid-pc-1")
        XCTAssertEqual(object["daily_limit_minutes"] as? Int, 45)
        XCTAssertEqual(try JSONDecoder.kidPC.decode(Policy.self, from: data), policy(limit: 45))
    }

    func testDailyLimitAndBedtimeDecisions() throws {
        var utc = Calendar(identifier: .gregorian)
        utc.timeZone = TimeZone(secondsFromGMT: 0)!
        let noon = ISO8601.parse("2026-06-27T12:00:00Z")!
        let night = ISO8601.parse("2026-06-27T22:00:00Z")!
        XCTAssertEqual(
            try Enforcement.evaluate(policy: policy(), state: state(seconds: 3600), username: "kid", now: noon, calendar: utc),
            EnforcementDecision(shouldLock: true, reason: "daily_limit", warningMinutes: nil)
        )
        XCTAssertEqual(
            try Enforcement.evaluate(policy: policy(limit: 999), state: state(seconds: 0), username: "kid", now: night, calendar: utc).reason,
            "bedtime"
        )
    }

    func testWarningAndTemporaryUnlock() throws {
        var utc = Calendar(identifier: .gregorian)
        utc.timeZone = TimeZone(secondsFromGMT: 0)!
        let now = ISO8601.parse("2026-06-27T12:00:00Z")!
        XCTAssertEqual(
            try Enforcement.evaluate(policy: policy(), state: state(seconds: 55 * 60), username: "kid", now: now, calendar: utc).warningMinutes,
            5
        )
        XCTAssertFalse(
            try Enforcement.evaluate(
                policy: policy(),
                state: state(seconds: 3600, unlock: "2026-06-27T13:00:00Z"),
                username: "kid",
                now: now,
                calendar: utc
            ).shouldLock
        )
    }

    func testMonitoringRulesMatchQualifiedNames() {
        XCTAssertTrue(Enforcement.userIsMonitored(policy: policy(), username: "MAC\\kid"))
        var all = policy()
        all.monitoredUsers = []
        all.monitorAllUsers = true
        all.exemptUsers = ["parent"]
        XCTAssertFalse(Enforcement.userIsMonitored(policy: all, username: "parent"))
        XCTAssertTrue(Enforcement.userIsMonitored(policy: all, username: "kid"))
    }
}
