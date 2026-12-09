import SwiftUI

/// DEBUG-only way to look at the settings screen with sample data on a simulator, without signing in.
///
/// Launch with `-UIPreviewSettings`: the sample list opens with the settings sheet presented. Optional:
/// `-UIPreviewSettingsPage staples|tokens|connections` pushes that page; `-UIPreviewSettingsAction newToken|invite`
/// creates a token / an invite once loaded (to see their sheets). Always nil in Release builds.
enum SettingsPreviewHarness {
    @MainActor
    static func makeIfRequested(arguments: [String] = ProcessInfo.processInfo.arguments) -> AnyView? {
        #if DEBUG
        guard arguments.contains("-UIPreviewSettings") else { return nil }
        let page = value(after: "-UIPreviewSettingsPage", in: arguments).flatMap(SettingsPage.init(rawValue:))
        let action = value(after: "-UIPreviewSettingsAction", in: arguments)
        return AnyView(SettingsHarnessRoot(page: page, action: action))
        #else
        return nil
        #endif
    }

    private static func value(after flag: String, in arguments: [String]) -> String? {
        guard let index = arguments.firstIndex(of: flag), arguments.indices.contains(index + 1) else { return nil }
        return arguments[index + 1]
    }
}

#if DEBUG
private struct SettingsHarnessRoot: View {
    @StateObject private var list = ListPreviewData.makeModel(suiteName: "SettingsPreviewHarness.list")
    @StateObject private var settings: SettingsModel
    @ObservedObject private var session: SessionModel
    @State private var showsSettings = true
    private let page: SettingsPage?
    private let action: String?

    init(page: SettingsPage?, action: String?) {
        self.page = page
        self.action = action
        let session = SettingsPreviewData.makeSession()
        self.session = session
        _settings = StateObject(wrappedValue: SettingsModel(
            api: PreviewSettingsAPI(), session: session, mcpURL: URL(string: "https://list.example.com/mcp")!
        ))
    }

    var body: some View {
        ListScreen(
            householdName: session.account?.household?.name ?? "Shopping List",
            onOpenSettings: { showsSettings = true }
        )
        .environmentObject(list)
        .sheet(isPresented: $showsSettings) {
            SettingsView(model: settings, initialPath: page.map { [$0] } ?? [])
                .task {
                    await settings.load()
                    switch action {
                    case "newToken": await settings.createToken(name: "OpenClaw")
                    case "invite": await settings.createInvite()
                    default: break
                    }
                }
        }
    }
}

enum SettingsPreviewData {
    static let me = User(id: "u-ana", email: "ana@example.com", name: "Ana")
    static let household = Household(
        id: "h-home",
        name: "Home",
        members: [me, User(id: "u-ben", email: "ben@example.com", name: "Ben"), User(id: "u-cy", email: "cy@example.com")],
        settings: HouseholdSettings(staples: ["Salt", "Pepper", "Water", "Olive oil"], llmCleanup: true),
        llmAvailable: true
    )

    /// A signed-in session (cached account in a scratch defaults suite) that never touches the network.
    @MainActor
    static func makeSession() -> SessionModel {
        let suite = "SettingsPreviewHarness.session"
        let defaults = UserDefaults(suiteName: suite)!
        defaults.removePersistentDomain(forName: suite)
        let account = Account(user: me, household: household.summary, canCreateHousehold: false)
        defaults.set(try? JSONCoding.makeEncoder().encode(account), forKey: SessionModel.accountDefaultsKey)
        return SessionModel(
            api: PreviewSessionAPI(account: account),
            tokens: PreviewTokenStore(),
            defaults: defaults,
            notificationCenter: NotificationCenter(),
            linkHosts: []
        )
    }
}

/// In-memory household server for the harness and SwiftUI previews.
actor PreviewSettingsAPI: SettingsAPI {
    private var household = SettingsPreviewData.household
    private var inviteList = [
        Invite(code: "K7QP2M9X", url: "https://list.example.com/invite/K7QP2M9X", expiresAt: Date(timeIntervalSinceNow: 5 * 86_400)),
    ]
    private var tokenList = [
        AccessToken(id: "t1", name: "OpenClaw", createdAt: Date(timeIntervalSinceNow: -20 * 86_400),
                    lastUsedAt: Date(timeIntervalSinceNow: -3 * 3600)),
        AccessToken(id: "t2", name: "Claude Code", createdAt: Date(timeIntervalSinceNow: -2 * 86_400)),
    ]
    private var connectionList = [
        Connection(id: "c1", clientID: "claude", clientName: "Claude", createdAt: Date(timeIntervalSinceNow: -9 * 86_400),
                   lastUsedAt: Date(timeIntervalSinceNow: -26 * 3600)),
    ]

    func household() async throws -> Household { household }

    func updateHousehold(name: String?, staples: [String]?, llmCleanup: Bool?) async throws -> Household {
        if let name { household.name = name }
        if let staples { household.settings.staples = staples }
        if let llmCleanup { household.settings.llmCleanup = llmCleanup }
        return household
    }

    func invites() async throws -> [Invite] { inviteList }

    func createInvite() async throws -> Invite {
        let code = String((0..<8).map { _ in "ABCDEFGHJKMNPQRSTUVWXYZ23456789".randomElement()! })
        let invite = Invite(code: code, url: "https://list.example.com/invite/\(code)", expiresAt: Date(timeIntervalSinceNow: 7 * 86_400))
        inviteList.insert(invite, at: 0)
        return invite
    }

    func revokeInvite(code: String) async throws { inviteList.removeAll { $0.code == code } }
    func removeMember(userID: String) async throws { household.members.removeAll { $0.id == userID } }
    func leaveHousehold() async throws {}

    func accessTokens() async throws -> [AccessToken] { tokenList }

    func createAccessToken(name: String) async throws -> AccessToken {
        let token = AccessToken(id: UUID().uuidString, name: name, token: "pat_PREVIEW0preview0PREVIEW0preview0PREVIEW0", createdAt: Date())
        var listed = token
        listed.token = nil
        tokenList.append(listed)
        return token
    }

    func deleteAccessToken(id: String) async throws { tokenList.removeAll { $0.id == id } }
    func connections() async throws -> [Connection] { connectionList }
    func deleteConnection(id: String) async throws { connectionList.removeAll { $0.id == id } }

    func updateMe(name: String) async throws -> Account {
        var me = SettingsPreviewData.me
        me.name = name
        return Account(user: me, household: household.summary, canCreateHousehold: false)
    }

    func revokeOtherSessions() async throws -> Int { 2 }
}

/// `SessionAPI` that answers locally (the harness never signs in or out for real).
actor PreviewSessionAPI: SessionAPI {
    private let account: Account

    init(account: Account) { self.account = account }

    func startLogin(email: String, inviteCode: String?) async throws -> AuthStartResponse { AuthStartResponse(loginID: "preview") }
    func resendLogin(loginID: String) async throws -> AuthStartResponse { AuthStartResponse(loginID: loginID) }
    func verify(email: String, code: String) async throws -> AuthSession { throw APIError.notSignedIn }
    func verify(linkToken: String) async throws -> AuthSession { throw APIError.notSignedIn }
    func logout(token: String) async throws {}
    func me() async throws -> Account { account }
    func createHousehold(name: String) async throws -> HouseholdSummary { throw APIError.notSignedIn }
    func joinHousehold(inviteCode: String) async throws -> HouseholdSummary { throw APIError.notSignedIn }
}

/// In-memory token store (keeps the harness out of the keychain).
final class PreviewTokenStore: TokenStoring, @unchecked Sendable {
    private let lock = NSLock()
    private var value: String? = "preview"

    func token() -> String? { lock.withLock { value } }
    func save(_ token: String) throws { lock.withLock { value = token } }
    func clear() { lock.withLock { value = nil } }
}

#Preview("Settings") {
    let session = SettingsPreviewData.makeSession()
    return SettingsView(api: PreviewSettingsAPI(), session: session)
}
#endif
