import Foundation

enum APIError: Error, Equatable {
    case badCode, tooManyAttempts, unauthorized, certificateRejected, unreachable
    case server(Int)
}

struct Profile: Codable, Equatable {
    let preferredName: String?
    let voice: String
    let onboarding: String
    let preferredUnit: String?
    /// The voices this server offers. Missing from older servers; then only the current voice is certain to work.
    var voices: [String]? = nil
    enum CodingKeys: String, CodingKey {
        case preferredName = "preferred_name", voice, onboarding, preferredUnit = "preferred_unit", voices
    }

    var voiceChoices: [String] {
        let offered = voices ?? []
        return offered.contains(voice) ? offered : [voice] + offered
    }
}

struct ProfileChange: Encodable, Equatable {
    var preferredName: String?
    var voice: String?
    var onboarding: String?
    var preferredUnit: String?
    /// "Ask me": sends null, which clears the unit. A field that is left out changes nothing.
    var clearsUnit = false
    enum CodingKeys: String, CodingKey {
        case preferredName = "preferred_name", voice, onboarding, preferredUnit = "preferred_unit"
    }

    func encode(to encoder: Encoder) throws {
        var body = encoder.container(keyedBy: CodingKeys.self)
        try body.encodeIfPresent(preferredName, forKey: .preferredName)
        try body.encodeIfPresent(voice, forKey: .voice)
        try body.encodeIfPresent(onboarding, forKey: .onboarding)
        if clearsUnit {
            try body.encodeNil(forKey: .preferredUnit)
        } else {
            try body.encodeIfPresent(preferredUnit, forKey: .preferredUnit)
        }
    }
}

struct SessionSummary: Decodable, Identifiable, Equatable {
    let id: String
    let startedAt: String
    let sets: Int
    enum CodingKeys: String, CodingKey { case id, startedAt = "started_at", sets }
}

final class APIClient {
    let server: ServerIdentity
    private let pinning: PinningDelegate
    private let session: URLSession

    init(server: ServerIdentity) {
        self.server = server
        pinning = PinningDelegate(identity: server)
        session = URLSession(configuration: .ephemeral, delegate: pinning, delegateQueue: nil)
    }

    deinit { session.finishTasksAndInvalidate() }

    func send<T: Decodable>(_ request: URLRequest, as type: T.Type) async throws -> T {
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch {
            throw pinning.didRejectCertificate ? APIError.certificateRejected : APIError.unreachable
        }
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        switch status {
        case 200: return try JSONDecoder().decode(type, from: data)
        case 401: throw APIError.unauthorized
        case 403: throw APIError.badCode
        case 429: throw APIError.tooManyAttempts
        default: throw APIError.server(status)
        }
    }

    func request(_ path: String, token: String?, method: String = "GET", body: Data? = nil) -> URLRequest {
        var request = URLRequest(url: server.endpoint(path), timeoutInterval: 15)
        request.httpMethod = method
        request.httpBody = body
        if body != nil { request.setValue("application/json", forHTTPHeaderField: "Content-Type") }
        if let token { request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        return request
    }

    func enroll(code: String, deviceName: String) async throws -> Credentials {
        struct Reply: Decodable { let token: String }
        let body = try JSONEncoder().encode(["code": code.trimmingCharacters(in: .whitespacesAndNewlines).uppercased(),
                                             "device_name": deviceName])
        let reply = try await send(request("/v1/enroll", token: nil, method: "POST", body: body), as: Reply.self)
        return Credentials(server: server, token: reply.token)
    }

    func profile(token: String) async throws -> Profile {
        try await send(request("/v1/profile", token: token), as: Profile.self)
    }

    func update(_ change: ProfileChange, token: String) async throws -> Profile {
        let body = try JSONEncoder().encode(change)
        return try await send(request("/v1/profile", token: token, method: "PATCH", body: body), as: Profile.self)
    }

    func sessions(token: String) async throws -> [SessionSummary] {
        struct Reply: Decodable { let sessions: [SessionSummary] }
        return try await send(request("/v1/sessions", token: token), as: Reply.self).sessions
    }

    func sets(sessionID: String, token: String) async throws -> [LoggedSet] {
        struct Reply: Decodable { let sets: [LoggedSet] }
        return try await send(request("/v1/sessions/\(sessionID)/sets", token: token), as: Reply.self).sets
    }

    func records(token: String) async throws -> [LoggedSet] {
        struct Reply: Decodable { let records: [LoggedSet] }
        return try await send(request("/v1/records", token: token), as: Reply.self).records
    }
}

/// What the memory page and the delete dialog need. A protocol so that tests can stand in for the server.
protocol MemoryService {
    func memoryPage() async throws -> MemoryPage
    func setMemory(on: Bool?, followups: Bool?) async throws -> MemorySettings
    func editMemory(_ item: MemoryItem, text: String) async throws -> MemoryItem
    func deleteMemory(_ item: MemoryItem) async throws
    func requestDeleteAll() async throws -> String
    func deleteAll(confirmID: String) async throws
}

struct RemoteMemory: MemoryService {
    let api: APIClient
    let token: String

    private struct Change: Encodable {
        var on: Bool?
        var consentVersion: Int?
        var followups: Bool?
        enum CodingKeys: String, CodingKey { case on, consentVersion = "consent_version", followups }
    }
    private struct Edit: Encodable {
        let text: String
        let revision: Int
    }
    private struct Deleted: Decodable { let deleted: Int }
    private struct Ticket: Decodable {
        let confirmID: String
        enum CodingKeys: String, CodingKey { case confirmID = "confirm_id" }
    }

    func memoryPage() async throws -> MemoryPage {
        try await api.send(api.request("/v1/memory", token: token), as: MemoryPage.self)
    }

    func setMemory(on: Bool?, followups: Bool?) async throws -> MemorySettings {
        let body = try JSONEncoder().encode(Change(on: on, consentVersion: on == true ? MemoryModel.consentVersion : nil, followups: followups))
        return try await api.send(api.request("/v1/memory/settings", token: token, method: "PATCH", body: body), as: MemorySettings.self)
    }

    func editMemory(_ item: MemoryItem, text: String) async throws -> MemoryItem {
        let body = try JSONEncoder().encode(Edit(text: text, revision: item.revision))
        return try await api.send(api.request("/v1/memory/\(item.memoryID)", token: token, method: "PATCH", body: body), as: MemoryItem.self)
    }

    func deleteMemory(_ item: MemoryItem) async throws {
        _ = try await api.send(api.request("/v1/memory/\(item.memoryID)?revision=\(item.revision)", token: token, method: "DELETE"), as: Deleted.self)
    }

    func requestDeleteAll() async throws -> String {
        try await api.send(api.request("/v1/memory/delete-all/request", token: token, method: "POST"), as: Ticket.self).confirmID
    }

    func deleteAll(confirmID: String) async throws {
        let body = try JSONEncoder().encode(["confirm_id": confirmID])
        _ = try await api.send(api.request("/v1/memory/delete-all", token: token, method: "POST", body: body), as: Deleted.self)
    }
}
