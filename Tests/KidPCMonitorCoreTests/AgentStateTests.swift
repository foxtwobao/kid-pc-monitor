import Foundation
import XCTest
@testable import KidPCMonitorCore

final class AgentStateTests: XCTestCase {
    func testStateStoreClearsImpossibleSameDayUsage() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let calendar = Calendar.current
        let now = try XCTUnwrap(calendar.date(
            byAdding: .hour,
            value: 12,
            to: calendar.startOfDay(for: ISO8601.parse("2026-07-29T12:00:00Z")!)
        ))
        let today = AgentState.dayString(now, calendar: calendar)
        let store = StateStore(url: directory.appendingPathComponent("state.json"))
        try store.save(AgentState(
            currentDate: today,
            usageSecondsByUser: ["kid": 112_762_740],
            activeLockReason: "daily_limit",
            lastPolicyVersion: 7,
            unsentEventCursor: 3
        ))

        let repaired = try store.load(now: now)

        XCTAssertEqual(repaired.usageSecondsByUser, [:])
        XCTAssertEqual(repaired.activeLockReason, "daily_limit")
        XCTAssertEqual(repaired.lastPolicyVersion, 7)
        XCTAssertEqual(repaired.unsentEventCursor, 3)
        let persisted = try JSONDecoder.kidPC.decode(AgentState.self, from: Data(contentsOf: store.url))
        XCTAssertEqual(persisted, repaired)
    }

    func testStateStorePreservesPlausibleSameDayUsage() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let calendar = Calendar.current
        let now = try XCTUnwrap(calendar.date(
            byAdding: .hour,
            value: 12,
            to: calendar.startOfDay(for: ISO8601.parse("2026-07-29T12:00:00Z")!)
        ))
        let today = AgentState.dayString(now, calendar: calendar)
        let store = StateStore(url: directory.appendingPathComponent("state.json"))
        try store.save(AgentState(
            currentDate: today,
            usageSecondsByUser: ["kid": 90 * 60]
        ))

        let loaded = try store.load(now: now)

        XCTAssertEqual(loaded.usageSecondsByUser, ["kid": 90 * 60])
    }

    func testStateStoreCanLoadWithoutUsingLocalClockForRollover() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let calendar = Calendar.current
        let actualDay = calendar.startOfDay(for: ISO8601.parse("2026-07-29T12:00:00Z")!)
        let store = StateStore(url: directory.appendingPathComponent("state.json"))
        let stored = AgentState(
            currentDate: AgentState.dayString(actualDay, calendar: calendar),
            usageSecondsByUser: ["kid": 90 * 60]
        )
        try store.save(stored)

        let loaded = try store.load(now: nil)

        XCTAssertEqual(loaded, stored)
    }

    func testStateStoreDoesNotTreatEarlierTimeOfDayAsCorruptUsage() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let calendar = Calendar.current
        let dayStart = calendar.startOfDay(for: ISO8601.parse("2026-07-29T12:00:00Z")!)
        let earlyMorning = try XCTUnwrap(calendar.date(byAdding: .hour, value: 1, to: dayStart))
        let store = StateStore(url: directory.appendingPathComponent("state.json"))
        let stored = AgentState(
            currentDate: AgentState.dayString(dayStart, calendar: calendar),
            usageSecondsByUser: ["kid": 15 * 60 * 60]
        )
        try store.save(stored)

        let loaded = try store.load(now: earlyMorning)

        XCTAssertEqual(loaded, stored)
    }
}
