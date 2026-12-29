import Foundation
import Security

/// The server identity and this device's token, kept together so a token is never sent elsewhere.
struct Credentials: Codable, Equatable {
    let server: ServerIdentity
    let token: String
}

protocol CredentialStore {
    func load() -> Credentials?
    func save(_ credentials: Credentials) throws
    func clear()
}

struct KeychainStore: CredentialStore {
    struct Failure: Error { let status: OSStatus }
    private let query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "dev.ywc.companion",
        kSecAttrAccount as String: "enrollment",
    ]

    func load() -> Credentials? {
        var request = query
        request[kSecReturnData as String] = true
        var item: CFTypeRef?
        guard SecItemCopyMatching(request as CFDictionary, &item) == errSecSuccess, let data = item as? Data else { return nil }
        return try? JSONDecoder().decode(Credentials.self, from: data)
    }

    func save(_ credentials: Credentials) throws {
        clear()
        var item = query
        item[kSecValueData as String] = try JSONEncoder().encode(credentials)
        item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        let status = SecItemAdd(item as CFDictionary, nil)
        if status != errSecSuccess { throw Failure(status: status) }
    }

    func clear() {
        SecItemDelete(query as CFDictionary)
    }
}

final class MemoryStore: CredentialStore {
    private var value: Credentials?
    func load() -> Credentials? { value }
    func save(_ credentials: Credentials) throws { value = credentials }
    func clear() { value = nil }
}
