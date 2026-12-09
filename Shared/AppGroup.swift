import Foundation

/// Locations inside the shared App Group container (used by the app and the share extension).
struct AppGroup: Sendable {
    static let identifier: String =
        (Bundle.main.object(forInfoDictionaryKey: "AppGroupID") as? String) ?? ""

    /// Nil when the App Group is unavailable (e.g. unsigned simulator builds).
    static var containerURL: URL? {
        guard !identifier.isEmpty else { return nil }
        return FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: identifier)
    }

    static var paprikaCapturesURL: URL? { containerURL?.appendingPathComponent("paprika-captures", isDirectory: true) }
    static var outboxURL: URL? { containerURL?.appendingPathComponent("outbox", isDirectory: true) }
    static var snapshotURL: URL? { containerURL?.appendingPathComponent("snapshot.json") }
    static var pendingOpsURL: URL? { containerURL?.appendingPathComponent("pending-ops.json") }

    /// Directory holding `snapshot.json` and `pending-ops.json`: the App Group container, or Application Support when the
    /// group is unavailable (unsigned simulator builds).
    static var dataDirectoryURL: URL {
        if let containerURL { return containerURL }
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return support.appendingPathComponent("ShoppingList", isDirectory: true)
    }
}
