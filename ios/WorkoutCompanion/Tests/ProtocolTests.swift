import XCTest
@testable import WorkoutCompanion

final class ProtocolTests: XCTestCase {
    func testEveryRecordedServerMessageDecodesInOrder() throws {
        var last = 0
        let incoming = try Recorded.load().filter { !$0.outgoing }
        XCTAssertFalse(incoming.isEmpty)
        for item in incoming {
            let message: ServerMessage
            do {
                message = try ServerMessage.decode(item.text)
            } catch {
                return XCTFail("\(item.type) did not decode: \(item.text)")
            }
            let seq = try XCTUnwrap(message.seq)
            XCTAssertGreaterThan(seq, last)
            last = seq
        }
    }

    func testRecordedRecordCarriesTheServersFields() throws {
        guard case .record(let update) = try ServerMessage.decode(Recorded.first("record.updated").text).event else {
            return XCTFail("not a record")
        }
        let set = try XCTUnwrap(update.sets.first)
        XCTAssertEqual(set.weight, 60)
        XCTAssertEqual(set.unit, "lb")
        XCTAssertEqual(set.reps, 8)
        XCTAssertEqual(set.loadBasis, "per_hand")
        XCTAssertFalse(set.record.isRecord)
    }

    func testOutgoingMessagesHaveExactlyTheRecordedFields() throws {
        let cases: [(ClientMessage, String)] = [
            (.hello(sessionID: nil), "hello"), (.speechStart(utteranceID: "utterance-1"), "speech.start"),
            (.cancel, "cancel"), (.mute(true), "mute.set"), (.sessionEnd, "session.end"),
        ]
        for (message, type) in cases {
            let recorded = try Recorded.first(type, outgoing: true).object
            XCTAssertEqual(Set(message.object.keys), Set(recorded.keys), type)
        }
        let final = ClientMessage.utteranceFinal(utteranceID: "u", text: "t", endpointWaitMs: 700)
        XCTAssertEqual(Set(final.object.keys), Set(try Recorded.first("utterance.final", outgoing: true).object.keys))
    }

    func testClearingTheUnitSendsNullAndLeavingItOutSendsNothing() throws {
        func body(_ change: ProfileChange) throws -> [String: Any] {
            try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(change)) as? [String: Any])
        }
        XCTAssertTrue(try body(ProfileChange(clearsUnit: true))["preferred_unit"] is NSNull)
        XCTAssertEqual(try body(ProfileChange(preferredUnit: "kg"))["preferred_unit"] as? String, "kg")
        XCTAssertEqual(try body(ProfileChange(onboarding: "skipped")).count, 1)
    }

    func testVoicesComeFromTheServer() throws {
        func profile(_ more: String) throws -> Profile {
            try JSONDecoder().decode(Profile.self, from: Data("{\"preferred_name\":null,\"voice\":\"Kore\",\"onboarding\":\"done\",\"preferred_unit\":null\(more)}".utf8))
        }
        XCTAssertEqual(try profile(",\"voices\":[\"Aoede\",\"Kore\"]").voiceChoices, ["Aoede", "Kore"])
        XCTAssertEqual(try profile("").voiceChoices, ["Kore"], "an older server names none, so nothing is guessed")
        XCTAssertEqual(try profile(",\"voices\":[\"Leda\"]").voiceChoices, ["Kore", "Leda"])
    }

    func testUnreadableUnknownAndUnnumberedMessagesAreRejected() {
        XCTAssertThrowsError(try ServerMessage.decode("not json"))
        XCTAssertThrowsError(try ServerMessage.decode("{\"type\":\"surprise\",\"seq\":1}")) { error in
            XCTAssertEqual(error as? ProtocolError, .unknownType("surprise"))
        }
        XCTAssertThrowsError(try ServerMessage.decode("{\"type\":\"audio.stop\",\"seq\":1}"))
        XCTAssertThrowsError(try ServerMessage.decode("{\"type\":\"session.ended\"}"))
        XCTAssertNoThrow(try ServerMessage.decode("{\"type\":\"error\",\"code\":\"x\",\"message\":\"y\",\"retryable\":false}"))
    }
}
