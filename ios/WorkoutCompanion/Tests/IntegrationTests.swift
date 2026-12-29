import XCTest
@testable import WorkoutCompanion

/// Runs against a real backend with its mock voice, when CI provides one. Skipped otherwise.
/// Fictional data only; a test line stands in for recognized speech.
@MainActor
final class IntegrationTests: XCTestCase {
    private func setting(_ name: String) throws -> String {
        guard let value = ProcessInfo.processInfo.environment[name], !value.isEmpty else {
            throw XCTSkip("no test server (\(name) not set)")
        }
        return value
    }

    func testWrongCertificateFingerprintIsRefused() async throws {
        let server = try ServerIdentity(address: try setting("YWC_URL"), fingerprint: String(repeating: "0", count: 64))
        do {
            _ = try await APIClient(server: server).enroll(code: "AAAAAAAAAA", deviceName: "test")
            XCTFail("a wrong certificate was accepted")
        } catch {
            XCTAssertEqual(error as? APIError, .certificateRejected)
        }
    }

    func testEnrollThenASetIsSavedOnlyWhenAsked() async throws {
        let server = try ServerIdentity(address: try setting("YWC_URL"), fingerprint: try setting("YWC_FINGERPRINT"))
        let client = APIClient(server: server)
        let credentials = try await client.enroll(code: try setting("YWC_CODE"), deviceName: "simulator test")

        var events: [ServerEvent] = []
        let call = CallSession(makeTransport: { SocketTransport(credentials: credentials) })
        call.onEvent = { events.append($0) }
        call.start()
        await waitUntil("ready") { call.status == .ready }
        call.utterance(id: UUID().uuidString, text: "I finished incline press, sixty pounds per hand for eight reps.", waitMs: 700)
        await waitUntil("turn done") { events.contains { if case .turnDone = $0 { return true }; return false } }
        XCTAssertFalse(events.contains { if case .record = $0 { return true }; return false })
        events = []
        call.utterance(id: UUID().uuidString, text: "Save that set.", waitMs: 700)
        await waitUntil("saved") { events.contains { if case .turnDone(let done) = $0 { return done.outcome == "silent" }; return false } }
        XCTAssertTrue(events.contains { if case .record(let update) = $0 { return update.sets.first?.weight == 60 }; return false })
        XCTAssertFalse(events.contains { if case .audio = $0 { return true }; return false })
        let sets = try await client.sets(sessionID: try XCTUnwrap(call.sessionID), token: credentials.token)
        XCTAssertEqual(sets.count, 1)

        let cleared = try await client.update(ProfileChange(clearsUnit: true), token: credentials.token)
        XCTAssertNil(cleared.preferredUnit)
        XCTAssertTrue(cleared.voiceChoices.contains("Kore"))

        let memory = RemoteMemory(api: client, token: credentials.token)
        let before = try await memory.memoryPage()
        XCTAssertEqual(before.settings, MemorySettings(on: false, followups: false, count: 0))
        let settings = try await memory.setMemory(on: true, followups: nil)
        XCTAssertTrue(settings.on)
        events = []
        call.utterance(id: UUID().uuidString, text: "Alex is my coworker.", waitMs: 700)
        await waitUntil("remembered") { events.contains { if case .memoryUpdated = $0 { return true }; return false } }
        let page = try await memory.memoryPage()
        let kept = try XCTUnwrap(page.items.first)
        XCTAssertEqual(kept.text, "Alex is your coworker.")
        let edited = try await memory.editMemory(kept, text: "Alex is your boss.")
        XCTAssertEqual(edited.revision, 2)
        let ticket = try await memory.requestDeleteAll()
        try await memory.deleteAll(confirmID: ticket)
        let after = try await memory.memoryPage()
        XCTAssertEqual(after.items, [])
        call.end()
        await waitUntil("ended") { call.status == .ended }

        do {
            _ = try await client.profile(token: "wrong")
            XCTFail("a wrong token was accepted")
        } catch {
            XCTAssertEqual(error as? APIError, .unauthorized)
        }
    }
}
