import Foundation

/// The calls the settings screen needs (household, members, invites, tokens, connections, account, sessions); `APIClient`
/// implements them, tests and the preview harness use fakes.
protocol SettingsAPI: Sendable {
    func household() async throws -> Household
    func updateHousehold(name: String?, staples: [String]?, llmCleanup: Bool?) async throws -> Household
    func invites() async throws -> [Invite]
    func createInvite() async throws -> Invite
    func revokeInvite(code: String) async throws
    func removeMember(userID: String) async throws
    func leaveHousehold() async throws

    func accessTokens() async throws -> [AccessToken]
    func createAccessToken(name: String) async throws -> AccessToken
    func deleteAccessToken(id: String) async throws
    func connections() async throws -> [Connection]
    func deleteConnection(id: String) async throws

    func updateMe(name: String) async throws -> Account
    /// Signs out every other app session of the user (keeps this one); returns how many were signed out.
    func revokeOtherSessions() async throws -> Int
}

extension APIClient: SettingsAPI {}
