import Speech
import SwiftUI
import UIKit

struct Day: Identifiable {
    let session: SessionSummary
    let sets: [LoggedSet]
    var id: String { session.id }
}

@MainActor
final class AppModel: ObservableObject {
    @Published private(set) var credentials: Credentials?
    @Published private(set) var profile: Profile?
    @Published var call: CallModel?
    @Published var message = ""

    private let store: CredentialStore
    private var api: APIClient?

    init(store: CredentialStore = KeychainStore()) {
        self.store = store
        credentials = store.load()
        api = credentials.map { APIClient(server: $0.server) }
    }

    /// Learned before the first call, but only after the user has allowed speech recognition.
    func learnGymWords() {
        if SFSpeechRecognizer.authorizationStatus() == .authorized { GymLanguageModel.shared.prepare() }
    }

    static func explain(_ error: Error) -> String {
        switch error {
        case APIError.badCode: return "That code is wrong, used or expired. Make a new one on the computer."
        case APIError.tooManyAttempts: return "Too many attempts. Wait a minute."
        case APIError.unauthorized: return "This phone is no longer enrolled. Forget the server and enroll again."
        case APIError.certificateRejected: return "The server's certificate does not match. If you replaced it, forget the server and check the new fingerprint."
        case APIError.unreachable: return "The server did not answer. Is it running, and are you on the same network?"
        case ServerIdentity.Problem.badAddress: return "Enter an address such as https://192.168.1.20:8765"
        case ServerIdentity.Problem.needsHTTPS: return "Only https addresses are allowed on the network."
        case ServerIdentity.Problem.needsFingerprint: return "Enter the 64-character SHA-256 fingerprint shown on the computer."
        default: return "Something went wrong."
        }
    }

    func enroll(address: String, fingerprint: String, code: String) async {
        do {
            let server = try ServerIdentity(address: address, fingerprint: fingerprint)
            let client = APIClient(server: server)
            let new = try await client.enroll(code: code, deviceName: UIDevice.current.model)
            try store.save(new)
            api = client
            credentials = new
            message = ""
            await loadProfile()
        } catch {
            message = Self.explain(error)
        }
    }

    func loadProfile() async {
        guard let api, let credentials else { return }
        do {
            profile = try await api.profile(token: credentials.token)
            message = ""
        } catch {
            message = Self.explain(error)
        }
    }

    func save(_ change: ProfileChange) async {
        guard let api, let credentials else { return }
        do {
            profile = try await api.update(change, token: credentials.token)
            message = ""
        } catch {
            message = Self.explain(error)
        }
    }

    func history() async -> [Day] {
        guard let api, let credentials else { return [] }
        do {
            var result: [Day] = []
            for session in try await api.sessions(token: credentials.token) where session.sets > 0 {
                let sets = try await api.sets(sessionID: session.id, token: credentials.token)
                result.append(Day(session: session, sets: sets))
            }
            message = ""
            return result
        } catch {
            message = Self.explain(error)
            return []
        }
    }

    /// The memory page's connection, or nil before enrolling.
    var memory: MemoryService? {
        guard let api, let credentials else { return nil }
        return RemoteMemory(api: api, token: credentials.token)
    }

    /// The optional first-use question. A failure is shown and leaves memory off.
    func agreeToMemory() async {
        do {
            _ = try await memory?.setMemory(on: true, followups: nil)
        } catch {
            message = Self.explain(error)
        }
    }

    func records() async -> [LoggedSet] {
        guard let api, let credentials else { return [] }
        return (try? await api.records(token: credentials.token)) ?? []
    }

    func startCall() {
        guard let credentials, call == nil else { return }
        let session = CallSession(makeTransport: { SocketTransport(credentials: credentials) },
                                  resuming: UserDefaults.standard.string(forKey: CallModel.sessionKey))
        let notifications = LocalNotifications()
        notifications.requestPermission()
        let model = CallModel(session: session, speech: OnDeviceRecognizer(), audio: CallAudio(), notifier: notifications, memory: memory)
        call = model
        Task { await model.start() }
    }

    func endCall() {
        call?.end()
        call = nil
        Task { await loadProfile() }  // the unit or the name may have been changed by voice
    }

    func forgetServer() {
        endCall()
        store.clear()
        UserDefaults.standard.removeObject(forKey: CallModel.sessionKey)
        credentials = nil
        profile = nil
        api = nil
        message = ""
    }
}
