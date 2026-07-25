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
}
