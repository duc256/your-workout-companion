import Foundation

enum TransportFailure: Error, Equatable {
    case unauthorized
    case certificateRejected
    case closed(code: Int)
    case lost
}

protocol Transport: AnyObject {
    func send(_ text: String) async throws
    func receive() async throws -> String
    func close()
}

final class SocketTransport: Transport {
    private let pinning: PinningDelegate
    private let session: URLSession
    private let task: URLSessionWebSocketTask

    init(credentials: Credentials) {
        pinning = PinningDelegate(identity: credentials.server)
        session = URLSession(configuration: .ephemeral, delegate: pinning, delegateQueue: nil)
        var request = URLRequest(url: credentials.server.socketURL, timeoutInterval: 15)
        request.setValue("Bearer \(credentials.token)", forHTTPHeaderField: "Authorization")
        task = session.webSocketTask(with: request)
        task.resume()
    }

    func send(_ text: String) async throws {
        do { try await task.send(.string(text)) } catch { throw failure() }
    }

    func receive() async throws -> String {
        do {
            switch try await task.receive() {
            case .string(let text): return text
            default: return ""
            }
        } catch {
            throw failure()
        }
    }

    private func failure() -> TransportFailure {
        if pinning.didRejectCertificate { return .certificateRejected }
        // A refused token is answered before the handshake completes.
        if (task.response as? HTTPURLResponse)?.statusCode == 403 { return .unauthorized }
        let code = task.closeCode.rawValue
        if code == 4401 { return .unauthorized }
        return code > 0 ? .closed(code: code) : .lost
    }

    func close() {
        task.cancel(with: .normalClosure, reason: nil)
        session.finishTasksAndInvalidate()
    }
}

/// One call: connects, keeps order, reconnects a bounded number of times and
/// resends only what the server never finished.
@MainActor
final class CallSession {
    enum Status: Equatable {
        case idle, connecting, ready
        case reconnecting(attempt: Int)
        case ended
        case failed(Failure)
    }

    enum Failure: Equatable {
        case unauthorized, certificateRejected, replacedByAnotherDevice, unsupportedServer, protocolError, unreachable, refused
    }

    private struct Pending {
        let id: String
        let text: String
        let waitMs: Int
    }

    static let retryDelays: [Double] = [0.5, 1, 2, 4, 8]

    var onStatus: (Status) -> Void = { _ in }
    var onEvent: (ServerEvent) -> Void = { _ in }
    /// Utterances that cannot safely be resent; the user should check whether they were saved.
    var onUnconfirmed: ([String]) -> Void = { _ in }

    private(set) var status: Status = .idle { didSet { if status != oldValue { onStatus(status) } } }
    private(set) var sessionID: String?
    private(set) var ignoredMessages = 0
    private let makeTransport: () -> Transport
    private let sleep: (Double) async -> Void
    private var transport: Transport?
    private var loop: Task<Void, Never>?
    private var pending: [Pending] = []
    private var lastSeq = 0
    /// The user hung up: whatever happens to the connection now, nothing reconnects.
    private var ending = false
    private var outbox: Task<Void, Never>?

    init(makeTransport: @escaping () -> Transport, resuming: String? = nil,
         sleep: @escaping (Double) async -> Void = { try? await Task.sleep(nanoseconds: UInt64($0 * 1_000_000_000)) }) {
        self.makeTransport = makeTransport
        self.sleep = sleep
        sessionID = resuming
    }

    var pendingIDs: [String] { pending.map(\.id) }

    func start() {
        guard loop == nil else { return }
        loop = Task { await run() }
    }

    private func run() async {
        var attempt = 0
        while !Task.isCancelled {
            status = attempt == 0 ? .connecting : .reconnecting(attempt: attempt)
            let link = makeTransport()
            transport = link
            lastSeq = 0
            outbox = nil
            do {
                try await link.send(ClientMessage.hello(sessionID: sessionID).encoded())
                while !Task.isCancelled {
                    let text = try await link.receive()
                    if try await handle(text, from: link) { attempt = 0 }
                    if status == .ended || isFailed { break }
                }
            } catch let failure as TransportFailure {
                switch failure {
                case .unauthorized: status = .failed(.unauthorized)
                case .certificateRejected: status = .failed(.certificateRejected)
                case .closed(code: 4409): status = .failed(.replacedByAnotherDevice)
                case .closed(code: 1003), .closed(code: 1009): status = .failed(.protocolError)
                default: break
                }
            } catch {
                status = .failed(.protocolError)
            }
            link.close()
            if ending, !isFailed { status = .ended }
            if status == .ended || isFailed || Task.isCancelled { break }
            guard attempt < Self.retryDelays.count else {
                status = .failed(.unreachable)
                break
            }
            status = .reconnecting(attempt: attempt + 1)
            await sleep(Self.retryDelays[attempt])
            attempt += 1
        }
        transport = nil
        loop = nil
    }

    private var isFailed: Bool {
        if case .failed = status { return true }
        return false
    }

    /// Returns true when the call became ready.
    private func handle(_ text: String, from link: Transport) async throws -> Bool {
        guard link === transport else { return false }
        let message: ServerMessage
        do {
            message = try ServerMessage.decode(text)
        } catch {
            ignoredMessages += 1  // rejected safely: nothing is changed by what we cannot read
            return false
        }
        if let seq = message.seq {
            guard seq > lastSeq else { ignoredMessages += 1; return false }
            lastSeq = seq
        }
        switch message.event {
        case .ready(let ready):
            guard ready.protocolVersion == WireProtocol.version else {
                status = .failed(.unsupportedServer)
                return false
            }
            let sameCall = ready.resumed && ready.sessionID == sessionID
            let lostCall = sessionID != nil && !sameCall
            sessionID = ready.sessionID
            if lostCall, !pending.isEmpty {
                // Resending into a new call could record a set twice.
                onUnconfirmed(pending.map(\.text))
                pending = []
            }
            status = .ready
            onEvent(message.event)
            for item in pending {
                transmit(.utteranceFinal(utteranceID: item.id, text: item.text, endpointWaitMs: item.waitMs))
            }
            return true
        case .turnDone(let done):
            pending.removeAll { $0.id == done.utteranceID }
        case .sessionEnded:
            pending = []
            status = .ended
        case .error(let error) where message.seq == nil && status != .ready && !error.retryable:
            // Refused before the call exists. The connection stays open, so waiting would never end.
            onEvent(message.event)
            status = .failed(error.code == "hello_required" ? .unsupportedServer : .refused)
            return false
        default:
            break
        }
        onEvent(message.event)
        return false
    }

    func speechStarted(_ id: String) {
        transmit(.speechStart(utteranceID: id))
    }

    /// Kept until the server reports the turn done, so a drop cannot lose it.
    func utterance(id: String, text: String, waitMs: Int) {
        guard !pending.contains(where: { $0.id == id }) else { return }
        pending.append(Pending(id: id, text: text, waitMs: waitMs))
        transmit(.utteranceFinal(utteranceID: id, text: text, endpointWaitMs: waitMs))
    }

    func cancelReply() {
        pending = []
        transmit(.cancel)
    }

    func transmit(_ message: ClientMessage) {
        guard status == .ready, let transport, let text = try? message.encoded() else { return }
        // Chained so that messages leave in the order they were made.
        outbox = Task { [previous = outbox] in
            await previous?.value
            try? await transport.send(text)
        }
    }

    func end() {
        ending = true
        if status == .ready {
            transmit(.sessionEnd)
        } else {
            stop()
        }
    }

    func stop() {
        loop?.cancel()
        transport?.close()
        transport = nil
        loop = nil
        pending = []
        status = .ended
    }
}
