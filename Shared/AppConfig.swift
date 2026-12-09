import Foundation

struct AppConfig: Sendable {
    static let serverHost: String =
        (Bundle.main.object(forInfoDictionaryKey: "ServerHost") as? String) ?? "list.example.com"

    static let serverBaseURLOverride: String =
        (Bundle.main.object(forInfoDictionaryKey: "ServerBaseURLOverride") as? String) ?? ""

    /// `ServerBaseURLOverride` when non-empty, otherwise `https://<ServerHost>`.
    static var baseURL: URL {
        if !serverBaseURLOverride.isEmpty, let url = URL(string: serverBaseURLOverride) {
            return url
        }
        return URL(string: "https://\(serverHost)")!
    }
}
