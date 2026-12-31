import Foundation

/// WebSocket protocol version 1. See docs/protocol.md.
enum WireProtocol {
    static let version = 1
    static let maxTextLength = 500
    /// The server keeps personal memory out of a call whose client cannot show it.
    /// "introduction": in the very first call the companion says that it is an AI and offers to use a name.
    static let features = ["memory", "introduction"]
}

enum ProtocolError: Error, Equatable {
    case malformed
    case unknownType(String)
}

enum ClientMessage: Equatable {
    case hello(sessionID: String?)
    case speechStart(utteranceID: String)
    case utteranceFinal(utteranceID: String, text: String, endpointWaitMs: Int)
    case cancel
    case quiet(Bool)
    case mute(Bool)
    case timerExpired(Int)
    case timerCancel(Int)
    case sessionEnd

    /// Exactly the fields the server accepts; it rejects anything extra.
    var object: [String: Any] {
        switch self {
        case .hello(let sessionID):
            var body: [String: Any] = ["type": "hello", "protocol": WireProtocol.version, "features": WireProtocol.features]
            if let sessionID { body["session_id"] = sessionID }
            return body
        case .speechStart(let id):
            return ["type": "speech.start", "utterance_id": id]
        case .utteranceFinal(let id, let text, let wait):
            return ["type": "utterance.final", "utterance_id": id, "text": text,
                    "endpoint_wait_ms": min(max(wait, 0), 60000)]
        case .cancel: return ["type": "cancel"]
        case .quiet(let on): return ["type": "quiet.set", "on": on]
        case .mute(let on): return ["type": "mute.set", "on": on]
        case .timerExpired(let id): return ["type": "timer.expired", "timer_id": id]
        case .timerCancel(let id): return ["type": "timer.cancel", "timer_id": id]
        case .sessionEnd: return ["type": "session.end"]
        }
    }

    func encoded() throws -> String {
        let data = try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
        guard let text = String(data: data, encoding: .utf8) else { throw ProtocolError.malformed }
        return text
    }
}

struct RecordStatus: Codable, Equatable {
    let isRecord: Bool
    let kind: String?
    let reason: String?
    enum CodingKeys: String, CodingKey {
        case isRecord = "is_record", kind, reason
    }
}

struct LoggedSet: Codable, Equatable, Identifiable {
    let setID: Int
    let sessionID: String
    let exercise: String
    let weight: Double?
    let unit: String?
    let loadBasis: String
    let reps: Int?
    let setNumber: Int
    let revision: Int
    let performedAt: String
    let record: RecordStatus
    var id: Int { setID }

    enum CodingKeys: String, CodingKey {
        case setID = "set_id", sessionID = "session_id", exercise, weight, unit
        case loadBasis = "load_basis", reps, setNumber = "set_number", revision
        case performedAt = "performed_at", record
    }

    var loadText: String {
        guard let weight else { return "weight unknown" }
        let basis = loadBasis == "unspecified" ? "" : " " + loadBasis.replacingOccurrences(of: "_", with: " ")
        return "\(weight.formatted()) \(unit ?? "(unit unknown)")\(basis)"
    }

    var repsText: String { reps.map { "\($0) reps" } ?? "reps unknown" }

    /// Unknown stays unknown; it is never shown as zero.
    var summary: String {
        let load = weight.map { "\($0.formatted()) \(unit ?? "")" } ?? "weight unknown"
        let count = reps.map { "\($0) reps" } ?? "reps unknown"
        return "\(exercise.capitalized): \(load), \(count)"
    }
}

struct RunningTimer: Codable, Equatable {
    let timerID: Int
    let seconds: Int
    let createdAt: String
    /// What is left by the server's count. Missing from older servers.
    var remainingMs: Int? = nil
    enum CodingKeys: String, CodingKey {
        case timerID = "timer_id", seconds, createdAt = "created_at", remainingMs = "remaining_ms"
    }
}

struct Ready: Decodable, Equatable {
    let protocolVersion: Int
    let sessionID: String
    let resumed: Bool
    let quiet: Bool
    let effort: String
    let voice: String
    let provider: String
    let mock: Bool
    let voiceAvailable: Bool
    let onboarding: String
    let sets: [LoggedSet]
    let runningTimers: [RunningTimer]
    let memory: MemoryState?

    enum CodingKeys: String, CodingKey {
        case protocolVersion = "protocol", sessionID = "session_id", resumed, quiet, effort, voice
        case provider, mock, voiceAvailable = "voice_available", onboarding, sets, memory
        case runningTimers = "running_timers"
    }
}

struct AudioChunk: Decodable, Equatable {
    let utteranceID: String
    let chunk: Int
    let sampleRate: Int
    let kind: String
    let final: Bool
    let mock: Bool
    let pcmBase64: String
    enum CodingKeys: String, CodingKey {
        case utteranceID = "utterance_id", chunk, sampleRate = "sample_rate", kind, final, mock
        case pcmBase64 = "pcm_base64"
    }
}

struct ScreenText: Decodable, Equatable {
    let utteranceID: String
    let text: String
    let status: String
    /// The text is a set that was understood and is not saved. Missing from older servers.
    var recognized: Bool?
    enum CodingKeys: String, CodingKey { case utteranceID = "utterance_id", text, status, recognized }
}

struct RecordUpdate: Decodable, Equatable {
    let utteranceID: String
    let sets: [LoggedSet]
    /// A repeat after a lost connection: correct the list, but it is not news.
    var replayed: Bool? = nil
    enum CodingKeys: String, CodingKey { case utteranceID = "utterance_id", sets, replayed }
}

struct TurnDone: Decodable, Equatable {
    let utteranceID: String
    let outcome: String
    let reason: String
    enum CodingKeys: String, CodingKey { case utteranceID = "utterance_id", outcome, reason }
}

struct TimerStarted: Decodable, Equatable {
    let timerID: Int
    let seconds: Int
    enum CodingKeys: String, CodingKey { case timerID = "timer_id", seconds }
}

struct TimerEnded: Decodable, Equatable {
    let timerID: Int
    let state: String
    enum CodingKeys: String, CodingKey { case timerID = "timer_id", state }
}

struct CallState: Decodable, Equatable {
    let quiet: Bool
    let muted: Bool
    let effort: String
    let thinking: Bool?
}

struct ServerError: Decodable, Equatable {
    let code: String
    let message: String
    let retryable: Bool
}

enum ServerEvent: Equatable {
    case ready(Ready)
    case audio(AudioChunk)
    case audioStop(utteranceID: String)
    case screen(ScreenText)
    case record(RecordUpdate)
    case turnDone(TurnDone)
    case timerStarted(TimerStarted)
    case timerEnded(TimerEnded)
    case state(CallState)
    case error(ServerError)
    case memoryUpdated(MemoryUpdate)
    case memoryRemoved([Int])
    case memoryState(MemoryState)
    case memoryConfirm(MemoryConfirm)
    case sessionEnded
}

struct ServerMessage: Equatable {
    /// Missing only on errors the server sends before or outside a call.
    let seq: Int?
    let event: ServerEvent

    private struct Envelope: Decodable {
        let type: String
        let seq: Int?
    }
    private struct Stop: Decodable {
        let utteranceID: String
        enum CodingKeys: String, CodingKey { case utteranceID = "utterance_id" }
    }
    private struct Removed: Decodable {
        let memoryIDs: [Int]
        enum CodingKeys: String, CodingKey { case memoryIDs = "memory_ids" }
    }

    static func decode(_ text: String) throws -> ServerMessage {
        let data = Data(text.utf8)
        let decoder = JSONDecoder()
        guard let envelope = try? decoder.decode(Envelope.self, from: data) else { throw ProtocolError.malformed }
        func body<T: Decodable>(_ type: T.Type) throws -> T {
            guard let value = try? decoder.decode(type, from: data) else { throw ProtocolError.malformed }
            return value
        }
        let event: ServerEvent
        switch envelope.type {
        case "ready": event = .ready(try body(Ready.self))
        case "audio.chunk": event = .audio(try body(AudioChunk.self))
        case "audio.stop": event = .audioStop(utteranceID: try body(Stop.self).utteranceID)
        case "screen": event = .screen(try body(ScreenText.self))
        case "record.updated": event = .record(try body(RecordUpdate.self))
        case "turn.done": event = .turnDone(try body(TurnDone.self))
        case "timer.started": event = .timerStarted(try body(TimerStarted.self))
        case "timer.ended": event = .timerEnded(try body(TimerEnded.self))
        case "state": event = .state(try body(CallState.self))
        case "error": event = .error(try body(ServerError.self))
        case "memory.updated": event = .memoryUpdated(try body(MemoryUpdate.self))
        case "memory.removed": event = .memoryRemoved(try body(Removed.self).memoryIDs)
        case "memory.state": event = .memoryState(try body(MemoryState.self))
        case "memory.confirm": event = .memoryConfirm(try body(MemoryConfirm.self))
        case "session.ended": event = .sessionEnded
        default: throw ProtocolError.unknownType(envelope.type)
        }
        if envelope.seq == nil, envelope.type != "error" { throw ProtocolError.malformed }
        return ServerMessage(seq: envelope.seq, event: event)
    }
}
