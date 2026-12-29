import CryptoKit
import Foundation
import Security

/// Where the server is and which certificate is trusted for it. No secrets.
struct ServerIdentity: Codable, Equatable {
    let url: URL
    /// Lower-case hex SHA-256 of the certificate, as printed by `python -m ywc certs`. Nil only for loopback HTTP.
    let fingerprint: String?

    enum Problem: Error, Equatable {
        case badAddress, needsHTTPS, needsFingerprint
    }

    static func normalize(fingerprint text: String) -> String? {
        let cleaned = text.lowercased().filter { $0 != ":" && !$0.isWhitespace }
        return cleaned.count == 64 && cleaned.allSatisfy(\.isHexDigit) ? cleaned : nil
    }

    init(address: String, fingerprint text: String) throws {
        let trimmed = address.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: trimmed), let host = url.host, !host.isEmpty, url.user == nil,
              url.path.isEmpty || url.path == "/", url.query == nil else { throw Problem.badAddress }
        let loopback = host == "127.0.0.1" || host == "localhost"
        if url.scheme == "http" {
            guard loopback else { throw Problem.needsHTTPS }
            self.url = url
            self.fingerprint = nil
            return
        }
        guard url.scheme == "https" else { throw Problem.needsHTTPS }
        guard let pin = Self.normalize(fingerprint: text) else { throw Problem.needsFingerprint }
        self.url = url
        self.fingerprint = pin
    }

    func endpoint(_ path: String, query: [URLQueryItem] = []) -> URL {
        var parts = URLComponents(url: url, resolvingAgainstBaseURL: false)!
        parts.path = path
        parts.queryItems = query.isEmpty ? nil : query
        return parts.url!
    }

    var socketURL: URL {
        var parts = URLComponents(url: endpoint("/v1/calls"), resolvingAgainstBaseURL: false)!
        parts.scheme = parts.scheme == "http" ? "ws" : "wss"
        return parts.url!
    }
}

/// Trusts exactly one certificate, for exactly the configured host. Never "accept all".
final class PinningDelegate: NSObject, URLSessionTaskDelegate {
    private let host: String
    private let fingerprint: String?
    private let lock = NSLock()
    private var rejected = false

    init(identity: ServerIdentity) {
        host = identity.url.host ?? ""
        fingerprint = identity.fingerprint
    }

    /// True once after a certificate was refused, so the UI can say so plainly.
    var didRejectCertificate: Bool {
        lock.lock(); defer { lock.unlock() }
        return rejected
    }

    static func fingerprint(of certificate: SecCertificate) -> String {
        SHA256.hash(data: SecCertificateCopyData(certificate) as Data).map { String(format: "%02x", $0) }.joined()
    }

    static func accepts(trust: SecTrust, host: String, fingerprint: String) -> Bool {
        guard let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate], let leaf = chain.first,
              Self.fingerprint(of: leaf) == fingerprint else { return false }
        SecTrustSetPolicies(trust, SecPolicyCreateSSL(true, host as CFString))
        SecTrustSetAnchorCertificates(trust, [leaf] as CFArray)
        SecTrustSetAnchorCertificatesOnly(trust, true)
        return SecTrustEvaluateWithError(trust, nil)
    }

    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              challenge.protectionSpace.host == host, let fingerprint,
              let trust = challenge.protectionSpace.serverTrust,
              Self.accepts(trust: trust, host: host, fingerprint: fingerprint) else {
            lock.lock(); rejected = true; lock.unlock()
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }
        completionHandler(.useCredential, URLCredential(trust: trust))
    }

    /// A redirect could carry the token elsewhere.
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}
