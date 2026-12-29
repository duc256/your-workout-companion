import AVFoundation
import XCTest
@testable import WorkoutCompanion

/// Messages recorded from the real backend with its mock voice: ios/tools/record_fixtures.py.
struct Recorded {
    let outgoing: Bool
    let type: String
    let object: [String: Any]
    let text: String

    static func load() throws -> [Recorded] {
        let url = try XCTUnwrap(Bundle(for: FixtureToken.self).url(forResource: "call", withExtension: "json"))
        let entries = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [[String: Any]])
        return try entries.map { entry in
            let message = try XCTUnwrap(entry["msg"] as? [String: Any])
            let data = try JSONSerialization.data(withJSONObject: message)
            return Recorded(outgoing: entry["dir"] as? String == "out", type: try XCTUnwrap(message["type"] as? String),
                            object: message, text: String(decoding: data, as: UTF8.self))
        }
    }

    static func first(_ type: String, outgoing: Bool = false) throws -> Recorded {
        try XCTUnwrap(load().first { $0.type == type && $0.outgoing == outgoing })
    }
}

final class FixtureToken {}

func readyMessage(seq: Int = 1, session: String = "session-1", resumed: Bool = false, mock: Bool = true) -> String {
    """
    {"type":"ready","seq":\(seq),"protocol":1,"session_id":"\(session)","resumed":\(resumed),"quiet":false,"effort":"normal",
     "voice":"Kore","provider":"mock","mock":\(mock),"voice_available":true,"onboarding":"pending","sets":[],"running_timers":[]}
    """
}

func doneMessage(seq: Int, id: String) -> String {
    "{\"type\":\"turn.done\",\"seq\":\(seq),\"utterance_id\":\"\(id)\",\"outcome\":\"spoken\",\"reason\":\"\",\"timing\":{}}"
}

final class FakeTransport: Transport {
    private(set) var sent: [[String: Any]] = []
    private(set) var closed = false
    private var inbox: [Result<String, Error>] = []
    private var waiter: CheckedContinuation<String, Error>?
    private let lock = NSLock()

    func deliver(_ text: String) { push(.success(text)) }
    func fail(_ failure: TransportFailure) { push(.failure(failure)) }

    private func push(_ result: Result<String, Error>) {
        lock.lock()
        if let waiter {
            self.waiter = nil
            lock.unlock()
            waiter.resume(with: result)
        } else {
            inbox.append(result)
            lock.unlock()
        }
    }

    func send(_ text: String) async throws {
        let object = try JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any]
        lock.lock(); sent.append(object ?? [:]); lock.unlock()
    }

    func receive() async throws -> String {
        try await withCheckedThrowingContinuation { continuation in
            lock.lock()
            if inbox.isEmpty {
                waiter = continuation
                lock.unlock()
            } else {
                let next = inbox.removeFirst()
                lock.unlock()
                continuation.resume(with: next)
            }
        }
    }

    func close() {
        closed = true
        push(.failure(TransportFailure.lost))
    }

    func sentTypes() -> [String] { sent.compactMap { $0["type"] as? String } }
}

@MainActor
func waitUntil(_ what: String, _ condition: () -> Bool, file: StaticString = #filePath, line: UInt = #line) async {
    for _ in 0..<500 {
        if condition() { return }
        try? await Task.sleep(nanoseconds: 10_000_000)
    }
    XCTFail("timed out waiting for \(what)", file: file, line: line)
}

final class FakeSpeech: SpeechSource {
    var onText: (String) -> Void = { _ in }
    var onSegmentEnd: () -> Void = {}
    var onFailure: (RecognitionProblem) -> Void = { _ in }
    var problem: RecognitionProblem?
    private(set) var running = false
    func prepare() async -> RecognitionProblem? { problem }
    func start() { running = true }
    func stop() { running = false }
    func append(_ buffer: AVAudioPCMBuffer) {}
}

final class FakeAudio: CallAudioPort {
    var onInterruption: (Bool) -> Void = { _ in }
    var onLevel: (Float) -> Void = { _ in }
    var onPlaying: (Bool) -> Void = { _ in }
    private(set) var capturing = false
    private(set) var played: [String] = []
    private(set) var stopped: [String] = []
    private(set) var ended = false
    func start() throws {}
    func startCapture(_ handler: @escaping (AVAudioPCMBuffer) -> Void) { capturing = true }
    func stopCapture() { capturing = false }
    func play(_ chunk: AudioChunk) { played.append(chunk.utteranceID) }
    func stop(utteranceID: String) { stopped.append(utteranceID) }
    func reset() {}
    func end() { ended = true; capturing = false }
}

final class FakeNotifier: TimerNotifying {
    private(set) var scheduled: [Int] = []
    private(set) var cancelled: [Int] = []
    func schedule(timerID: Int, after seconds: Double) { scheduled.append(timerID) }
    func cancel(timerID: Int) { cancelled.append(timerID) }
}
