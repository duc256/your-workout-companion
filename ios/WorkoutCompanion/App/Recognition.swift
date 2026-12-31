import AVFoundation
import Speech

enum RecognitionProblem: Equatable {
    case speechDenied, microphoneDenied, unsupportedLocale, noOnDeviceSupport, unavailable, failing

    var message: String {
        switch self {
        case .speechDenied: return "Speech recognition is not allowed. Enable it in Settings."
        case .microphoneDenied: return "Microphone access is not allowed. Enable it in Settings."
        case .unsupportedLocale: return "Speech recognition does not support English (US) here."
        case .noOnDeviceSupport: return "This device cannot recognize speech on its own, so listening is off. Nothing is sent to a cloud recognizer."
        case .unavailable: return "Speech recognition is unavailable right now."
        case .failing: return "Speech recognition keeps stopping. Mute and unmute to try again."
        }
    }

    /// Fail closed: every condition must hold before any audio is read.
    static func check(speechAllowed: Bool, microphoneAllowed: Bool, hasRecognizer: Bool,
                      onDevice: Bool, available: Bool) -> RecognitionProblem? {
        if !speechAllowed { return .speechDenied }
        if !microphoneAllowed { return .microphoneDenied }
        if !hasRecognizer { return .unsupportedLocale }
        if !onDevice { return .noOnDeviceSupport }
        if !available { return .unavailable }
        return nil
    }
}

/// Text from speech. Audio goes in and is never stored or sent anywhere.
protocol SpeechSource: AnyObject {
    var onText: (String) -> Void { get set }
    var onSegmentEnd: () -> Void { get set }
    var onFailure: (RecognitionProblem) -> Void { get set }
    func prepare() async -> RecognitionProblem?
    func start()
    func stop()
    func append(_ buffer: AVAudioPCMBuffer)
    /// Whether the phone has learned the gym sentences and uses them.
    var gymWords: GymLanguageModel.State { get }
    /// Why it does not, without anything that was said.
    var gymWordsProblem: String? { get }
}

extension SpeechSource {
    var gymWords: GymLanguageModel.State { .none }  // for stand-ins without a recognizer
    var gymWordsProblem: String? { nil }
}

final class OnDeviceRecognizer: SpeechSource {
    var onText: (String) -> Void = { _ in }
    var onSegmentEnd: () -> Void = {}
    var onFailure: (RecognitionProblem) -> Void = { _ in }

    private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
    private let lock = NSLock()
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var generation = 0
    private var errors: [Date] = []
    private let language: GymLanguageModel

    init(language: GymLanguageModel = .shared) {
        self.language = language
    }

    var gymWords: GymLanguageModel.State { language.state }
    var gymWordsProblem: String? { language.problem }

    /// Words to expect, so that "log it" is not written as "luggage". General lifting words only, nothing about the user.
    /// Apple asks for one or two words each and at most 100.
    static let expected = [
        "log it", "log that", "save it", "save that", "save set", "keep it", "finished", "actually", "same weight", "another set",
        "reps", "for reps", "eight reps", "ten reps", "moving on", "sets", "pounds", "kilograms", "per hand", "per side", "in total", "rest timer", "last time",
        "incline", "incline press", "incline dumbbell", "bench press", "dumbbell press", "shoulder press", "overhead press", "leg press", "squat", "squats", "deadlift", "deadlifts",
        "barbell rows", "dumbbell rows", "barbell curls", "dumbbell curls", "lat pulldown", "lateral raises", "lunges", "hip thrust", "leg curls", "leg extensions",
        "stay quiet", "talk now",
    ]

    static func makeRequest(language: SFSpeechLanguageModel.Configuration? = nil) -> SFSpeechAudioBufferRecognitionRequest {
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.requiresOnDeviceRecognition = true  // no cloud fallback, on every request
        request.shouldReportPartialResults = true
        request.taskHint = .dictation
        request.contextualStrings = expected
        if let language { request.customizedLanguageModel = language }  // Apple allows it only for on-device requests
        return request
    }

    func prepare() async -> RecognitionProblem? {
        let speech = await withCheckedContinuation { continuation in
            SFSpeechRecognizer.requestAuthorization { continuation.resume(returning: $0 == .authorized) }
        }
        let microphone = await AVAudioApplication.requestRecordPermission()
        if speech { language.prepare() }  // in the background; the call does not wait for it
        return RecognitionProblem.check(speechAllowed: speech, microphoneAllowed: microphone,
                                        hasRecognizer: recognizer != nil,
                                        onDevice: recognizer?.supportsOnDeviceRecognition ?? false,
                                        available: recognizer?.isAvailable ?? false)
    }

    func start() {
        stop()
        guard let recognizer, recognizer.supportsOnDeviceRecognition, recognizer.isAvailable else {
            onFailure(.unavailable)
            return
        }
        let learned = language.configuration
        let request = Self.makeRequest(language: learned)
        lock.lock(); self.request = request; lock.unlock()
        let current = generation
        task = recognizer.recognitionTask(with: request) { [weak self] result, error in
            DispatchQueue.main.async {
                guard let self, self.generation == current else { return }
                if let result {
                    self.onText(result.bestTranscription.formattedString)
                }
                guard error != nil || result?.isFinal == true else { return }
                self.onSegmentEnd()
                if error != nil {
                    // Silence also ends a task with an error; only a rapid run of them is a failure.
                    self.errors = self.errors.filter { $0.timeIntervalSinceNow > -10 } + [Date()]
                    if self.errors.count > 3, learned != nil {  // perhaps the learned words are the problem: go on without them
                        self.language.giveUp()
                        self.errors = []
                    }
                    if self.errors.count > 5 {
                        self.stop()
                        self.errors = []
                        self.onFailure(.failing)
                        return
                    }
                }
                self.start()
            }
        }
    }

    func stop() {
        generation += 1
        lock.lock()
        request?.endAudio()
        request = nil
        lock.unlock()
        task?.cancel()
        task = nil
    }

    func append(_ buffer: AVAudioPCMBuffer) {
        lock.lock(); defer { lock.unlock() }
        request?.append(buffer)
    }
}
