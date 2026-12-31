import XCTest
@testable import WorkoutCompanion

@MainActor
final class CallSessionTests: XCTestCase {
    private var links: [FakeTransport] = []

    private func makeSession() -> CallSession {
        CallSession(makeTransport: { let link = FakeTransport(); self.links.append(link); return link }, sleep: { _ in })
    }

    private func ready(_ session: CallSession) async {
        session.start()
        await waitUntil("a connection") { !links.isEmpty }
        links[0].deliver(readyMessage())
        await waitUntil("ready") { session.status == .ready }
    }

    func testOnlyUnfinishedUtterancesAreResentWithTheSameID() async {
        let session = makeSession()
        await ready(session)
        session.utterance(id: "done", text: "one", waitMs: 700)
        session.utterance(id: "open", text: "two", waitMs: 700)
        links[0].deliver(doneMessage(seq: 2, id: "done"))
        await waitUntil("turn done") { session.pendingIDs == ["open"] }
        links[0].fail(.lost)
        await waitUntil("a second connection") { links.count == 2 }
        links[1].deliver(readyMessage(resumed: true))
        await waitUntil("the resend") { links[1].sent.count == 2 }
        XCTAssertEqual(links[1].sent[0]["session_id"] as? String, "session-1")
        XCTAssertEqual(links[1].sentTypes(), ["hello", "utterance.final"])
        XCTAssertEqual(links[1].sent[1]["utterance_id"] as? String, "open")
        session.stop()
    }

    func testNothingIsResentIntoADifferentCall() async {
        let session = makeSession()
        var unconfirmed: [String] = []
        session.onUnconfirmed = { unconfirmed = $0 }
        await ready(session)
        session.utterance(id: "open", text: "two", waitMs: 700)
        links[0].fail(.lost)
        await waitUntil("a second connection") { links.count == 2 }
        links[1].deliver(readyMessage(session: "session-2"))
        await waitUntil("ready again") { session.status == .ready }
        XCTAssertEqual(unconfirmed, ["two"])
        XCTAssertEqual(links[1].sentTypes(), ["hello"])
        session.stop()
    }

    func testStaleAndUnreadableMessagesChangeNothing() async {
        let session = makeSession()
        var events = 0
        session.onEvent = { _ in events += 1 }
        await ready(session)
        links[0].deliver("garbage")
        links[0].deliver(doneMessage(seq: 1, id: "old"))
        await waitUntil("both ignored") { session.ignoredMessages == 2 }
        XCTAssertEqual(events, 1)
        session.stop()
    }

    func testARefusedTokenOrCertificateIsNotRetried() async {
        for (failure, expected) in [(TransportFailure.unauthorized, CallSession.Failure.unauthorized),
                                    (.certificateRejected, .certificateRejected),
                                    (.closed(code: 4409), .replacedByAnotherDevice)] {
            links = []
            let session = makeSession()
            session.start()
            await waitUntil("a connection") { !links.isEmpty }
            links[0].fail(failure)
            await waitUntil("failure") { session.status == .failed(expected) }
            XCTAssertEqual(links.count, 1)
        }
    }

    func testARefusalBeforeTheCallIsShownInsteadOfWaitingForever() async {
        for (code, expected) in [("fixture_only", CallSession.Failure.refused), ("hello_required", .unsupportedServer)] {
            links = []
            let session = makeSession()
            session.start()
            await waitUntil("a connection") { !links.isEmpty }
            links[0].deliver("{\"type\":\"error\",\"code\":\"\(code)\",\"message\":\"no\",\"retryable\":false}")
            await waitUntil("failure") { session.status == .failed(expected) }
            XCTAssertEqual(links.count, 1)
        }
    }

    func testAnUnnumberedErrorDuringACallChangesNothing() async {
        let session = makeSession()
        await ready(session)
        links[0].deliver("{\"type\":\"error\",\"code\":\"bad_message\",\"message\":\"no\",\"retryable\":false}")
        links[0].deliver(doneMessage(seq: 2, id: "x"))
        session.utterance(id: "open", text: "one", waitMs: 700)
        links[0].deliver(doneMessage(seq: 3, id: "open"))
        await waitUntil("still working") { session.pendingIDs.isEmpty }
        XCTAssertEqual(session.status, .ready)
        session.stop()
    }

    func testHangingUpNeverReconnects() async {
        let session = makeSession()
        await ready(session)
        session.end()
        await waitUntil("the goodbye") { links[0].sentTypes().contains("session.end") }
        links[0].fail(.lost)  // the connection drops before the server answers
        await waitUntil("ended") { session.status == .ended }
        XCTAssertEqual(links.count, 1)
    }

    func testReconnectingIsBounded() async {
        let session = CallSession(makeTransport: {
            let link = FakeTransport()
            link.fail(.lost)
            self.links.append(link)
            return link
        }, sleep: { _ in })
        session.start()
        await waitUntil("giving up") { session.status == .failed(.unreachable) }
        XCTAssertEqual(links.count, CallSession.retryDelays.count + 1)
    }
}

@MainActor
final class CallModelTests: XCTestCase {
    private let speech = FakeSpeech()
    private let audio = FakeAudio()
    private var link = FakeTransport()
    private var time = 0.0

    private func makeModel() -> (CallModel, CallSession) {
        let session = CallSession(makeTransport: { self.link }, sleep: { _ in })
        let model = CallModel(session: session, speech: speech, audio: audio, notifier: FakeNotifier(),
                              defaults: UserDefaults(suiteName: UUID().uuidString)!, clock: { self.time })
        return (model, session)
    }

    private func connected(mock: Bool = true) async -> (CallModel, CallSession) {
        let (model, session) = makeModel()
        await model.start()
        link.deliver(readyMessage(mock: mock))
        await waitUntil("ready") { model.status == .ready }
        return (model, session)
    }

    func testSpeechBecomesOneFinalTextAndNothingElseLeaves() async {
        let (model, _) = await connected()
        XCTAssertTrue(audio.capturing)
        speech.onText("sixty five pounds")
        speech.onText("sixty five pounds for eight reps")
        time = 1
        model.tick()
        await waitUntil("sending") { link.sent.count == 3 }
        XCTAssertEqual(link.sentTypes(), ["hello", "speech.start", "utterance.final"])
        model.end()
        XCTAssertFalse(audio.capturing)
    }

    func testMuteStopsListeningAndDropsPendingSpeech() async {
        let (model, _) = await connected()
        speech.onText("sixty five pounds for eight reps")
        model.toggleMute()
        XCTAssertFalse(speech.running)
        XCTAssertFalse(audio.capturing)
        time = 10
        model.tick()
        await waitUntil("mute") { link.sentTypes().contains("mute.set") }
        XCTAssertFalse(link.sentTypes().contains("utterance.final"))
        model.end()
    }

    func testALiveVoiceNeverReceivesRealSpeech() async {
        let (model, _) = await connected(mock: false)
        XCTAssertFalse(audio.capturing)
        speech.onText("sixty five pounds for eight reps")
        time = 10
        model.tick()
        XCTAssertFalse(link.sentTypes().contains("speech.start"))
        model.end()
    }

    func testNoOnDeviceSupportMeansNoCapture() async {
        speech.problem = .noOnDeviceSupport
        let (model, _) = await connected()
        XCTAssertFalse(audio.capturing)
        XCTAssertEqual(model.listeningProblem, RecognitionProblem.noOnDeviceSupport.message)
        model.end()
    }

    private func sampleSet(revision: Int = 1, weight: Double = 65) -> LoggedSet {
        LoggedSet(setID: 1, sessionID: "session-1", exercise: "incline dumbbell press", weight: weight, unit: "lb",
                  loadBasis: "per_hand", reps: 8, setNumber: 1, revision: revision, performedAt: "",
                  record: RecordStatus(isRecord: false, kind: nil, reason: nil))
    }

    func testSavedCardComesFromTheServerThenHidesAndACorrectionReplacesIt() async {
        let (model, _) = await connected()
        XCTAssertNil(model.savedCard)
        model.handle(.record(RecordUpdate(utteranceID: "a", sets: [sampleSet()])))
        model.handle(.screen(ScreenText(utteranceID: "a", text: "Done.", status: "saved")))
        XCTAssertEqual(model.savedCard?.corrected, false)
        model.handle(.record(RecordUpdate(utteranceID: "b", sets: [sampleSet(revision: 2, weight: 70)])))
        XCTAssertEqual(model.savedCard?.sets.map(\.weight), [70])
        XCTAssertEqual(model.savedCard?.corrected, true)
        model.handle(.timerStarted(TimerStarted(timerID: 1, seconds: 90)))
        model.tick()
        XCTAssertNotNil(model.restRemaining)  // both at once
        time = 6
        model.tick()
        XCTAssertNil(model.savedCard)
        XCTAssertEqual(model.screenText, "")
        time = 100
        model.tick()
        XCTAssertNil(model.restRemaining)
        model.end()
    }

    func testAQuestionStaysUntilItIsAnsweredOrDismissed() async {
        let (model, _) = await connected()
        let question = ScreenText(utteranceID: "a", text: "Pounds or kilograms?", status: "not_saved")
        model.handle(.screen(question))
        time = 100
        model.tick()
        XCTAssertEqual(model.screenStatus, "not_saved")
        model.handle(.record(RecordUpdate(utteranceID: "b", sets: [sampleSet()])))
        XCTAssertEqual(model.screenText, "")
        model.handle(.screen(question))
        model.dismissMessage()
        XCTAssertEqual(model.screenText, "")
        model.end()
    }

    func testAnUnderstoodSetIsNotLabelledAsAProblem() async throws {
        let (model, _) = await connected()
        let old = try JSONDecoder().decode(ScreenText.self, from: Data(#"{"utterance_id":"a","text":"How many reps?","status":"not_saved"}"#.utf8))
        model.handle(.screen(old))
        XCTAssertFalse(model.screenRecognized)
        let understood = try JSONDecoder().decode(ScreenText.self, from: Data(#"{"utterance_id":"b","text":"Squat, 135 pounds, 5 reps.","status":"not_saved","recognized":true}"#.utf8))
        model.handle(.screen(understood))
        XCTAssertTrue(model.screenRecognized)
        model.handle(.screen(ScreenText(utteranceID: "b", text: "Squat, 135 pounds, 5 reps.", status: "withheld", recognized: true)))
        XCTAssertFalse(model.screenRecognized, "a real problem keeps its own label")
        model.handle(.screen(understood))
        model.handle(.record(RecordUpdate(utteranceID: "c", sets: [sampleSet()])))
        XCTAssertEqual(model.screenText, "")
        XCTAssertFalse(model.screenRecognized)
        model.end()
    }

    func testPreparedTestSoundsArePlayedAndLabelled() async {
        let (model, _) = await connected()
        XCTAssertTrue(model.isMock)
        let words = Data("Hello".utf8).base64EncodedString()
        model.handle(.audio(AudioChunk(utteranceID: "a", chunk: 1, sampleRate: 24000, kind: "casual", final: true, mock: true, pcmBase64: words)))
        XCTAssertFalse(model.testSound)
        XCTAssertEqual(audio.played, [])
        model.handle(.audio(AudioChunk(utteranceID: "b", chunk: 1, sampleRate: 24000, kind: "casual", final: true, mock: false, pcmBase64: words)))
        XCTAssertTrue(model.testSound)
        XCTAssertEqual(audio.played, ["b"])
        model.end()
    }

    func testAQuestionEndsWithTheNextThingSaidEvenIfNothingIsSaved() async {
        let (model, _) = await connected()
        let question = ScreenText(utteranceID: "a", text: "Just to be sure, was it 50 pounds, 8 reps?", status: "not_saved")
        model.handle(.screen(question))
        model.handle(.turnDone(TurnDone(utteranceID: "a", outcome: "spoken", reason: "")))
        XCTAssertEqual(model.screenText, question.text)  // its own reply does not end it
        model.handle(.turnDone(TurnDone(utteranceID: "b", outcome: "ignored_muted", reason: "")))
        XCTAssertEqual(model.screenText, question.text)  // the server never heard that
        model.handle(.turnDone(TurnDone(utteranceID: "c", outcome: "silent", reason: "")))
        XCTAssertEqual(model.screenText, "")
        XCTAssertNil(model.savedCard)
        model.handle(.screen(ScreenText(utteranceID: "d", text: "Today: 65 pounds.", status: "history")))
        model.handle(.turnDone(TurnDone(utteranceID: "e", outcome: "played", reason: "")))
        XCTAssertEqual(model.screenText, "Today: 65 pounds.")  // only questions end this way
        model.end()
    }

    func testARepeatAfterADropUpdatesTheListWithoutANewCard() async {
        let (model, _) = await connected()
        model.handle(.record(RecordUpdate(utteranceID: "a", sets: [sampleSet()], replayed: true)))
        XCTAssertEqual(model.sets.count, 1)
        XCTAssertNil(model.savedCard)
        model.handle(.turnDone(TurnDone(utteranceID: "a", outcome: "silent", reason: "")))
        XCTAssertEqual(model.notice, "")
        model.end()
    }

    func testAnAppThatDiedMidSentenceSaysSoWithoutKeepingTheWords() async {
        let store = UserDefaults(suiteName: UUID().uuidString)!
        func open() async -> CallModel {
            link = FakeTransport()
            let model = CallModel(session: CallSession(makeTransport: { self.link }, sleep: { _ in }), speech: speech, audio: audio, notifier: FakeNotifier(),
                                  defaults: store, clock: { self.time })
            await model.start()
            link.deliver(readyMessage())
            await waitUntil("ready") { model.status == .ready }
            return model
        }
        let first = await open()
        XCTAssertEqual(first.notice, "")
        first.submitTestLine("my very private words")
        XCTAssertTrue(store.bool(forKey: CallModel.unconfirmedKey))
        XCTAssertFalse(store.dictionaryRepresentation().values.contains { "\($0)".contains("private words") })
        let second = await open()  // the app was killed and started again
        XCTAssertTrue(second.notice.contains("please say the rest again"))
        let third = await open()
        XCTAssertEqual(third.notice, "")
        first.end()
        second.end()
        third.end()
    }

    func testStopIsOfferedOnlyWhileThereIsAReply() async {
        let (model, _) = await connected()
        XCTAssertFalse(model.canStopReply)
        model.submitTestLine("hello")
        XCTAssertTrue(model.canStopReply)
        model.stopReply()
        XCTAssertFalse(model.canStopReply)
        audio.onPlaying(true)
        model.toggleMute()  // muting the microphone leaves the reply alone
        audio.onLevel(0.2)
        XCTAssertTrue(model.canStopReply)
        XCTAssertGreaterThan(model.voice.level, 0)
        audio.onPlaying(false)
        XCTAssertEqual(model.voice.level, 0)
        model.end()
    }

    func testStopAudioAndWithheldText() async throws {
        let (model, _) = await connected()
        model.handle(.audioStop(utteranceID: "a"))
        XCTAssertEqual(audio.stopped, ["a"])
        model.handle(.screen(ScreenText(utteranceID: "a", text: "65 pounds, 8 reps.", status: "withheld")))
        XCTAssertEqual(model.screenStatus, "withheld")
        model.end()
    }
}
