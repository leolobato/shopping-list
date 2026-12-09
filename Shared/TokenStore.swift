import Foundation
import Security

/// Where the session token lives. Abstracted so tests (and previews) never touch the Keychain.
protocol TokenStoring: Sendable {
    func token() -> String?
    func save(_ token: String) throws
    func clear()
}

/// Keychain-backed token store shared by the app and the share extension through the keychain access group
/// `<TeamPrefix>.<bundle id>.shared` (Info.plist key `KeychainAccessGroup`). When the group is missing or the build has no
/// keychain entitlement (unsigned simulator builds return `errSecMissingEntitlement`), every operation falls back to the
/// app's default access group, so reads, writes and deletes always agree.
final class TokenStore: TokenStoring {
    static let shared = TokenStore()

    struct KeychainError: Error, Equatable {
        let status: OSStatus
    }

    private let service: String
    private let account = "session-token"
    private let accessGroup: String?

    init(
        service: String = "shoppinglist.session",
        accessGroup: String? = TokenStore.configuredAccessGroup()
    ) {
        self.service = service
        self.accessGroup = accessGroup
    }

    /// The `KeychainAccessGroup` Info.plist value, or nil when it is unusable (empty, or the team prefix was empty so it
    /// starts with a `.`).
    static func configuredAccessGroup(bundle: Bundle = .main) -> String? {
        guard let value = bundle.object(forInfoDictionaryKey: "KeychainAccessGroup") as? String else { return nil }
        let trimmed = value.trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty, !trimmed.hasPrefix("."), !trimmed.contains("$(") else { return nil }
        return trimmed
    }

    func token() -> String? {
        var result: CFTypeRef?
        let status = withAccessGroupFallback { group in
            var query = baseQuery(group: group)
            query[kSecReturnData as String] = true
            query[kSecMatchLimit as String] = kSecMatchLimitOne
            return SecItemCopyMatching(query as CFDictionary, &result)
        }
        guard status == errSecSuccess, let data = result as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    func save(_ token: String) throws {
        let data = Data(token.utf8)
        let status = withAccessGroupFallback { group in
            let query = baseQuery(group: group)
            let update: [String: Any] = [
                kSecValueData as String: data,
                kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlock,
            ]
            var status = SecItemUpdate(query as CFDictionary, update as CFDictionary)
            if status == errSecItemNotFound {
                var add = query
                add.merge(update) { _, new in new }
                status = SecItemAdd(add as CFDictionary, nil)
            }
            return status
        }
        guard status == errSecSuccess else { throw KeychainError(status: status) }
    }

    func clear() {
        _ = withAccessGroupFallback { group in
            SecItemDelete(baseQuery(group: group) as CFDictionary)
        }
    }

    private func baseQuery(group: String?) -> [String: Any] {
        var query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        if let group { query[kSecAttrAccessGroup as String] = group }
        return query
    }

    /// Runs the operation with the shared group; retries without it when the entitlement is missing.
    private func withAccessGroupFallback(_ operation: (String?) -> OSStatus) -> OSStatus {
        guard let accessGroup else { return operation(nil) }
        let status = operation(accessGroup)
        if status == errSecMissingEntitlement { return operation(nil) }
        return status
    }
}
