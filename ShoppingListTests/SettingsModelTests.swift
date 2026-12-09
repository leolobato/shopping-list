import Foundation
import Testing
@testable import ShoppingList

// MARK: - Double

/// In-memory `SettingsAPI` with the server's shapes; records calls and fails the next call when asked.
actor FakeSettingsAPI: SettingsAPI {
    static let me = FakeSessionAPI.user
    static let ben = User(id: "u2", email: "ben@example.com", name: "Ben")

    var current = Household(
        id: "h1", name: "Home", members: [me, ben],
        settings: HouseholdSettings(staples: ["Salt", "Water"], llmCleanup: false), llmAvailable: true
    )
    var inviteList = [Invite(code: "OLD12345", url: "https://list.example.com/invite/OLD12345", expiresAt: utc(2026, 12, 1, 0, 0, 0))]
    var tokenList = [AccessToken(id: "t1", name: "OpenClaw", createdAt: utc(2026, 11, 1, 0, 0, 0))]
    var connectionList = [Connection(id: "c1", clientID: "claude", clientName: "Claude", createdAt: utc(2026, 11, 2, 0, 0, 0))]
    /// Thrown by the next call, then cleared.
    var nextError: APIError?
    /// Thrown by every `household()` call while set.
    var householdError: APIError?
    /// What `revokeOtherSessions()` reports.
    var otherSessions = 2

    private(set) var calls: [String] = []
    private(set) var patches: [(name: String?, staples: [String]?, llmCleanup: Bool?)] = []

    func failNext(_ error: APIError) { nextError = error }
    func set(householdError: APIError?) { self.householdError = householdError }
    func set(household: Household) { current = household }
    func set(otherSessions: Int) { self.otherSessions = otherSessions }

    private func record(_ call: String) throws {
        calls.append(call)
        if let error = nextError {
            nextError = nil
            throw error
        }
    }

    func household() async throws -> Household {
        try record("household")
        if let householdError { throw householdError }
        return current
    }

    func updateHousehold(name: String?, staples: [String]?, llmCleanup: Bool?) async throws -> Household {
        try record("updateHousehold")
        patches.append((name, staples, llmCleanup))
        if let name { current.name = name }
        if let staples { current.settings.staples = staples }
        if let llmCleanup { current.settings.llmCleanup = llmCleanup }
        return current
    }

    func invites() async throws -> [Invite] {
        try record("invites")
        return inviteList
    }

    func createInvite() async throws -> Invite {
        try record("createInvite")
        let invite = Invite(code: "NEW98765", url: "https://list.example.com/invite/NEW98765", expiresAt: utc(2026, 12, 16, 0, 0, 0))
        inviteList.append(invite)
        return invite
    }

    func revokeInvite(code: String) async throws {
        try record("revokeInvite:\(code)")
        inviteList.removeAll { $0.code == code }
    }

    func removeMember(userID: String) async throws {
        try record("removeMember:\(userID)")
        current.members.removeAll { $0.id == userID }
    }

    func leaveHousehold() async throws {
        try record("leave")
    }

    func accessTokens() async throws -> [AccessToken] {
        try record("tokens")
        return tokenList
    }

    func createAccessToken(name: String) async throws -> AccessToken {
        try record("createToken:\(name)")
        let token = AccessToken(id: "t2", name: name, token: "pat_secret", createdAt: utc(2026, 12, 9, 0, 0, 0))
        var listed = token
        listed.token = nil
        tokenList.append(listed)
        return token
    }

    func deleteAccessToken(id: String) async throws {
        try record("deleteToken:\(id)")
        tokenList.removeAll { $0.id == id }
    }

    func connections() async throws -> [Connection] {
        try record("connections")
        return connectionList
    }

    func deleteConnection(id: String) async throws {
        try record("deleteConnection:\(id)")
        connectionList.removeAll { $0.id == id }
    }

    func updateMe(name: String) async throws -> Account {
        try record("updateMe:\(name)")
        var user = Self.me
        user.name = name
        return Account(user: user, household: current.summary, canCreateHousehold: false)
    }

    func revokeOtherSessions() async throws -> Int {
        try record("revokeOtherSessions")
        defer { otherSessions = 0 }
        return otherSessions
    }
}

// MARK: - Tests

@MainActor
struct SettingsModelTests {
    let api = FakeSettingsAPI()
    let harness = SessionHarness(token: "tok", cachedAccount: Account(user: FakeSessionAPI.user, household: FakeSessionAPI.home))

    private func makeModel() -> SettingsModel {
        SettingsModel(api: api, session: harness.model, mcpURL: URL(string: "https://list.example.com/mcp")!)
    }

    private func loadedModel() async -> SettingsModel {
        let model = makeModel()
        await model.load()
        return model
    }

    @Test func loadFillsEverySection() async {
        let model = await loadedModel()
        #expect(model.household?.name == "Home")
        #expect(model.household?.members.map(\.id) == ["u1", "u2"])
        #expect(model.staples == ["Salt", "Water"])
        #expect(model.invites.map(\.code) == ["OLD12345"])
        #expect(model.tokens.map(\.id) == ["t1"])
        #expect(model.connections.map(\.clientName) == ["Claude"])
        #expect(model.loadError == nil)
        #expect(model.actionError == nil)
        #expect(!model.isLoading)
        #expect(model.mcpURL.absoluteString == "https://list.example.com/mcp")
        #expect(model.connectURL.absoluteString == "https://list.example.com/connect")
    }

    @Test func loadFailureWithNothingShownIsALoadError() async {
        await api.set(householdError: .network(code: -1009, message: "offline"))
        let model = await loadedModel()
        #expect(model.household == nil)
        #expect(model.loadError == "Can't reach the server. Check your connection and try again.")
        #expect(model.actionError == nil)

        await api.set(householdError: nil)
        await model.load()
        #expect(model.household?.name == "Home")
        #expect(model.loadError == nil)
    }

    @Test func refreshFailureKeepsDataAndShowsAnAlert() async {
        let model = await loadedModel()
        await api.set(householdError: .server(status: 500, message: "boom"))
        await model.load()
        #expect(model.household?.name == "Home")
        #expect(model.loadError == nil)
        #expect(model.actionError == "The server is unavailable right now. Try again in a moment.")
    }

    @Test func loadKeepsTheSessionHouseholdNameInStep() async {
        var renamed = await api.current
        renamed.name = "Casa"
        await api.set(household: renamed)
        _ = await loadedModel()
        #expect(harness.model.account?.household?.name == "Casa")
        #expect(harness.cachedAccount?.household?.name == "Casa")
        #expect(harness.clearCount == 0) // same household id: the list stays
    }

    @Test func renameHouseholdPatchesAndUpdatesTheListTitle() async {
        let model = await loadedModel()

        await model.renameHousehold(to: "   ")
        await model.renameHousehold(to: "Home")
        #expect(await api.patches.isEmpty)

        await model.renameHousehold(to: "  Beach House ")
        let patches = await api.patches
        #expect(patches.count == 1)
        #expect(patches.first?.name == "Beach House")
        #expect(patches.first?.staples == nil)
        #expect(model.household?.name == "Beach House")
        #expect(harness.model.account?.household?.name == "Beach House")
    }

    @Test func staplesAddAndRemoveSaveTheWholeList() async {
        let model = await loadedModel()

        await model.addStaple("  Olive oil ")
        #expect(model.staples == ["Salt", "Water", "Olive oil"])
        await model.addStaple("salt") // already there, case-insensitively
        await model.addStaple(" ")
        #expect(await api.patches.map(\.staples) == [["Salt", "Water", "Olive oil"]])

        await model.removeStaples(at: IndexSet(integer: 0))
        #expect(model.staples == ["Water", "Olive oil"])
        await model.removeStaple("Water")
        #expect(model.staples == ["Olive oil"])
        #expect(await api.current.settings.staples == ["Olive oil"])
        #expect(await api.patches.allSatisfy { $0.name == nil && $0.llmCleanup == nil })
    }

    @Test func failedStapleSaveRollsBack() async {
        let model = await loadedModel()
        await api.failNext(.server(status: 422, message: "Too many staples"))
        await model.addStaple("Pepper")
        #expect(model.staples == ["Salt", "Water"])
        #expect(model.actionError == "Too many staples")
    }

    @Test func llmCleanupToggleSaves() async {
        let model = await loadedModel()
        #expect(model.household?.llmAvailable == true)
        await model.setLLMCleanup(true)
        #expect(model.household?.settings.llmCleanup == true)
        #expect(await api.patches.last?.llmCleanup == true)

        await api.failNext(.network(code: -1009, message: "offline"))
        await model.setLLMCleanup(false)
        #expect(model.household?.settings.llmCleanup == true) // rolled back
        #expect(model.actionError != nil)
    }

    @Test func createInviteShowsItAndRevokeRemovesIt() async {
        let model = await loadedModel()
        await model.createInvite()
        #expect(model.createdInvite?.code == "NEW98765")
        #expect(model.invites.map(\.code) == ["NEW98765", "OLD12345"])
        #expect(SettingsModel.shareText(for: model.createdInvite!)
            == "Join our shopping list: https://list.example.com/invite/NEW98765 (code NEW98765)")

        await model.revokeInvite(model.invites[0])
        #expect(await api.calls.contains("revokeInvite:NEW98765"))
        #expect(model.invites.map(\.code) == ["OLD12345"])
        #expect(model.createdInvite == nil)
    }

    @Test func failedInviteCreationShowsTheServerMessage() async {
        let model = await loadedModel()
        await api.failNext(.server(status: 403, message: "Not allowed"))
        await model.createInvite()
        #expect(model.createdInvite == nil)
        #expect(model.invites.map(\.code) == ["OLD12345"])
        #expect(model.actionError == "Not allowed")
        #expect(!model.isWorking)
    }

    @Test func newTokenIsShownOnceAndNeverListedWithItsSecret() async {
        let model = await loadedModel()
        await model.createToken(name: "  ")
        #expect(!(await api.calls.contains { $0.hasPrefix("createToken") }))

        await model.createToken(name: " Claude Code ")
        #expect(await api.calls.contains("createToken:Claude Code"))
        #expect(model.createdToken?.token == "pat_secret")
        #expect(model.tokens.map(\.id) == ["t1", "t2"])
        #expect(model.tokens.allSatisfy { $0.token == nil })

        model.dismissCreatedToken()
        #expect(model.createdToken == nil)
        #expect(model.tokens.allSatisfy { $0.token == nil })

        await model.load()
        #expect(model.tokens.allSatisfy { $0.token == nil })
    }

    @Test func revokeTokenAndConnection() async {
        let model = await loadedModel()
        await model.revokeToken(model.tokens[0])
        await model.revokeConnection(model.connections[0])
        #expect(model.tokens.isEmpty)
        #expect(model.connections.isEmpty)
        #expect(await api.calls.contains("deleteToken:t1"))
        #expect(await api.calls.contains("deleteConnection:c1"))
    }

    @Test func failedRevokeKeepsTheRow() async {
        let model = await loadedModel()
        await api.failNext(.network(code: -1009, message: "offline"))
        await model.revokeToken(model.tokens[0])
        #expect(model.tokens.map(\.id) == ["t1"])
        #expect(model.actionError != nil)
    }

    @Test func membersCanRemoveOthersButNotThemselves() async {
        let model = await loadedModel()
        let me = model.household!.members[0]
        let ben = model.household!.members[1]
        #expect(model.isSelf(me))
        #expect(!model.isSelf(ben))

        await model.removeMember(me)
        #expect(!(await api.calls.contains { $0.hasPrefix("removeMember") }))

        await model.removeMember(ben)
        #expect(await api.calls.contains("removeMember:u2"))
        #expect(model.household?.members.map(\.id) == ["u1"])
    }

    @Test func renamingYourselfUpdatesTheSessionAndTheMemberRow() async {
        let model = await loadedModel()
        await model.updateName(" Ana Maria ")
        #expect(await api.calls.contains("updateMe:Ana Maria"))
        #expect(harness.model.account?.user.name == "Ana Maria")
        #expect(harness.cachedAccount?.user.name == "Ana Maria")
        #expect(model.household?.members.first?.name == "Ana Maria")
    }

    @Test func leavingMovesTheSessionToNeedsHousehold() async {
        let model = await loadedModel()
        #expect(harness.model.state.isReady)

        await model.leaveHousehold()

        #expect(await api.calls.contains("leave"))
        #expect(harness.model.state == .needsHousehold(Account(user: FakeSessionAPI.user, household: nil)))
        #expect(harness.cachedAccount?.household == nil)
        #expect(harness.clearCount == 1) // the list (and outbox) for the old household is cleared
    }

    @Test func failedLeaveStaysInTheHousehold() async {
        let model = await loadedModel()
        await api.failNext(.server(status: 500, message: "boom"))
        await model.leaveHousehold()
        #expect(harness.model.state.isReady)
        #expect(harness.clearCount == 0)
        #expect(model.actionError != nil)
    }

    @Test func signOutOtherDevicesReportsTheCountAndKeepsThisSession() async {
        let model = await loadedModel()
        await model.signOutOtherDevices()
        #expect(await api.calls.contains("revokeOtherSessions"))
        #expect(model.otherDevicesMessage == "Signed out 2 other devices.")
        #expect(model.actionError == nil)
        #expect(!model.isWorking)
        #expect(harness.model.state.isReady)
        #expect(harness.tokens.token() == "tok")
        #expect(harness.clearCount == 0)

        // Nothing left to sign out the second time.
        await model.signOutOtherDevices()
        #expect(model.otherDevicesMessage == "No other devices were signed in.")

        await api.set(otherSessions: 1)
        await model.signOutOtherDevices()
        #expect(model.otherDevicesMessage == "Signed out 1 other device.")
    }

    @Test func failedSignOutOtherDevicesShowsAnError() async {
        let model = await loadedModel()
        await api.failNext(.server(status: 403, message: "Not available for access tokens"))
        await model.signOutOtherDevices()
        #expect(model.actionError == "Not available for access tokens")
        #expect(model.otherDevicesMessage == nil)
        #expect(!model.isWorking)
        #expect(harness.model.state.isReady)
    }

    @Test func signOutEndsTheSession() async {
        let model = await loadedModel()
        await model.signOut()
        #expect(harness.model.state == .signedOut)
        #expect(harness.tokens.token() == nil)
        #expect(harness.clearCount == 1)
    }
}

// MARK: - Outbox cleanup

/// Sign-out and leaving the household drop pending Share Extension imports, through the same routine `AppEnvironment`
/// hands to `SessionModel`.
@MainActor
struct OutboxCleanupTests {
    let outbox = makeTempDirectory()
    let listAPI = FakeAPI(list: .sample(seq: 1, items: [ListItem(id: "milk", text: "Milk", position: 1)]))
    let store: ListStore
    let sync: SyncCoordinator
    let tokens = InMemoryTokenStore("tok")
    let sessionAPI = FakeSessionAPI()
    let defaults: UserDefaults

    init() {
        store = ListStore(directory: makeTempDirectory(), api: listAPI)
        sync = SyncCoordinator(store: store, api: listAPI, events: nil, outboxDirectory: outbox)
        let suite = "OutboxCleanupTests-\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)!
        let account = Account(user: FakeSessionAPI.user, household: FakeSessionAPI.home)
        defaults.set(try! JSONCoding.makeEncoder().encode(account), forKey: SessionModel.accountDefaultsKey)
    }

    private func makeSession() -> SessionModel {
        SessionModel(
            api: sessionAPI, tokens: tokens, defaults: defaults, notificationCenter: NotificationCenter(),
            linkHosts: [], clearLocalData: { [sync, store] in await AppEnvironment.clearLocalData(sync: sync, store: store) }
        )
    }

    private func writeOutboxFiles() throws {
        try Data(#"{"text": "Soup"}"#.utf8).write(to: outbox.appendingPathComponent("1.json"))
        try Data(#"{"url": "https://example.com/r"}"#.utf8).write(to: outbox.appendingPathComponent("2.json"))
    }

    private func outboxContents() throws -> [String] {
        try FileManager.default.contentsOfDirectory(atPath: outbox.path)
    }

    @Test func discardOutboxRemovesEveryFileAndToleratesNoDirectory() throws {
        try writeOutboxFiles()
        try Data("x".utf8).write(to: outbox.appendingPathComponent(".tmp-partial"))
        sync.discardOutbox()
        #expect(try outboxContents().isEmpty)

        SyncCoordinator.discardOutbox(at: nil)
        SyncCoordinator.discardOutbox(at: outbox.appendingPathComponent("missing", isDirectory: true))
    }

    @Test func signOutDiscardsPendingShares() async throws {
        try writeOutboxFiles()
        let session = makeSession()
        #expect(session.state.isReady)

        await session.signOut()

        #expect(session.state == .signedOut)
        #expect(try outboxContents().isEmpty)
        #expect(await store.visible.items.isEmpty)
    }

    @Test func leavingTheHouseholdDiscardsPendingShares() async throws {
        try writeOutboxFiles()
        let session = makeSession()

        await session.didLeaveHousehold()

        #expect(session.state == .needsHousehold(Account(user: FakeSessionAPI.user, household: nil)))
        #expect(try outboxContents().isEmpty)
    }

    @Test func stayingInTheHouseholdKeepsPendingShares() async throws {
        try writeOutboxFiles()
        let session = makeSession()
        var renamed = Account(user: FakeSessionAPI.user, household: FakeSessionAPI.home)
        renamed.household?.name = "Casa"

        await session.accountDidChange(renamed)

        #expect(session.account?.household?.name == "Casa")
        #expect(try outboxContents().sorted() == ["1.json", "2.json"])
    }
}
