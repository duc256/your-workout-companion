#if DEBUG
import AVFoundation
import SwiftUI

private final class SilentSpeech: SpeechSource {
    var onText: (String) -> Void = { _ in }
    var onSegmentEnd: () -> Void = {}
    var onFailure: (RecognitionProblem) -> Void = { _ in }
    func prepare() async -> RecognitionProblem? { nil }
    func start() {}
    func stop() {}
    func append(_ buffer: AVAudioPCMBuffer) {}
}

private final class SilentAudio: CallAudioPort {
    var onInterruption: (Bool) -> Void = { _ in }
    var onLevel: (Float) -> Void = { _ in }
    var onPlaying: (Bool) -> Void = { _ in }
    func start() throws {}
    func startCapture(_ handler: @escaping (AVAudioPCMBuffer) -> Void) {}
    func stopCapture() {}
    func play(_ chunk: AudioChunk) {}
    func stop(utteranceID: String) {}
    func reset() {}
    func end() {}
}

private final class NoTransport: Transport {
    func send(_ text: String) async throws {}
    func receive() async throws -> String { throw TransportFailure.lost }
    func close() {}
}

/// Keeps its state, so that the simulator tests can switch, edit and delete.
private final class SampleMemory: MemoryService {
    private var on: Bool
    private var followups = false
    private var items: [MemoryItem]
    init(on: Bool = true) {
        self.on = on
        items = SampleMemory.sample
    }

    private static var sample: [MemoryItem] {
        func item(_ id: Int, _ category: String, _ text: String, sensitive: Bool = false) -> MemoryItem {
            MemoryItem(memoryID: id, category: category, sensitive: sensitive, revision: 1, text: text, editText: text,
                       createdAt: "2026-12-28T18:00:00+00:00", updatedAt: "2026-12-28T18:00:00+00:00")
        }
        return [item(4, "note", "On December 28 you said: you have asthma.", sensitive: true),
                item(3, "event", "You have an interview on Wednesday, December 30."),
                item(2, "person", "Alex is your coworker."), item(1, "preference", "You like science fiction.")]
    }
    private var settings: MemorySettings { MemorySettings(on: on, followups: followups, count: items.count) }

    func memoryPage() async throws -> MemoryPage { MemoryPage(settings: settings, consentVersion: 1, items: items) }
    func setMemory(on: Bool?, followups: Bool?) async throws -> MemorySettings {
        if let on {
            self.on = on
            self.followups = false
        }
        if let followups { self.followups = followups }
        return settings
    }
    func editMemory(_ item: MemoryItem, text: String) async throws -> MemoryItem {
        let new = MemoryItem(memoryID: item.memoryID, category: item.category, sensitive: item.sensitive, revision: item.revision + 1, text: text,
                             editText: text, createdAt: item.createdAt, updatedAt: item.updatedAt)
        items = items.map { $0.memoryID == item.memoryID ? new : $0 }
        return new
    }
    func deleteMemory(_ item: MemoryItem) async throws { items.removeAll { $0.memoryID == item.memoryID } }
    func requestDeleteAll() async throws -> String { "sample" }
    func deleteAll(confirmID: String) async throws { items = [] }
}

/// Screens with labelled sample data, for screenshots only: launch with -previewScreen setup|preferences|home|menu|call|call-idle|call-speaking|call-muted|call-reconnect|call-memory|call-recognized|call-confirm|memory|memory-off.
struct PreviewScreen: View {
    let name: String
    @StateObject private var app = AppModel(store: MemoryStore())
    @MainActor private static let confirming: CallModel = {
        let model = sampleCall()
        model.handle(.memoryConfirm(MemoryConfirm(utteranceID: "sample", action: "turn_off", confirmID: "sample", count: 4)))
        return model
    }()

    @MainActor private static let recognized: CallModel = {
        let model = sampleCall()
        model.handle(.screen(ScreenText(utteranceID: "sample", text: "Incline dumbbell press, 60 pounds per hand, 10 reps.", status: "not_saved", recognized: true)))
        return model
    }()

    var body: some View {
        Group {
            switch name {
            case "call": CallView(model: Self.sampleCall(cards: true), end: {})
            case "call-idle": CallView(model: Self.sampleCall(), end: {})
            case "call-speaking": CallView(model: Self.sampleCall(level: 0.8), end: {})
            case "call-muted": CallView(model: Self.sampleCall(muted: true, quiet: true), end: {})
            case "call-reconnect": CallView(model: Self.sampleCall(status: .reconnecting(attempt: 1), cards: true), end: {})
            case "call-memory": CallView(model: Self.sampleCall(cards: true, memory: true), end: {})
            case "call-recognized": CallView(model: Self.recognized, end: {})
            case "call-confirm": CallView(model: Self.confirming, end: {})
            case "memory": NavigationStack { MemoryView(api: SampleMemory()) }
            case "memory-off": NavigationStack { MemoryView(api: SampleMemory(on: false)) }
            case "menu": MenuView(close: {})
            case "home": HomeView()
            case "preferences": PreferencesView(isOnboarding: true)
            default: EnrollView()
            }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            Text("SAMPLE DATA · preview").font(.caption2).foregroundStyle(Theme.warning)
                .frame(maxWidth: .infinity).background(Theme.background)
        }
        .environmentObject(app)
        .preferredColorScheme(.dark)
    }

    @MainActor
    static func sampleCall(status: CallSession.Status = .ready, level: Double = 0, muted: Bool = false,
                           quiet: Bool = false, cards: Bool = false, memory: Bool = false) -> CallModel {
        let model = CallModel(session: CallSession(makeTransport: { NoTransport() }), speech: SilentSpeech(),
                              audio: SilentAudio(), notifier: LocalNotifications())
        model.preview(status: status, level: level)
        if muted { model.toggleMute() }
        if quiet { model.handle(.state(CallState(quiet: true, muted: muted, effort: "normal", thinking: nil))) }
        if cards {
            let set = LoggedSet(setID: 1, sessionID: "sample", exercise: "incline dumbbell press", weight: 65, unit: "lb",
                                loadBasis: "per_hand", reps: 8, setNumber: 1, revision: 1, performedAt: "",
                                record: RecordStatus(isRecord: true, kind: "heaviest_weight", reason: nil))
            model.handle(.record(RecordUpdate(utteranceID: "sample", sets: [set])))
            model.handle(.timerStarted(TimerStarted(timerID: 1, seconds: 90)))
        }
        if memory {
            let item = MemoryItem(memoryID: 1, category: "event", sensitive: false, revision: 1, text: "You have an interview on Wednesday, December 30.",
                                  editText: nil, createdAt: "", updatedAt: "")
            model.handle(.memoryUpdated(MemoryUpdate(utteranceID: "sample", action: "saved", items: [item])))
        }
        model.tick()
        return model
    }
}
#endif
