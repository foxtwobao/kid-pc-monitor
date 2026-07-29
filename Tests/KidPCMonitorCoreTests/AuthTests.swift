import Foundation
import XCTest
@testable import KidPCMonitorCore

final class AuthTests: XCTestCase {
    func testSHA256Vector() {
        XCTAssertEqual(SHA256.digest(Data("abc".utf8)).hexString, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
    }

    func testHMACVector() {
        XCTAssertEqual(
            SHA256.hmac(key: Data("key".utf8), message: Data("The quick brown fox jumps over the lazy dog".utf8)).hexString,
            "f7bc83f430538424b13298e6aa6fb143ef4d59a14946175997479dbc2d1a3cd8"
        )
    }

    func testSignatureMatchesPythonImplementation() throws {
        let envelope = try AgentAuth.sign(
            body: .object(["command": .string("status")]),
            secret: Data("dev-secret".utf8),
            now: 1000,
            nonce: "abc"
        )
        XCTAssertEqual(envelope.signature, "57218ace8f1ea967df4f1968016cc0d574cce0a5d5c39c67a7a37d01706d465c")
        XCTAssertEqual(
            try AgentAuth.verify(envelope, secret: Data("dev-secret".utf8), now: 1001, nonceStore: NonceStore()),
            .object(["command": .string("status")])
        )
    }

    func testCanonicalJSONUsesPythonCompatibleUnicodeEscapes() throws {
        let value: JSONValue = .object(["message": .string("晚饭")])
        XCTAssertEqual(try CanonicalJSON.string(for: value), #"{"message":"\u665a\u996d"}"#)
    }

    func testReplayIsRejected() throws {
        let store = NonceStore()
        let envelope = try AgentAuth.sign(body: .object([:]), secret: Data("secret".utf8), now: 1000, nonce: "abc")
        _ = try AgentAuth.verify(envelope, secret: Data("secret".utf8), now: 1000, nonceStore: store)
        XCTAssertThrowsError(try AgentAuth.verify(envelope, secret: Data("secret".utf8), now: 1000, nonceStore: store))
    }

    func testTimeBootstrapCanVerifyWithoutLocalClock() throws {
        let envelope = try AgentAuth.sign(
            body: .object(["challenge": .string("abc")]),
            secret: Data("secret".utf8),
            now: 1,
            nonce: "bootstrap"
        )

        let body = try AgentAuth.verify(
            envelope,
            secret: Data("secret".utf8),
            now: 2_000_000_000,
            nonceStore: NonceStore(),
            maxSkewSeconds: nil
        )

        XCTAssertEqual(body, .object(["challenge": .string("abc")]))
    }

    func testVersionComparisonIsNumeric() {
        XCTAssertTrue(isNewerVersion("1.10.0", than: "1.9.9"))
        XCTAssertTrue(isNewerVersion("2.0", than: "1.99.99"))
        XCTAssertFalse(isNewerVersion("1.0.0", than: "1.0"))
        XCTAssertFalse(isNewerVersion("0.9.9", than: "1.0.0"))
    }
}
