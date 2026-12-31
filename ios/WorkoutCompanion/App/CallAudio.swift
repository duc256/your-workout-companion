import AVFoundation

protocol CallAudioPort: AnyObject {
    var onInterruption: (_ began: Bool) -> Void { get set }
    /// Loudness of the companion audio being rendered now. Nothing is kept.
    var onLevel: (_ rms: Float) -> Void { get set }
    /// Whether any reply audio is still waiting to be heard.
    var onPlaying: (Bool) -> Void { get set }
    /// The sound could not be started again after an interruption or a new route.
    var onProblem: () -> Void { get set }
    func start() throws
    func startCapture(_ handler: @escaping (AVAudioPCMBuffer) -> Void)
    func stopCapture()
    func play(_ chunk: AudioChunk)
    func stop(utteranceID: String)
    func reset()
    func end()
}

extension CallAudioPort {
    var onProblem: () -> Void {  // for stand-ins without sound
        get { return {} }
        set { _ = newValue }
    }
}

/// One engine for both directions, so echo cancellation knows what is being played.
final class CallAudio: CallAudioPort {
    var onInterruption: (Bool) -> Void = { _ in }
    var onLevel: (Float) -> Void = { _ in }
    var onPlaying: (Bool) -> Void = { _ in }
    var onProblem: () -> Void = {}

    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private let format = AVAudioFormat(standardFormatWithSampleRate: 24000, channels: 1)!
    private var queue = PlaybackQueue()
    private var observers: [NSObjectProtocol] = []
    private var capture: ((AVAudioPCMBuffer) -> Void)?
    private var attached = false

    func start() throws {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .voiceChat,
                                options: [.allowBluetooth, .allowBluetoothA2DP, .defaultToSpeaker])
        try session.setActive(true)
        try? engine.inputNode.setVoiceProcessingEnabled(true)  // not available on every route
        if !attached {
            engine.attach(player)
            engine.connect(player, to: engine.mainMixerNode, format: format)
            attached = true
        }
        // Only the companion's player feeds the mixer; the microphone is not connected to it.
        engine.mainMixerNode.removeTap(onBus: 0)
        engine.mainMixerNode.installTap(onBus: 0, bufferSize: 1024, format: nil) { [weak self] buffer, _ in
            guard let samples = buffer.floatChannelData?[0] else { return }
            let rms = LevelMeter.rms(UnsafeBufferPointer(start: samples, count: Int(buffer.frameLength)))
            DispatchQueue.main.async { self?.onLevel(rms) }
        }
        engine.prepare()
        try engine.start()
        player.play()
        observe()
    }

    private func observe() {
        guard observers.isEmpty else { return }
        let center = NotificationCenter.default
        observers = [
            center.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] note in
                guard let self, let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
                      let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
                if type == .began {
                    self.stopCapture()
                    self.queue.stopAll()
                    self.report()
                    self.player.stop()
                    self.onInterruption(true)
                } else {
                    self.restart()
                    self.onInterruption(false)
                }
            },
            // A new route (Bluetooth in or out) stops the engine and can change the input format.
            center.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main) { [weak self] _ in
                self?.restart()
            },
        ]
    }

    private func restart() {
        try? AVAudioSession.sharedInstance().setActive(true)
        let wanted = capture
        engine.inputNode.removeTap(onBus: 0)
        if !engine.isRunning { try? engine.start() }
        guard engine.isRunning else {
            queue.stopAll()  // nothing would ever play it
            report()
            onProblem()
            return
        }
        let waiting = queue.renumber()
        player.stop()
        player.play()
        waiting.forEach(schedule)
        if let wanted { startCapture(wanted) }
    }

    func startCapture(_ handler: @escaping (AVAudioPCMBuffer) -> Void) {
        capture = handler
        let input = engine.inputNode
        input.removeTap(onBus: 0)
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else { return }
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in handler(buffer) }
        input.isVoiceProcessingInputMuted = false
    }

    /// Stops reading the microphone while companion audio keeps playing.
    func stopCapture() {
        capture = nil
        engine.inputNode.removeTap(onBus: 0)
        engine.inputNode.isVoiceProcessingInputMuted = true
    }

    func play(_ chunk: AudioChunk) {
        if let item = queue.accept(chunk) {
            schedule(item)
            report()
        }
    }

    private func schedule(_ item: PlaybackQueue.Item) {
        let frames = AVAudioFrameCount(item.pcm.count / 2)
        guard let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames),
              let out = buffer.floatChannelData?[0] else { return }
        buffer.frameLength = frames
        let bytes = [UInt8](item.pcm)
        for index in 0..<Int(frames) {
            let sample = Int16(bitPattern: UInt16(bytes[2 * index]) | UInt16(bytes[2 * index + 1]) << 8)
            out[index] = Float(sample) / 32768
        }
        player.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { [weak self] _ in
            DispatchQueue.main.async {
                self?.queue.played(item.id)
                self?.report()
            }
        }
    }

    private func report() {
        onPlaying(!queue.items.isEmpty)
    }

    func stop(utteranceID: String) {
        let remaining = queue.stop(utteranceID)
        report()
        player.stop()
        guard engine.isRunning else { return }
        player.play()
        remaining.forEach(schedule)
    }

    func reset() {
        queue.reset()
        report()
        player.stop()
        if engine.isRunning { player.play() }
    }

    func end() {
        stopCapture()
        observers.forEach(NotificationCenter.default.removeObserver)
        observers = []
        queue.reset()
        report()
        player.stop()
        engine.mainMixerNode.removeTap(onBus: 0)
        engine.stop()
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }
}
