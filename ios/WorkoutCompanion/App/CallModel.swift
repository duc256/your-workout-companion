import AVFoundation
import Foundation
import SwiftUI
import UIKit

/// What the server has just stored. Shown briefly; history keeps it.
struct SavedCard: Equatable {
    let sets: [LoggedSet]
    let corrected: Bool
}

@MainActor
final class CallModel: ObservableObject {
    @Published private(set) var status: CallSession.Status = .idle
    @Published private(set) var startedAt: Date?
    @Published private(set) var muted = false
    @Published private(set) var quiet = false
    @Published private(set) var effort = "normal"
    @Published private(set) var thinking = false
    @Published private(set) var isMock = false
    @Published private(set) var sets: [LoggedSet] = []
    @Published private(set) var screenText = ""
    @Published private(set) var screenStatus = ""
    /// The card is about a set that was understood, not about a problem.
    @Published private(set) var screenRecognized = false
    /// The server plays prepared test sounds: heard, but not the companion's voice.
    @Published private(set) var testSound = false
    /// Has the phone learned the gym sentences? Shown only with the mock voice, to judge the recognition tests.
    @Published private(set) var gymWords = GymLanguageModel.State.none
    private(set) var gymWordsProblem: String?
    @Published private(set) var notice = ""
    @Published private(set) var mockCaption = ""
    @Published private(set) var restRemaining: Int?
    @Published private(set) var listeningProblem: String?
    @Published private(set) var savedCard: SavedCard?
    @Published private(set) var memoryCard: MemoryCard?
    @Published var memoryConfirm: MemoryConfirm?
    @Published private(set) var playing = false
    /// Utterances sent and not yet finished by the server.
    @Published private(set) var awaiting: Set<String> = [] {
        didSet { if awaiting.isEmpty != oldValue.isEmpty { defaults.set(!awaiting.isEmpty, forKey: Self.unconfirmedKey) } }
    }
    private var lostWords = false

    let voice = VoiceLevel()
    var cardSeconds: Double = 5
    private var cardUntil: Double = 0
    private var memoryCardUntil: Double = 0
    private var confirmUntil: Double = 0
    /// A little less than the server's 60 seconds.
    static let confirmSeconds: Double = 55

    var canStopReply: Bool { playing || (status == .ready && !awaiting.isEmpty) }
    var preparing: Bool { status == .ready && thinking && !playing }

    static let sessionKey = "unendedSessionID"
    /// Only a yes or no, never the words: something was said and not yet confirmed when the app was last alive.
    static let unconfirmedKey = "unconfirmedUtterance"

    private let session: CallSession
    private let speech: SpeechSource
    private let audio: CallAudioPort
    private let memory: MemoryService?
    private let clock: () -> Double
    private let defaults: UserDefaults
    private var detector: TurnDetector
    private var timers: RestTimers
    private var ticker: Task<Void, Never>?
    private var listeningAllowed = false
    private var microphoneReady = false

    init(session: CallSession, speech: SpeechSource, audio: CallAudioPort, notifier: TimerNotifying,
         memory: MemoryService? = nil, defaults: UserDefaults = .standard, clock: @escaping () -> Double = CallModel.monotonic) {
        self.session = session
        self.speech = speech
        self.audio = audio
        self.memory = memory
        self.clock = clock
        self.defaults = defaults
        lostWords = defaults.bool(forKey: Self.unconfirmedKey)
        defaults.removeObject(forKey: Self.unconfirmedKey)
        detector = TurnDetector()
        timers = RestTimers(notifier: notifier, now: clock)
        session.onStatus = { [weak self] in self?.statusChanged($0) }
        session.onEvent = { [weak self] in self?.handle($0) }
        session.onUnconfirmed = { [weak self] texts in
            self?.notice = "Not confirmed, please check your history: " + texts.joined(separator: " / ")
        }
        speech.onText = { [weak self] in self?.heard($0) }
        speech.onSegmentEnd = { [weak self] in self?.detector.segmentEnded() }
        speech.onFailure = { [weak self] in self?.listeningProblem = $0.message }
        audio.onInterruption = { [weak self] in self?.interrupted($0) }
        audio.onProblem = { [weak self] in self?.listeningProblem = "The sound stopped working. End the call and start it again." }
        audio.onLevel = { [weak self] in self?.voice.add(rms: $0) }
        audio.onPlaying = { [weak self] on in
            self?.playing = on
            if !on { self?.voice.reset() }
        }
    }

    /// Keeps counting while the phone sleeps, unlike systemUptime.
    nonisolated static func monotonic() -> Double {
        Double(clock_gettime_nsec_np(CLOCK_MONOTONIC)) / 1_000_000_000
    }

    /// Nothing opens the microphone before this explicit call start.
    func start() async {
        let problem = await speech.prepare()
        microphoneReady = problem == nil
        listeningProblem = problem?.message
        do {
            try audio.start()
        } catch {
            microphoneReady = false
            listeningProblem = "Audio could not start."
        }
        startedAt = Date()
        session.start()
        ticker = Task { [weak self] in
            while !Task.isCancelled {
                self?.tick()
                try? await Task.sleep(nanoseconds: 200_000_000)
            }
        }
    }

    func tick() {
        if let utterance = detector.poll(now: clock()) {
            if utterance.text.count > WireProtocol.maxTextLength {
                notice = "That was too long to send. Please say it in parts."
            } else {
                submit(id: utterance.id, text: utterance.text, waitMs: utterance.waitMs)
            }
            if listening { speech.start() }  // a fresh transcript for the next utterance
        }
        for id in timers.due(connected: status == .ready) {
            session.transmit(.timerExpired(id))
        }
        let rest = timers.remaining.map { Int($0.rounded(.up)) }
        let shown = rest == 0 ? nil : rest
        if shown != restRemaining { restRemaining = shown }
        let words = speech.gymWords
        if words != gymWords {
            gymWordsProblem = words == .failed ? speech.gymWordsProblem : nil
            gymWords = words
        }
        if savedCard != nil, clock() >= cardUntil { expireCard() }
        if memoryCard != nil, clock() >= memoryCardUntil { memoryCard = nil }
        if memoryConfirm != nil, clock() >= confirmUntil { memoryConfirm = nil }
    }

    private func expireCard() {
        savedCard = nil
        // The card said it. A question in the same message stays until answered or dismissed.
        if screenStatus == "saved", !screenText.contains("?") { dismissMessage() }
    }

    func dismissMessage() {
        screenText = ""
        screenStatus = ""
        screenRecognized = false
        questionFrom = nil
    }

    private static let questions = ["not_saved", "question"]
    /// The utterance whose question is on screen.
    private var questionFrom: String?

    /// The server's question waits for one utterance only, so "no" or another subject ends it too.
    private func endQuestion(after done: TurnDone) {
        guard let asked = questionFrom, asked != done.utteranceID,
              ["silent", "spoken", "played", "withheld", "cut"].contains(done.outcome) else { return }
        dismissMessage()
    }

    private func show(saved items: [LoggedSet]) {
        guard !items.isEmpty else { return }
        savedCard = SavedCard(sets: items, corrected: items.contains { $0.revision > 1 })
        let voiceOver = UIAccessibility.isVoiceOverRunning
        cardUntil = clock() + (voiceOver ? cardSeconds * 2 : cardSeconds)
        if voiceOver { UIAccessibility.post(notification: .announcement, argument: "Saved. " + items[0].summary) }
    }

    private func show(memory update: MemoryUpdate) {
        guard !update.items.isEmpty else { return }
        memoryCard = MemoryCard(items: update.items, updated: update.action == "updated")
        let voiceOver = UIAccessibility.isVoiceOverRunning
        memoryCardUntil = clock() + (voiceOver ? cardSeconds * 2 : cardSeconds)
        if voiceOver { UIAccessibility.post(notification: .announcement, argument: update.action == "updated" ? "Memory updated" : "Memory saved") }
    }

    /// Only the button in the dialog calls this.
    func deleteAllMemories(_ asked: MemoryConfirm) async {
        memoryConfirm = nil
        guard let memory else { return }
        do {
            try await memory.deleteAll(confirmID: asked.confirmID)
            memoryCard = nil
        } catch {
            notice = "Nothing was deleted. Please ask again, or use the Memory page."
        }
    }

    private var listening: Bool { microphoneReady && listeningAllowed && !muted }

    private func updateCapture() {
        if listening {
            speech.start()
            audio.startCapture(Self.feed(speech))
        } else {
            speech.stop()
            audio.stopCapture()
            detector.clear()
        }
    }

    /// Built outside the main actor: the audio thread calls it.
    private nonisolated static func feed(_ speech: SpeechSource) -> (AVAudioPCMBuffer) -> Void {
        { buffer in speech.append(buffer) }
    }

    private func heard(_ text: String) {
        guard listening else { return }
        if let id = detector.update(text, now: clock()) { session.speechStarted(id) }
    }

    private func submit(id: String, text: String, waitMs: Int) {
        thinking = true
        awaiting.insert(id)
        notice = ""
        session.utterance(id: id, text: text, waitMs: waitMs)
    }

#if DEBUG
    /// Sets up a screenshot state. Sample data only.
    func preview(status new: CallSession.Status, level: Double = 0) {
        status = new
        isMock = false
        startedAt = Date()
        cardSeconds = 600
        if level > 0 {
            playing = true
            for _ in 0..<20 { voice.add(rms: Float(level / 6)) }
        }
    }

    /// Synthetic input for the simulator and tests. Uses the same path as speech.
    func submitTestLine(_ text: String) {
        let id = UUID().uuidString
        session.speechStarted(id)
        submit(id: id, text: text, waitMs: 700)
    }
#endif

    private func statusChanged(_ new: CallSession.Status) {
        status = new
        if new != .ready {
            listeningAllowed = false
            updateCapture()
        }
        if new == .ended { defaults.removeObject(forKey: Self.sessionKey) }
    }

    func handle(_ event: ServerEvent) {
        switch event {
        case .ready(let ready):
            defaults.set(ready.sessionID, forKey: Self.sessionKey)
            isMock = ready.mock
            quiet = ready.quiet
            effort = ready.effort
            sets = ready.sets
            audio.reset()
            awaiting = Set(session.pendingIDs)
            thinking = !awaiting.isEmpty
            timers.reconcile(ready.runningTimers, wallClock: Date())
            if muted { session.transmit(.mute(true)) }  // the server forgets mute on a new connection
            // Real speech goes only to a local mock server until a provider is approved for it.
            listeningAllowed = ready.mock
            if !ready.mock { notice = "Listening is off: the live voice service is approved for test lines only." }
            if !ready.voiceAvailable { notice = "The voice service is unavailable. Nothing will be spoken." }
            if lostWords {
                lostWords = false
                notice = "The app closed before your last words were confirmed. Saved sets are in your history; please say the rest again."
            }
            updateCapture()
        case .audio(let chunk):
            thinking = false
            if chunk.mock {
                // Mock "audio" is the words as bytes, not speech; show them instead of playing noise.
                if let data = Data(base64Encoded: chunk.pcmBase64) {
                    let words = String(decoding: data.prefix { $0 != 0 }, as: UTF8.self)
                    if !words.isEmpty { mockCaption = words }
                }
            } else {
                if isMock { testSound = true }
                audio.play(chunk)
            }
        case .audioStop(let id):
            audio.stop(utteranceID: id)
        case .screen(let screen):
            screenText = screen.text
            screenStatus = screen.status
            screenRecognized = screen.recognized == true && screen.status == "not_saved"
            questionFrom = Self.questions.contains(screen.status) ? screen.utteranceID : nil
        case .record(let update):
            for item in update.sets {
                if let index = sets.firstIndex(where: { $0.setID == item.setID }) {
                    sets[index] = item
                } else {
                    sets.append(item)
                }
            }
            if Self.questions.contains(screenStatus) { dismissMessage() }  // it was just answered
            if update.replayed != true { show(saved: update.sets) }
        case .turnDone(let done):
            thinking = false
            awaiting.remove(done.utteranceID)
            endQuestion(after: done)
            if done.outcome == "failed" { notice = "No reply from the voice service. Please say it again." }
        case .timerStarted(let timer):
            timers.started(timer.timerID, seconds: Double(timer.seconds))
        case .timerEnded(let timer):
            timers.ended(timer.timerID)
        case .state(let state):
            quiet = state.quiet
            effort = state.effort
            if let value = state.thinking { thinking = value }
        case .error(let error):
            notice = error.code == "voice_withheld" ? "That reply could not be checked, so it was not spoken." : error.message
        case .memoryUpdated(let update):
            show(memory: update)
        case .memoryRemoved(let ids):
            if let card = memoryCard, card.items.contains(where: { ids.contains($0.memoryID) }) { memoryCard = nil }
            if screenStatus == "memory" { dismissMessage() }  // it may show what was just removed
        case .memoryState(let state):
            if !state.on {
                memoryCard = nil
                if screenStatus == "memory" { dismissMessage() }
            }
        case .memoryConfirm(let asked):
            memoryConfirm = asked
            confirmUntil = clock() + Self.confirmSeconds
        case .sessionEnded:
            break
        }
    }

    func toggleMute() {
        muted.toggle()
        if !muted { listeningProblem = microphoneReady ? nil : listeningProblem }
        session.transmit(.mute(muted))
        updateCapture()
    }

    /// Only the user ends quiet. The server confirms with a state message.
    func toggleQuiet() {
        session.transmit(.quiet(!quiet))
    }

    /// Stops the reply now playing or still being prepared. Saved sets stay saved.
    func stopReply() {
        detector.clear()
        session.cancelReply()
        audio.reset()
        voice.reset()
        awaiting = []
        thinking = false
    }

    private func interrupted(_ began: Bool) {
        if began {
            speech.stop()
            detector.clear()
            notice = "Paused by another app."
        } else {
            notice = ""
            updateCapture()
        }
    }

    func end() {
        ticker?.cancel()
        speech.stop()
        audio.end()
        voice.reset()
        timers.removeAll()
        awaiting = []  // hanging up is a decision, not a crash
        if status == .ready { defaults.removeObject(forKey: Self.sessionKey) }
        session.end()
        // Give the server a moment to close the call; then stop regardless.
        Task { [session] in
            try? await Task.sleep(nanoseconds: 1_500_000_000)
            session.stop()
        }
    }
}
