import Foundation

/// A Universal Link the app understands (paths listed in the server's AASA).
enum AppLink: Equatable, Sendable {
    /// `https://<host>/auth/link/<token>`: finish an email sign-in with `auth/verify {link_token}`.
    case signIn(linkToken: String)
    /// `https://<host>/invite/<code>`: join a household.
    case invite(code: String)

    /// Hosts the app accepts links from: `ServerHost`, plus the debug base-URL override's host.
    static var acceptedHosts: Set<String> {
        var hosts: Set<String> = [AppConfig.serverHost.lowercased()]
        if let host = AppConfig.baseURL.host?.lowercased() { hosts.insert(host) }
        return hosts
    }

    /// Parses an `https` (or debug `http`) URL on one of `hosts`. Returns nil for anything else, including
    /// `/oauth/link/…` (OAuth sign-ins stay in the browser).
    static func parse(_ url: URL, hosts: Set<String> = acceptedHosts) -> AppLink? {
        guard let scheme = url.scheme?.lowercased(), scheme == "https" || scheme == "http",
              let host = url.host?.lowercased(), hosts.contains(host)
        else { return nil }
        let parts = url.pathComponents.filter { $0 != "/" && !$0.isEmpty }
        switch parts.count {
        case 3 where parts[0] == "auth" && parts[1] == "link":
            return .signIn(linkToken: parts[2])
        case 2 where parts[0] == "invite":
            let code = InviteCode.normalize(parts[1])
            return code.isEmpty ? nil : .invite(code: code)
        default:
            return nil
        }
    }
}

enum InviteCode {
    static let length = 8

    /// Uppercase letters and digits only (the server ignores everything else), at most `length` characters.
    static func normalize(_ raw: String) -> String {
        String(raw.uppercased().filter { $0.isASCII && ($0.isLetter || $0.isNumber) }.prefix(length))
    }

    static func isComplete(_ code: String) -> Bool { normalize(code).count == length }
}
