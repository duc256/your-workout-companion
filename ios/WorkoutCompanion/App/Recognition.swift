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

    static func makeRequest() -> SFSpeechAudioBufferRecognitionRequest {
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.requiresOnDeviceRecognition = true  // no cloud fallback, on every request
        request.shouldReportPartialResults = true
        request.taskHint = .dictation
        return request
    }

    func prepare() async -> RecognitionProblem? {
        let speech = await withCheckedContinuation { continuation in
            SFSpeechRecognizer.requestAuthorization { continuation.resume(returning: $0 == .authorized) }
        }
        let microphone = await AVAudioApplication.requestRecordPermission()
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
        let request = Self.makeRequest()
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
