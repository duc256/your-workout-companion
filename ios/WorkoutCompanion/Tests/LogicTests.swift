import XCTest
@testable import WorkoutCompanion

final class TurnDetectorTests: XCTestCase {
    func testSameVerdictsAsThePythonRules() {
        XCTAssertEqual(SpeechRules.completeness("Sixty five pounds for eight reps."), .complete)
        XCTAssertEqual(SpeechRules.completeness("I finished incline press, sixty pounds"), .unfinished)
        XCTAssertEqual(SpeechRules.completeness("Hang on a second"), .hold)
        XCTAssertEqual(SpeechRules.completeness("What did I lift last time?"), .question)
        XCTAssertEqual(SpeechRules.completeness("Same weight, nine reps this time."), .unsure)
        XCTAssertEqual(SpeechRules.completeness("and then"), .unfinished)
        XCTAssertEqual(SpeechRules.tokens("Sixty-five by eight"), ["65", "by", "8"])
    }

    func testAThreeSecondPauseInsideASetReportDoesNotEndIt() {
        var detector = TurnDetector(makeID: { "u1" })
        XCTAssertEqual(detector.update("I did sixty five pounds", now: 0), "u1")
        XCTAssertNil(detector.poll(now: 3))
        XCTAssertNil(detector.update("I did sixty five pounds for eight reps", now: 3.2))
        XCTAssertNil(detector.poll(now: 3.5))
        let done = detector.poll(now: 4.0)
        XCTAssertEqual(done?.id, "u1")
        XCTAssertEqual(done?.text, "I did sixty five pounds for eight reps")
        XCTAssertEqual(done.map { $0.waitMs >= 700 }, true)
        XCTAssertNil(detector.poll(now: 10), "released once")
    }

    func testSegmentsJoinAndClearDropsPendingSpeech() {
        var detector = TurnDetector(makeID: { "u1" })
        _ = detector.update("sixty five pounds", now: 0)
        detector.segmentEnded()
        _ = detector.update("for eight reps", now: 1)
        XCTAssertEqual(detector.text, "sixty five pounds for eight reps")
        detector.clear()
        XCTAssertNil(detector.poll(now: 20))
    }
}

final class TimerTests: XCTestCase {
    func testFiresOncePerConnectionAndReplacesTheOldTimer() {
        var time = 100.0
        let notifier = FakeNotifier()
        var timers = RestTimers(notifier: notifier, now: { time })
        timers.started(1, seconds: 90)
        timers.started(2, seconds: 5)
        XCTAssertEqual(notifier.cancelled, [1])
        timers.started(2, seconds: 5)
        XCTAssertEqual(notifier.scheduled, [1, 2])
        time = 106
        XCTAssertEqual(timers.due(connected: false), [])
        XCTAssertEqual(timers.due(connected: true), [2])
        XCTAssertEqual(timers.due(connected: true), [])
        timers.reconcile([RunningTimer(timerID: 2, seconds: 5, createdAt: "")], wallClock: Date())
        XCTAssertEqual(timers.due(connected: true), [2], "the server never got it, so report again")
        timers.ended(2)
        XCTAssertNil(timers.remaining)
    }

    func testTheServersCountWinsOverAWrongPhoneClock() {
        var time = 0.0
        var timers = RestTimers(notifier: FakeNotifier(), now: { time })
        let running = RunningTimer(timerID: 4, seconds: 90, createdAt: "2020-01-01T00:00:00+00:00", remainingMs: 40_000)
        timers.reconcile([running], wallClock: Date())
        XCTAssertEqual(timers.remaining ?? 0, 40, accuracy: 0.1)
        time = 10
        timers.reconcile([RunningTimer(timerID: 4, seconds: 90, createdAt: "", remainingMs: 5_000)], wallClock: Date())
        XCTAssertEqual(timers.remaining ?? 0, 30, accuracy: 0.1, "a timer this app knows keeps its own monotonic count")
        timers.reconcile([RunningTimer(timerID: 5, seconds: 60, createdAt: "", remainingMs: 999_000)], wallClock: Date())
        XCTAssertEqual(timers.remaining ?? 0, 60, accuracy: 0.1, "never longer than it was set for")
        timers.reconcile([], wallClock: Date())
        XCTAssertNil(timers.remaining)
    }

    func testAForgottenTimerIsEstimatedFromTheServerTime() throws {
        var timers = RestTimers(notifier: FakeNotifier(), now: { 0 })
        let created = try XCTUnwrap(RestTimers.date("2026-12-27T18:00:00.123456+00:00"))
        timers.reconcile([RunningTimer(timerID: 3, seconds: 90, createdAt: "2026-12-27T18:00:00.123456+00:00")],
                         wallClock: created.addingTimeInterval(30))
        XCTAssertEqual(timers.remaining ?? 0, 60, accuracy: 1)
    }
}

final class PlaybackQueueTests: XCTestCase {
    private func chunk(_ utterance: String, _ number: Int) -> AudioChunk {
        AudioChunk(utteranceID: utterance, chunk: number, sampleRate: 24000, kind: "factual", final: false, mock: false,
                   pcmBase64: Data([1, 0, 2, 0]).base64EncodedString())
    }

    func testOrderStopAndStaleAudio() throws {
        var queue = PlaybackQueue()
        _ = queue.accept(chunk("a", 1))
        let kept = try XCTUnwrap(queue.accept(chunk("b", 1)))
        XCTAssertNil(queue.accept(chunk("a", 1)), "repeated chunk")
        let again = queue.stop("a")
        XCTAssertEqual(again.map(\.utteranceID), ["b"])
        XCTAssertNil(queue.accept(chunk("a", 2)), "audio after stop")
        queue.played(kept.id)
        XCTAssertEqual(queue.items.count, 1, "a flushed buffer's late completion changes nothing")
        queue.reset()
        XCTAssertNotNil(queue.accept(chunk("a", 1)))
    }
}

final class TrustAndRecognitionTests: XCTestCase {
    private let pin = String(repeating: "ab", count: 32)

    func testOnlyPinnedHTTPSOrLoopbackIsAccepted() throws {
        XCTAssertNoThrow(try ServerIdentity(address: "https://192.168.1.20:8765", fingerprint: pin))
        XCTAssertNoThrow(try ServerIdentity(address: "http://127.0.0.1:8765", fingerprint: ""))
        XCTAssertThrowsError(try ServerIdentity(address: "http://192.168.1.20:8765", fingerprint: pin))
        XCTAssertThrowsError(try ServerIdentity(address: "https://192.168.1.20:8765", fingerprint: "1234"))
        XCTAssertThrowsError(try ServerIdentity(address: "https://user@192.168.1.20:8765", fingerprint: pin))
        let server = try ServerIdentity(address: "https://192.168.1.20:8765", fingerprint: pin.uppercased())
        XCTAssertEqual(server.socketURL.absoluteString, "wss://192.168.1.20:8765/v1/calls")
    }

    func testRecognitionFailsClosedAndIsAlwaysOnDevice() {
        XCTAssertNil(RecognitionProblem.check(speechAllowed: true, microphoneAllowed: true, hasRecognizer: true, onDevice: true, available: true))
        XCTAssertEqual(RecognitionProblem.check(speechAllowed: true, microphoneAllowed: true, hasRecognizer: true, onDevice: false, available: true), .noOnDeviceSupport)
        XCTAssertEqual(RecognitionProblem.check(speechAllowed: true, microphoneAllowed: false, hasRecognizer: true, onDevice: true, available: true), .microphoneDenied)
        XCTAssertTrue(OnDeviceRecognizer.makeRequest().requiresOnDeviceRecognition)
    }
}

final class LevelMeterTests: XCTestCase {
    func testSilenceIsStillAndSoundRisesThenSettles() {
        XCTAssertEqual(LevelMeter.next(0, rms: 0), 0)
        var level = LevelMeter.next(0, rms: 0.5)
        XCTAssertGreaterThan(level, 0.4)
        XCTAssertLessThanOrEqual(level, 1)
        for _ in 0..<40 { level = LevelMeter.next(level, rms: 0) }
        XCTAssertEqual(level, 0)
    }

    func testLoadTextNamesWhatIsKnown() {
        let set = LoggedSet(setID: 1, sessionID: "s", exercise: "row", weight: nil, unit: nil, loadBasis: "unspecified",
                            reps: nil, setNumber: 1, revision: 1, performedAt: "",
                            record: RecordStatus(isRecord: false, kind: nil, reason: nil))
        XCTAssertEqual(set.loadText, "weight unknown")
        XCTAssertEqual(set.repsText, "reps unknown")
    }
}
