import Foundation
import Testing
@testable import ShoppingList

// MARK: - Doubles

final class InMemoryTokenStore: TokenStoring, @unchecked Sendable {
    private let lock = NSLock()
    private var value: String?

    init(_ token: String? = nil) { value = token }

    func token() -> String? { lock.withLock { value } }
    func save(_ token: String) throws { lock.withLock { value = token } }
    func clear() { lock.withLock { value = nil } }
}

/// In-memory `SessionAPI` with the server's status codes and messages.
actor FakeSessionAPI: SessionAPI {
    static let user = User(id: "u1", email: "ana@example.com", name: "ana")
    static let home = HouseholdSummary(id: "h1", name: "Home")

    var validCode = "123456"
    /// Session returned by a successful verify (code or link).
    var session = AuthSession(token: "tok-1", user: user, household: nil)
    var linkTokens: Set<String> = ["link-1"]
    var account = Account(user: user, household: nil, canCreateHousehold: false)
    var meError: APIError?
    var startError: APIError?
    var resendError: APIError?
    var validInvites: [String: HouseholdSummary] = ["ABCD1234": home]
    var canCreate = false
    /// While true, `verify(email:code:)` waits before answering (to race it against a link).
    var holdCodeVerify = false

    private(set) var startCalls: [(email: String, invite: String?)] = []
    private(set) var resendCalls: [String] = []
    private(set) var verifyCodeCalls: [String] = []
    private(set) var verifyLinkCalls: [String] = []
    private(set) var meCalls = 0
    private(set) var joinCalls: [String] = []
    private(set) var createCalls: [String] = []
    private(set) var logoutTokens: [String] = []

    func set(account: Account) { self.account = account }
    func set(meError: APIError?) { self.meError = meError }
    func set(startError: APIError?) { self.startError = startError }
    func set(resendError: APIError?) { self.resendError = resendError }
    func set(session: AuthSession) { self.session = session }
    func set(canCreate: Bool) { self.canCreate = canCreate }
    func set(holdCodeVerify: Bool) { self.holdCodeVerify = holdCodeVerify }

    func startLogin(email: String, inviteCode: String?) async throws -> AuthStartResponse {
        startCalls.append((email, inviteCode))
        if let startError { throw startError }
        return AuthStartResponse(loginID: "L\(startCalls.count)")
    }

    func resendLogin(loginID: String) async throws -> AuthStartResponse {
        resendCalls.append(loginID)
        if let resendError { throw resendError }
        return AuthStartResponse(loginID: loginID)
    }

    func verify(email: String, code: String) async throws -> AuthSession {
        verifyCodeCalls.append(code)
        while holdCodeVerify { try? await Task.sleep(nanoseconds: 1_000_000) }
        guard code == validCode else { throw APIError.server(status: 400, message: "Invalid or expired code") }
        return session
    }

    func verify(linkToken: String) async throws -> AuthSession {
        verifyLinkCalls.append(linkToken)
        guard linkTokens.remove(linkToken) != nil else { throw APIError.server(status: 400, message: "Invalid or expired code") }
        return session
    }

    func logout(token: String) async throws { logoutTokens.append(token) }

    func me() async throws -> Account {
        meCalls += 1
        if let meError { throw meError }
        return account
    }

    func createHousehold(name: String) async throws -> HouseholdSummary {
        createCalls.append(name)
        guard canCreate else { throw APIError.server(status: 403, message: "Ask a household member for an invite") }
        account.household = HouseholdSummary(id: "h-new", name: name)
        return account.household!
    }

    func joinHousehold(inviteCode: String) async throws -> HouseholdSummary {
        joinCalls.append(inviteCode)
        guard let household = validInvites[inviteCode] else {
            throw APIError.server(status: 400, message: "Invalid or expired invite code")
        }
        account.household = household
        return household
    }
}

@MainActor
final class SessionHarness {
    let api = FakeSessionAPI()
    let tokens: InMemoryTokenStore
    let defaults: UserDefaults
    let center = NotificationCenter()
    var clock = Date(timeIntervalSince1970: 1_000_000)
    private(set) var clearCount = 0
    lazy var model: SessionModel = makeModel()

    init(token: String? = nil, cachedAccount: Account? = nil) {
        tokens = InMemoryTokenStore(token)
        let suite = "SessionModelTests-\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)!
        defaults.removePersistentDomain(forName: suite)
        if let cachedAccount {
            defaults.set(try! JSONCoding.makeEncoder().encode(cachedAccount), forKey: SessionModel.accountDefaultsKey)
        }
    }

    func makeModel() -> SessionModel {
        SessionModel(
            api: api, tokens: tokens, defaults: defaults, notificationCenter: center,
            linkHosts: ["list.example.com"],
            now: { [unowned self] in MainActor.assumeIsolated { self.clock } },
            clearLocalData: { [unowned self] in self.clearCount += 1 }
        )
    }

    var cachedAccount: Account? {
        defaults.data(forKey: SessionModel.accountDefaultsKey).flatMap { try? JSONCoding.makeDecoder().decode(Account.self, from: $0) }
    }
}

/// Waits (yielding) until `condition` holds or about a second passes.
@MainActor
func eventually(_ condition: () -> Bool) async -> Bool {
    for _ in 0..<1000 {
        if condition() { return true }
        try? await Task.sleep(nanoseconds: 1_000_000)
    }
    return condition()
}

// MARK: - Tests

@MainActor
struct SessionModelTests {
    let user = FakeSessionAPI.user
    let home = FakeSessionAPI.home

    @Test func startsSignedOutWithoutToken() {
        let harness = SessionHarness(cachedAccount: Account(user: FakeSessionAPI.user, household: FakeSessionAPI.home))
        #expect(harness.model.state == .signedOut)
        #expect(harness.cachedAccount == nil) // a stale cache without a token is dropped
    }

    @Test func codeFlowThenJoinReachesReady() async throws {
        let harness = SessionHarness()
        let model = harness.model

        await model.startLogin(email: "  Ana@Example.com ")
        #expect(model.pendingLogin?.email == "Ana@Example.com")
        #expect(model.pendingLogin?.sentAt == harness.clock)
        #expect(await harness.api.startCalls.first?.invite == nil)

        await model.verify(code: "000000")
        #expect(model.state == .signedOut)
        #expect(model.errorMessage?.contains("wrong or has expired") == true)
        #expect(harness.tokens.token() == nil)

        await model.verify(code: "123456")
        let fresh = Account(user: user, household: nil, canCreateHousehold: false)
        #expect(model.state == .needsHousehold(fresh))
        #expect(model.pendingLogin == nil)
        #expect(model.errorMessage == nil)
        #expect(harness.tokens.token() == "tok-1")
        #expect(await harness.api.meCalls == 1)

        await model.join(inviteCode: "zzzz-9999")
        #expect(model.errorMessage == "Invalid or expired invite code")
        #expect(model.suggestedInviteCode == "ZZZZ9999")
        #expect(model.state == .needsHousehold(fresh))

        await model.join(inviteCode: "abcd-1234")
        #expect(await harness.api.joinCalls == ["ZZZZ9999", "ABCD1234"])
        let ready = Account(user: user, household: home, canCreateHousehold: false)
        #expect(model.state == .ready(ready))
        #expect(model.errorMessage == nil)
        #expect(harness.cachedAccount == ready)
        #expect(harness.clearCount == 0)
    }

    @Test func createHouseholdOnlyWhenAllowed() async {
        let harness = SessionHarness(token: "tok", cachedAccount: Account(user: FakeSessionAPI.user, household: nil))
        let model = harness.model
        await model.createHousehold(name: "Nope")
        #expect(model.errorMessage == "Ask a household member for an invite")

        await harness.api.set(canCreate: true)
        await model.createHousehold(name: "  Beach House ")
        #expect(await harness.api.createCalls == ["Nope", "Beach House"])
        #expect(model.state.isReady)
        #expect(model.account?.household?.name == "Beach House")
    }

    @Test func linkWhileCodeIsVerifyingSignsInOnce() async {
        let harness = SessionHarness()
        await harness.api.set(session: AuthSession(token: "tok-race", user: FakeSessionAPI.user, household: FakeSessionAPI.home))
        await harness.api.set(account: Account(user: FakeSessionAPI.user, household: FakeSessionAPI.home, canCreateHousehold: true))
        let model = harness.model
        await model.startLogin(email: "ana@example.com")

        // The code is typed first; its request is still in flight when the emailed link opens the app.
        await harness.api.set(holdCodeVerify: true)
        let codeTask = Task { await model.verify(code: "123456") }
        while await harness.api.verifyCodeCalls.isEmpty { await Task.yield() }
        let linkTask = Task { await model.handle(url: URL(string: "https://list.example.com/auth/link/link-1")!) }
        while await harness.api.verifyLinkCalls.isEmpty { await Task.yield() }
        await linkTask.value
        await harness.api.set(holdCodeVerify: false)
        await codeTask.value

        #expect(model.state == .ready(Account(user: user, household: home, canCreateHousehold: true)))
        #expect(harness.tokens.token() == "tok-race")
        #expect(await harness.api.meCalls == 1)
        #expect(model.pendingLogin == nil)
        #expect(model.errorMessage == nil)
        #expect(harness.clearCount == 0)
    }

    @Test func codeAfterLinkSignInIsIgnored() async {
        let harness = SessionHarness()
        let model = harness.model
        await model.startLogin(email: "ana@example.com")
        await model.handle(url: URL(string: "https://list.example.com/auth/link/link-1")!)
        #expect(model.state == .needsHousehold(Account(user: user, household: nil)))

        await model.verify(code: "123456")
        #expect(await harness.api.verifyCodeCalls.isEmpty)
        #expect(await harness.api.meCalls == 1)
    }

    @Test func unauthorizedNotificationSignsOut() async {
        let account = Account(user: FakeSessionAPI.user, household: FakeSessionAPI.home)
        let harness = SessionHarness(token: "tok", cachedAccount: account)
        let model = harness.model
        #expect(model.state == .ready(account))

        harness.center.post(name: .apiUnauthorized, object: nil)
        #expect(await eventually { model.state == .signedOut })
        #expect(harness.tokens.token() == nil)
        #expect(harness.cachedAccount == nil)
        #expect(harness.clearCount == 1)
        #expect(await harness.api.logoutTokens.isEmpty) // the token is already dead

        // A second 401 is a no-op.
        await model.handleUnauthorized()
        #expect(harness.clearCount == 1)
    }

    @Test func userSignOutRevokesAndClears() async {
        let account = Account(user: FakeSessionAPI.user, household: FakeSessionAPI.home)
        let harness = SessionHarness(token: "tok", cachedAccount: account)
        let model = harness.model
        await model.signOut()
        #expect(model.state == .signedOut)
        #expect(harness.tokens.token() == nil)
        #expect(harness.cachedAccount == nil)
        #expect(harness.clearCount == 1)
        var revoked: [String] = []
        for _ in 0..<1000 where revoked.isEmpty {
            revoked = await harness.api.logoutTokens
            try? await Task.sleep(nanoseconds: 1_000_000)
        }
        #expect(revoked == ["tok"])
    }

    @Test func restoresFromCacheAndRefreshes() async {
        let cached = Account(user: FakeSessionAPI.user, household: FakeSessionAPI.home)
        let harness = SessionHarness(token: "tok", cachedAccount: cached)
        let model = harness.model
        #expect(model.state == .ready(cached))

        // Offline: keep the cached state and the token.
        await harness.api.set(meError: .network(code: -1009, message: "offline"))
        await model.refreshAccount()
        #expect(model.state == .ready(cached))
        #expect(harness.tokens.token() == "tok")

        // Removed from the household elsewhere: back to onboarding, local list cleared.
        await harness.api.set(meError: nil)
        await harness.api.set(account: Account(user: FakeSessionAPI.user, household: nil, canCreateHousehold: true))
        await model.refreshAccount()
        #expect(model.state == .needsHousehold(Account(user: user, household: nil, canCreateHousehold: true)))
        #expect(harness.clearCount == 1)
    }

    @Test func restoresWithoutCache() async {
        let harness = SessionHarness(token: "tok")
        await harness.api.set(account: Account(user: FakeSessionAPI.user, household: FakeSessionAPI.home))
        let model = harness.model
        #expect(model.state == .restoring)

        await harness.api.set(meError: .server(status: 502, message: "Bad Gateway"))
        await model.refreshAccount()
        #expect(model.state == .restoring)
        #expect(model.restoreFailed)

        await harness.api.set(meError: nil)
        await model.refreshAccount()
        #expect(model.state.isReady)
        #expect(!model.restoreFailed)
    }

    @Test func restoreWithRejectedTokenSignsOut() async {
        let harness = SessionHarness(token: "tok")
        await harness.api.set(meError: .unauthorized)
        let model = harness.model
        await model.refreshAccount()
        #expect(model.state == .signedOut)
        #expect(harness.tokens.token() == nil)
    }

    @Test func universalSignInLinkIsVerifiedOnce() async {
        let harness = SessionHarness()
        let model = harness.model
        let url = URL(string: "https://list.example.com/auth/link/link-1")!
        #expect(await model.handle(url: url))
        #expect(model.state == .needsHousehold(Account(user: user, household: nil)))
        // Delivered again (onOpenURL + onContinueUserActivity): no second verify.
        await model.handle(url: url)
        #expect(await harness.api.verifyLinkCalls == ["link-1"])
        #expect(model.errorMessage == nil)

        #expect(await model.handle(url: URL(string: "https://elsewhere.com/auth/link/x")!) == false)
    }

    @Test func expiredLinkShowsError() async {
        let harness = SessionHarness()
        let model = harness.model
        await model.handle(url: URL(string: "https://list.example.com/auth/link/used")!)
        #expect(model.state == .signedOut)
        #expect(model.errorMessage?.contains("expired or was already used") == true)
    }

    @Test func inviteLinkWhileSignedOutGoesWithAuthStart() async {
        let harness = SessionHarness()
        await harness.api.set(session: AuthSession(token: "t", user: FakeSessionAPI.user, household: FakeSessionAPI.home))
        await harness.api.set(account: Account(user: FakeSessionAPI.user, household: FakeSessionAPI.home))
        let model = harness.model
        await model.handle(url: URL(string: "https://list.example.com/invite/abcd1234")!)
        #expect(model.pendingInviteCode == "ABCD1234")

        await model.startLogin(email: "ana@example.com")
        #expect(await harness.api.startCalls.first?.invite == "ABCD1234")
        await model.verify(code: "123456")
        #expect(model.state.isReady)
        // The server applied the invite at login: nothing left to route.
        #expect(await harness.api.joinCalls.isEmpty)
        #expect(model.pendingInviteCode == nil)
        #expect(model.alertMessage == nil)
    }

    @Test func invalidInviteAtLoginSurfacesOnHouseholdScreen() async {
        let harness = SessionHarness()
        let model = harness.model
        await model.handle(url: URL(string: "https://list.example.com/invite/ZZZZ9999")!)
        await model.startLogin(email: "ana@example.com")
        await model.verify(code: "123456")
        #expect(model.state == .needsHousehold(Account(user: user, household: nil)))
        #expect(await harness.api.joinCalls == ["ZZZZ9999"])
        #expect(model.errorMessage == "Invalid or expired invite code")
        #expect(model.suggestedInviteCode == "ZZZZ9999")
        #expect(model.pendingInviteCode == nil)
    }

    @Test func inviteLinkWithoutHouseholdJoins() async {
        let harness = SessionHarness(token: "tok", cachedAccount: Account(user: FakeSessionAPI.user, household: nil))
        let model = harness.model
        await model.handle(url: URL(string: "https://list.example.com/invite/ABCD1234")!)
        #expect(model.state == .ready(Account(user: user, household: home)))
        #expect(model.alertMessage == nil)
    }

    @Test func inviteLinkInHouseholdShowsAlert() async {
        let account = Account(user: FakeSessionAPI.user, household: FakeSessionAPI.home)
        let harness = SessionHarness(token: "tok", cachedAccount: account)
        let model = harness.model
        await model.handle(url: URL(string: "https://list.example.com/invite/ABCD1234")!)
        #expect(await harness.api.joinCalls.isEmpty)
        #expect(model.alertMessage?.contains("already in “Home”") == true)
        #expect(model.state == .ready(account))
    }

    @Test func inviteLinkWhileRestoringWaitsForAccount() async {
        let harness = SessionHarness(token: "tok")
        let model = harness.model
        await harness.api.set(meError: .network(code: -1009, message: "offline"))
        await model.handle(url: URL(string: "https://list.example.com/invite/ABCD1234")!)
        await model.refreshAccount()
        #expect(model.pendingInviteCode == "ABCD1234")

        await harness.api.set(meError: nil)
        await model.refreshAccount()
        #expect(await harness.api.joinCalls == ["ABCD1234"])
        #expect(model.state.isReady)
    }

    @Test func sendAgainHasCooldownAndUsesTheSameSignIn() async {
        let harness = SessionHarness()
        let model = harness.model
        await model.startLogin(email: "ana@example.com")
        #expect(model.pendingLogin?.loginID == "L1")
        #expect(model.resendRemaining(at: harness.clock) == 30)
        #expect(model.resendRemaining(at: harness.clock.addingTimeInterval(12.5)) == 18)
        #expect(SessionModel.countdown(25) == "0:25")
        #expect(SessionModel.countdown(65) == "1:05")

        await model.resendEmail()
        #expect(await harness.api.resendCalls.isEmpty) // still cooling down

        harness.clock = harness.clock.addingTimeInterval(30)
        await model.resendEmail()
        #expect(await harness.api.resendCalls == ["L1"])
        #expect(await harness.api.startCalls.count == 1)
        #expect(model.pendingLogin?.loginID == "L1")
        #expect(model.pendingLogin?.sentAt == harness.clock)
        #expect(model.resendRemaining(at: harness.clock) == 30)
        #expect(model.noticeMessage == "We sent a new email. Only the code in the newest email works.")
        #expect(model.errorMessage == nil)

        // Typing a code clears the notice.
        await model.verify(code: "000000")
        #expect(model.noticeMessage == nil)
    }

    @Test func sendAgainRateLimitedFollowsServerRetryAfter() async {
        let harness = SessionHarness()
        let model = harness.model
        await model.startLogin(email: "ana@example.com")
        harness.clock = harness.clock.addingTimeInterval(30)

        await harness.api.set(resendError: .rateLimited(
            retryAfter: 1500, message: "Too many sign-in emails for this address. Try again in 25 minutes."
        ))
        await model.resendEmail()
        #expect(model.errorMessage == "Too many sign-in emails for this address. Try again in 25 minutes.")
        #expect(model.noticeMessage == nil)
        #expect(model.resendRemaining(at: harness.clock) == 1500)
        #expect(model.pendingLogin?.email == "ana@example.com") // still on the code screen

        // A 429 without retry_after keeps the current countdown.
        harness.clock = harness.clock.addingTimeInterval(1500)
        await harness.api.set(resendError: .rateLimited(retryAfter: nil, message: ""))
        await model.resendEmail()
        #expect(model.errorMessage == "Too many attempts. Wait a few minutes and try again.")
        #expect(model.resendRemaining(at: harness.clock) == 0)
    }

    @Test func sendAgainFailureKeepsCodeScreenAndAllowsRetry() async {
        let harness = SessionHarness()
        let model = harness.model
        await model.startLogin(email: "ana@example.com")
        harness.clock = harness.clock.addingTimeInterval(31)

        await harness.api.set(resendError: .server(status: 503, message: "Couldn't send the email. Try again in a moment."))
        await model.resendEmail()
        #expect(model.errorMessage == "Couldn't send the email. Try again in a moment.")
        #expect(model.pendingLogin?.loginID == "L1")
        #expect(model.resendRemaining(at: harness.clock) == 0) // nothing was sent: no new cooldown

        await harness.api.set(resendError: nil)
        await model.resendEmail()
        #expect(model.errorMessage == nil)
        #expect(await harness.api.resendCalls == ["L1", "L1"])
    }

    @Test func sendAgainForEndedSignInStartsANewOne() async {
        let harness = SessionHarness()
        let model = harness.model
        await model.startLogin(email: "ana@example.com")
        harness.clock = harness.clock.addingTimeInterval(31)

        await harness.api.set(resendError: .server(status: 410, message: "This sign-in has ended."))
        await model.resendEmail()
        #expect(await harness.api.startCalls.map(\.email) == ["ana@example.com", "ana@example.com"])
        #expect(model.pendingLogin?.loginID == "L2")
        #expect(model.resendRemaining(at: harness.clock) == 30)
        #expect(model.noticeMessage == SessionModel.resentNotice)
        #expect(model.errorMessage == nil)

        // A server without `auth/resend` (404) also falls back to a new start.
        harness.clock = harness.clock.addingTimeInterval(31)
        await harness.api.set(resendError: .server(status: 404, message: "Not Found"))
        await model.resendEmail()
        #expect(await harness.api.startCalls.count == 3)
        #expect(model.pendingLogin?.loginID == "L3")
        #expect(model.errorMessage == nil)
    }

    @Test func startErrorsAreExplained() async {
        let harness = SessionHarness()
        let model = harness.model
        await model.startLogin(email: "not-an-email")
        #expect(await harness.api.startCalls.isEmpty)
        #expect(model.errorMessage == "Enter a valid email address.")

        await harness.api.set(startError: .rateLimited(
            retryAfter: 3000, message: "Too many sign-in emails for this address. Try again in 50 minutes."
        ))
        await model.startLogin(email: "ana@example.com")
        #expect(model.pendingLogin == nil)
        #expect(model.errorMessage == "Too many sign-in emails for this address. Try again in 50 minutes.")

        await harness.api.set(startError: .network(code: -1004, message: "Could not connect"))
        await model.startLogin(email: "ana@example.com")
        #expect(model.errorMessage == "Can't reach the server. Check your connection and try again.")

        await harness.api.set(startError: .server(status: 503, message: "Couldn't send the email. Try again in a moment."))
        await model.startLogin(email: "ana@example.com")
        #expect(model.pendingLogin == nil)
        #expect(model.errorMessage == "Couldn't send the email. Try again in a moment.")
    }

    @Test func tooManyWrongCodesShowsServerText() async {
        let harness = SessionHarness()
        let model = harness.model
        await model.startLogin(email: "ana@example.com")
        let message = "Too many wrong codes. Use the link in the email, or try again tomorrow."
        #expect(SessionModel.message(for: APIError.rateLimited(retryAfter: nil, message: message), during: .verifyCode) == message)
    }
}

struct AppLinkTests {
    let hosts: Set<String> = ["list.example.com", "localhost"]

    @Test func parsesSignInAndInviteLinks() {
        #expect(AppLink.parse(URL(string: "https://list.example.com/auth/link/abc_DEF-123")!, hosts: hosts)
            == .signIn(linkToken: "abc_DEF-123"))
        #expect(AppLink.parse(URL(string: "https://LIST.example.com/invite/ab12cd34")!, hosts: hosts) == .invite(code: "AB12CD34"))
        #expect(AppLink.parse(URL(string: "https://list.example.com/invite/AB12CD34/")!, hosts: hosts) == .invite(code: "AB12CD34"))
        #expect(AppLink.parse(URL(string: "http://localhost:8000/invite/AB12CD34")!, hosts: hosts) == .invite(code: "AB12CD34"))
    }

    @Test func rejectsOtherLinks() {
        #expect(AppLink.parse(URL(string: "https://evil.com/auth/link/abc")!, hosts: hosts) == nil)
        #expect(AppLink.parse(URL(string: "https://list.example.com/oauth/link/abc")!, hosts: hosts) == nil)
        #expect(AppLink.parse(URL(string: "https://list.example.com/auth/link")!, hosts: hosts) == nil)
        #expect(AppLink.parse(URL(string: "https://list.example.com/invite/---")!, hosts: hosts) == nil)
        #expect(AppLink.parse(URL(string: "ftp://list.example.com/invite/AB12CD34")!, hosts: hosts) == nil)
    }

    @Test func normalizesInviteCodes() {
        #expect(InviteCode.normalize("ab12-cd34") == "AB12CD34")
        #expect(InviteCode.normalize("ab12cd34ef") == "AB12CD34")
        #expect(InviteCode.normalize("äb1") == "B1")
        #expect(InviteCode.isComplete("ab12 cd34"))
        #expect(!InviteCode.isComplete("AB12"))
    }
}

struct ListStoreResetTests {
    @Test func resetForgetsSnapshotPendingOpsAndSeqGuard() async throws {
        let directory = makeTempDirectory()
        let api = FakeAPI(list: .sample(seq: 50, items: [ListItem(id: "i1", text: "Milk", position: 1)]))
        let store = ListStore(directory: directory, api: api)
        try await store.refresh()
        await store.apply(.itemCreate(id: "i2", text: "Eggs", note: nil, groupID: nil, position: 2))
        #expect(await store.state.pendingCount == 1)

        await store.reset()
        #expect(await store.state == ListStoreState(list: .empty, pendingCount: 0))
        #expect(!FileManager.default.fileExists(atPath: directory.appendingPathComponent("snapshot.json").path))
        #expect(!FileManager.default.fileExists(atPath: directory.appendingPathComponent("pending-ops.json").path))

        // A new household starts at a lower seq; the old seq must not make its snapshot look stale.
        await api.setServerList(.sample(seq: 3, items: [ListItem(id: "x", text: "Bread", position: 1)]))
        #expect(try await store.refresh())
        #expect(await store.state.list.items.map(\.id) == ["x"])

        let reloaded = ListStore(directory: directory, api: api)
        #expect(await reloaded.state.list.seq == 3)
    }

    @Test func refreshInFlightDuringResetIsDiscarded() async throws {
        let directory = makeTempDirectory()
        let api = FakeAPI(list: .sample(seq: 9, items: [ListItem(id: "old", text: "Old household", position: 1)]))
        let store = ListStore(directory: directory, api: api)
        await api.setHoldFetches(true)
        let refresh = Task { try await store.refresh() }
        while await api.waitingFetches == 0 { await Task.yield() }

        await store.reset()
        await api.setHoldFetches(false)
        #expect(try await refresh.value == false)
        #expect(await store.state == ListStoreState(list: .empty, pendingCount: 0))
        #expect(!FileManager.default.fileExists(atPath: directory.appendingPathComponent("snapshot.json").path))
    }
}
