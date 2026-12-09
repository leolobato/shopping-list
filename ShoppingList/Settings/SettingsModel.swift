import Foundation
import os

/// State and actions for the settings screen (plan step 8.2): household (name, members, invites), recipe settings
/// (staples, AI cleanup), connections (personal access tokens, OAuth apps) and the account. Every mutation goes through
/// here; server responses replace local state, and failed optimistic edits are rolled back.
@MainActor
final class SettingsModel: ObservableObject {
    @Published private(set) var household: Household?
    @Published private(set) var invites: [Invite] = []
    @Published private(set) var tokens: [AccessToken] = []
    @Published private(set) var connections: [Connection] = []
    @Published private(set) var isLoading = false
    /// Loading the household failed and there is nothing to show yet; the screen offers a retry.
    @Published private(set) var loadError: String?
    /// A failed action (or refresh); shown as an alert.
    @Published var actionError: String?
    /// The invite just created, presented with its share sheet.
    @Published var createdInvite: Invite?
    /// The token just created, holding its plaintext. Shown once: it is never stored in `tokens`.
    @Published var createdToken: AccessToken?
    /// A create call (invite / token) or "Sign Out Other Devices" is in flight.
    @Published private(set) var isWorking = false
    /// What the last "Sign Out Other Devices" did, shown under the sign-out buttons.
    @Published private(set) var otherDevicesMessage: String?

    let session: SessionModel
    /// `https://<ServerHost>/mcp`, for connecting AI assistants.
    let mcpURL: URL
    /// `https://<ServerHost>/connect`: sign in by email in the browser and get a token for a headless agent.
    var connectURL: URL { mcpURL.deletingLastPathComponent().appendingPathComponent("connect") }

    private let api: any SettingsAPI
    /// Names being saved, so Return followed by the field losing focus sends one PATCH.
    private var savingHouseholdName: String?
    private var savingUserName: String?
    private let logger = Logger(subsystem: Bundle.main.bundleIdentifier ?? "ShoppingList", category: "Settings")

    init(api: any SettingsAPI, session: SessionModel, mcpURL: URL = AppConfig.baseURL.appendingPathComponent("mcp")) {
        self.api = api
        self.session = session
        self.mcpURL = mcpURL
    }

    var account: Account? { session.account }

    /// Members can remove anyone but themselves (leaving is a separate action).
    func isSelf(_ member: User) -> Bool { member.id == session.account?.user.id }

    // MARK: Loading

    /// Loads the household, invites, tokens and connections in parallel. Each part that fails keeps its previous value.
    func load() async {
        guard !isLoading else { return }
        isLoading = true
        defer { isLoading = false }
        let api = api
        async let householdResult = Self.attempt { try await api.household() }
        async let invitesResult = Self.attempt { try await api.invites() }
        async let tokensResult = Self.attempt { try await api.accessTokens() }
        async let connectionsResult = Self.attempt { try await api.connections() }

        var firstError: Error?
        switch await householdResult {
        case .success(let value):
            household = value
            loadError = nil
            await syncSessionHousehold(value)
        case .failure(let error):
            firstError = error
        }
        switch await invitesResult {
        case .success(let value): invites = value.sorted { $0.expiresAt > $1.expiresAt }
        case .failure(let error): firstError = firstError ?? error
        }
        switch await tokensResult {
        case .success(let value): tokens = value
        case .failure(let error): firstError = firstError ?? error
        }
        switch await connectionsResult {
        case .success(let value): connections = value
        case .failure(let error): firstError = firstError ?? error
        }

        guard let firstError else { return }
        logger.debug("Settings load failed: \(String(describing: firstError))")
        if household == nil {
            loadError = Self.message(for: firstError)
        } else {
            actionError = Self.message(for: firstError)
        }
    }

    // MARK: Household

    /// PATCHes a new household name (trimmed; empty or unchanged is ignored) and updates the list title.
    func renameHousehold(to rawName: String) async {
        let name = rawName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let household, !name.isEmpty, name != household.name, name != savingHouseholdName else { return }
        savingHouseholdName = name
        defer { savingHouseholdName = nil }
        do {
            let updated = try await api.updateHousehold(name: name, staples: nil, llmCleanup: nil)
            self.household = updated
            await syncSessionHousehold(updated)
        } catch {
            fail(error)
        }
    }

    func removeMember(_ member: User) async {
        guard !isSelf(member) else { return }
        do {
            try await api.removeMember(userID: member.id)
            household?.members.removeAll { $0.id == member.id }
        } catch {
            fail(error)
        }
    }

    // MARK: Invites

    func createInvite() async {
        guard !isWorking else { return }
        isWorking = true
        defer { isWorking = false }
        do {
            let invite = try await api.createInvite()
            invites.removeAll { $0.code == invite.code }
            invites.insert(invite, at: 0)
            createdInvite = invite
        } catch {
            fail(error)
        }
    }

    func revokeInvite(_ invite: Invite) async {
        do {
            try await api.revokeInvite(code: invite.code)
            invites.removeAll { $0.code == invite.code }
            if createdInvite?.code == invite.code { createdInvite = nil }
        } catch {
            fail(error)
        }
    }

    /// What the share sheet sends for an invite.
    static func shareText(for invite: Invite) -> String {
        "Join our shopping list: \(invite.url) (code \(invite.code))"
    }

    // MARK: Recipes

    var staples: [String] { household?.settings.staples ?? [] }

    /// Adds a staple (trimmed; ignored when empty or already present, case-insensitively) and saves the list.
    func addStaple(_ raw: String) async {
        let staple = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !staple.isEmpty, !staples.contains(where: { $0.caseInsensitiveCompare(staple) == .orderedSame }) else {
            return
        }
        await saveStaples(staples + [staple])
    }

    func removeStaples(at offsets: IndexSet) async {
        var updated = staples
        updated.remove(atOffsets: offsets)
        await saveStaples(updated)
    }

    func removeStaple(_ staple: String) async {
        await saveStaples(staples.filter { $0 != staple })
    }

    func setLLMCleanup(_ enabled: Bool) async {
        guard let previous = household, previous.settings.llmCleanup != enabled else { return }
        household?.settings.llmCleanup = enabled
        do {
            household = try await api.updateHousehold(name: nil, staples: nil, llmCleanup: enabled)
        } catch {
            household?.settings.llmCleanup = previous.settings.llmCleanup
            fail(error)
        }
    }

    private func saveStaples(_ updated: [String]) async {
        guard let previous = household, updated != previous.settings.staples else { return }
        household?.settings.staples = updated
        do {
            household = try await api.updateHousehold(name: nil, staples: updated, llmCleanup: nil)
        } catch {
            household?.settings.staples = previous.settings.staples
            fail(error)
        }
    }

    // MARK: Connections

    /// Creates a personal access token. Its plaintext goes to `createdToken` (shown once); the list keeps it without.
    func createToken(name rawName: String) async {
        let name = rawName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, !isWorking else { return }
        isWorking = true
        defer { isWorking = false }
        do {
            let created = try await api.createAccessToken(name: name)
            var listed = created
            listed.token = nil
            tokens.removeAll { $0.id == created.id }
            tokens.append(listed)
            createdToken = created
        } catch {
            fail(error)
        }
    }

    /// The "token created" sheet closed: forget the plaintext.
    func dismissCreatedToken() {
        createdToken = nil
    }

    func revokeToken(_ token: AccessToken) async {
        do {
            try await api.deleteAccessToken(id: token.id)
            tokens.removeAll { $0.id == token.id }
        } catch {
            fail(error)
        }
    }

    func revokeConnection(_ connection: Connection) async {
        do {
            try await api.deleteConnection(id: connection.id)
            connections.removeAll { $0.id == connection.id }
        } catch {
            fail(error)
        }
    }

    // MARK: Account

    /// PATCHes the user's name (trimmed; empty or unchanged is ignored).
    func updateName(_ rawName: String) async {
        let name = rawName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let account = session.account, !name.isEmpty, name != account.user.name, name != savingUserName else { return }
        savingUserName = name
        defer { savingUserName = nil }
        do {
            let updated = try await api.updateMe(name: name)
            await session.accountDidChange(updated)
            if let index = household?.members.firstIndex(where: { $0.id == updated.user.id }) {
                household?.members[index] = updated.user
            }
        } catch {
            fail(error)
        }
    }

    /// Leaves the household; the session moves to `needsHousehold` (clearing the local list and the outbox).
    func leaveHousehold() async {
        do {
            try await api.leaveHousehold()
            await session.didLeaveHousehold()
        } catch {
            fail(error)
        }
    }

    func signOut() async {
        await session.signOut()
    }

    /// Revokes every other app session of the account (other iPhones / Macs); this device stays signed in.
    func signOutOtherDevices() async {
        guard !isWorking else { return }
        isWorking = true
        defer { isWorking = false }
        otherDevicesMessage = nil
        do {
            let revoked = try await api.revokeOtherSessions()
            otherDevicesMessage = Self.otherDevicesMessage(revoked: revoked)
        } catch {
            fail(error)
        }
    }

    static func otherDevicesMessage(revoked: Int) -> String {
        switch revoked {
        case ...0: "No other devices were signed in."
        case 1: "Signed out 1 other device."
        default: "Signed out \(revoked) other devices."
        }
    }

    // MARK: Helpers

    /// Keeps the session's cached household (and so the list title) in step with the server.
    private func syncSessionHousehold(_ household: Household) async {
        guard var account = session.account, account.household != nil, account.household != household.summary else {
            return
        }
        account.household = household.summary
        await session.accountDidChange(account)
    }

    private func fail(_ error: Error) {
        logger.debug("Settings action failed: \(String(describing: error))")
        actionError = Self.message(for: error)
    }

    private static func attempt<T: Sendable>(_ body: @Sendable () async throws -> T) async -> Result<T, Error> {
        do {
            return .success(try await body())
        } catch {
            return .failure(error)
        }
    }

    static func message(for error: Error) -> String {
        guard let error = error as? APIError else { return "Something went wrong. Try again." }
        switch error {
        case .network:
            return "Can't reach the server. Check your connection and try again."
        case .rateLimited(_, let message):
            return message.isEmpty ? "Too many attempts. Wait a moment and try again." : message
        case .server(let status, _) where status >= 500:
            return "The server is unavailable right now. Try again in a moment."
        case .server(_, let message):
            return message
        case .unauthorized, .notSignedIn:
            return "You were signed out. Sign in again to continue."
        case .decoding:
            return "The server sent an unexpected response. Try again later."
        }
    }
}
