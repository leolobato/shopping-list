import Foundation
import os

/// Where the app is in sign-in and onboarding.
enum SessionState: Equatable, Sendable {
    /// A token is stored but no account is cached yet: `/api/me` decides (first launch after an update, or a cleared cache).
    case restoring
    case signedOut
    /// Signed in, but the account has no household yet (create one or join with an invite).
    case needsHousehold(Account)
    case ready(Account)

    var account: Account? {
        switch self {
        case .needsHousehold(let account), .ready(let account): account
        case .restoring, .signedOut: nil
        }
    }

    var isReady: Bool {
        if case .ready = self { return true }
        return false
    }
}

/// An email sign-in waiting for the 6-digit code, or for its link to be opened on this device (a Universal Link).
struct PendingLogin: Equatable, Sendable {
    var email: String
    /// The server's id for this sign-in (`auth/start`), used by "Send Again" (`auth/resend`).
    var loginID: String
    /// When the last email was sent.
    var sentAt: Date
    /// "Send Again" is offered from then on: 30 s after the last email, or later when the server says so (429).
    var resendAvailableAt: Date
}

/// Sign-in and onboarding state (D12/D13). Restores from the token store plus a cached `/api/me` at launch, so an offline
/// launch goes straight to the list; signs out (clearing token, cached account and local list data) on a 401 from any
/// authorized request.
@MainActor
final class SessionModel: ObservableObject {
    static let resendCooldown: TimeInterval = 30
    static let accountDefaultsKey = "session.account"

    @Published private(set) var state: SessionState
    @Published private(set) var pendingLogin: PendingLogin?
    /// Invite code from a `/invite/<code>` link, kept until it can be used (sent with `auth/start`, or joined once
    /// signed in without a household).
    @Published private(set) var pendingInviteCode: String?
    /// An invite code that could not be used; the household screen pre-fills its field with it.
    @Published private(set) var suggestedInviteCode: String?
    @Published private(set) var isWorking = false
    /// Inline error for the current screen.
    @Published var errorMessage: String?
    /// Inline confirmation for the current screen (e.g. "We sent a new email").
    @Published private(set) var noticeMessage: String?
    /// Modal message (e.g. an invite link opened while already in a household).
    @Published var alertMessage: String?
    /// `.restoring` could not reach the server; the view offers a retry.
    @Published private(set) var restoreFailed = false

    private let api: any SessionAPI
    private let tokens: any TokenStoring
    private let defaults: UserDefaults
    private let notificationCenter: NotificationCenter
    private let linkHosts: Set<String>
    private let now: @Sendable () -> Date
    private let clearLocalData: @MainActor () async -> Void
    private let logger = Logger(subsystem: Bundle.main.bundleIdentifier ?? "ShoppingList", category: "Session")

    nonisolated(unsafe) private var unauthorizedObserver: (any NSObjectProtocol)?
    /// Link tokens already sent to `auth/verify` (they are single-use; a link can arrive through both URL callbacks).
    private var usedLinkTokens: Set<String> = []
    /// True while a finished login stores its token and loads the account (a code and a link can race).
    private var isCompletingLogin = false

    init(
        api: any SessionAPI,
        tokens: any TokenStoring,
        defaults: UserDefaults = .standard,
        notificationCenter: NotificationCenter = .default,
        linkHosts: Set<String> = AppLink.acceptedHosts,
        now: @escaping @Sendable () -> Date = { Date() },
        clearLocalData: @escaping @MainActor () async -> Void = {}
    ) {
        self.api = api
        self.tokens = tokens
        self.defaults = defaults
        self.notificationCenter = notificationCenter
        self.linkHosts = linkHosts
        self.now = now
        self.clearLocalData = clearLocalData

        if tokens.token()?.isEmpty == false {
            if let account = Self.loadCachedAccount(defaults) {
                state = account.household == nil ? .needsHousehold(account) : .ready(account)
            } else {
                state = .restoring
            }
        } else {
            defaults.removeObject(forKey: Self.accountDefaultsKey)
            state = .signedOut
        }

        unauthorizedObserver = notificationCenter.addObserver(forName: .apiUnauthorized, object: nil, queue: nil) {
            [weak self] _ in
            Task { @MainActor in await self?.handleUnauthorized() }
        }
    }

    deinit {
        if let unauthorizedObserver { notificationCenter.removeObserver(unauthorizedObserver) }
    }

    var account: Account? { state.account }

    // MARK: Launch / foreground

    /// Loads `/api/me` when a token is stored. Offline keeps the cached state; only a 401 signs out.
    func refreshAccount() async {
        guard tokens.token()?.isEmpty == false else {
            if state != .signedOut { await endSession() }
            return
        }
        restoreFailed = false
        do {
            let account = try await api.me()
            guard tokens.token()?.isEmpty == false else { return } // signed out meanwhile
            await apply(account)
        } catch APIError.unauthorized {
            await handleUnauthorized()
        } catch {
            logger.debug("Account refresh failed: \(String(describing: error))")
            if state == .restoring { restoreFailed = true }
        }
        await routePendingInvite()
    }

    // MARK: Email sign-in

    func startLogin(email rawEmail: String) async {
        let email = rawEmail.trimmingCharacters(in: .whitespacesAndNewlines)
        guard Self.isPlausibleEmail(email) else {
            errorMessage = "Enter a valid email address."
            return
        }
        await sendLoginEmail(to: email)
    }

    /// "Send Again": a new email (new code and link) for this sign-in once the cooldown is over. The server retires the
    /// earlier emails, so only the newest code works. A sign-in the server no longer knows starts over with the same
    /// email; a 429 moves the countdown to the server's `retry_after`.
    func resendEmail() async {
        guard let login = pendingLogin, resendRemaining(at: now()) == 0, !isWorking else { return }
        isWorking = true
        defer { isWorking = false }
        errorMessage = nil
        noticeMessage = nil
        do {
            _ = try await api.resendLogin(loginID: login.loginID)
            let sentAt = now()
            pendingLogin?.sentAt = sentAt
            pendingLogin?.resendAvailableAt = sentAt.addingTimeInterval(Self.resendCooldown)
            noticeMessage = Self.resentNotice
        } catch APIError.server(let status, _) where [404, 405, 410].contains(status) {
            // The sign-in ended on the server (expired and purged, or finished elsewhere), or the server predates
            // `auth/resend`: start a new one for the same email.
            await startPendingLogin(email: login.email, notice: Self.resentNotice)
        } catch {
            guard pendingLogin?.loginID == login.loginID else { return }
            if case .rateLimited(let retryAfter?, _) = error as? APIError {
                pendingLogin?.resendAvailableAt = now().addingTimeInterval(TimeInterval(retryAfter))
            }
            errorMessage = Self.message(for: error, during: .resend)
        }
    }

    /// Whole seconds until "Send Again" is available again.
    func resendRemaining(at date: Date) -> Int {
        guard let availableAt = pendingLogin?.resendAvailableAt else { return 0 }
        return max(0, Int(availableAt.timeIntervalSince(date).rounded(.up)))
    }

    /// "0:25" for the "Send again in …" countdown.
    static func countdown(_ seconds: Int) -> String {
        String(format: "%d:%02d", seconds / 60, seconds % 60)
    }

    static let resentNotice = "We sent a new email. Only the code in the newest email works."

    /// Back to the email screen.
    func cancelLogin() {
        pendingLogin = nil
        errorMessage = nil
        noticeMessage = nil
    }

    func verify(code rawCode: String) async {
        guard let pendingLogin, state == .signedOut, !isWorking else { return }
        let code = rawCode.filter(\.isNumber)
        guard code.count == 6 else {
            errorMessage = "Enter the 6-digit code from the email."
            return
        }
        isWorking = true
        defer { isWorking = false }
        errorMessage = nil
        noticeMessage = nil
        do {
            let session = try await api.verify(email: pendingLogin.email, code: code)
            await completeLogin(session)
        } catch {
            guard state == .signedOut else { return } // the link got there first
            errorMessage = Self.message(for: error, during: .verifyCode)
        }
    }

    /// `auth/verify {link_token}` from a Universal Link. Ignored once signed in, and for a token already used.
    func verify(linkToken: String) async {
        guard state == .signedOut, !isCompletingLogin, !usedLinkTokens.contains(linkToken) else { return }
        usedLinkTokens.insert(linkToken)
        isWorking = true
        defer { isWorking = false }
        errorMessage = nil
        do {
            let session = try await api.verify(linkToken: linkToken)
            await completeLogin(session)
        } catch {
            guard state == .signedOut else { return }
            errorMessage = Self.message(for: error, during: .verifyLink)
        }
    }

    // MARK: Household onboarding

    func createHousehold(name rawName: String) async {
        guard case .needsHousehold(var account) = state, !isWorking else { return }
        let name = rawName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else {
            errorMessage = "Enter a name for the household."
            return
        }
        isWorking = true
        defer { isWorking = false }
        errorMessage = nil
        do {
            account.household = try await api.createHousehold(name: name)
            await apply(account)
        } catch {
            errorMessage = Self.message(for: error, during: .household)
        }
    }

    func join(inviteCode raw: String) async {
        guard !isWorking else { return }
        await performJoin(raw)
    }

    /// `join` without the busy check, for the invite routed at the end of a sign-in (which is itself "working").
    private func performJoin(_ raw: String) async {
        guard case .needsHousehold(var account) = state else { return }
        let code = InviteCode.normalize(raw)
        guard code.count == InviteCode.length else {
            errorMessage = "Invite codes have \(InviteCode.length) letters and digits."
            return
        }
        isWorking = true
        defer { isWorking = false }
        errorMessage = nil
        do {
            account.household = try await api.joinHousehold(inviteCode: code)
            suggestedInviteCode = nil
            await apply(account)
        } catch {
            suggestedInviteCode = code
            errorMessage = Self.message(for: error, during: .household)
        }
    }

    // MARK: Settings

    /// Settings changed the account on the server (renamed the user or the household): cache it and update the state.
    /// Ignored when signed out meanwhile.
    func accountDidChange(_ account: Account) async {
        guard state.account?.user.id == account.user.id, tokens.token()?.isEmpty == false else { return }
        await apply(account)
    }

    /// The household was left (`POST /api/household/leave` succeeded): goes to `needsHousehold` right away, which clears
    /// the local list data, then refreshes the account (best effort).
    func didLeaveHousehold() async {
        guard var account = state.account, account.household != nil else { return }
        account.household = nil
        await apply(account)
        await refreshAccount()
    }

    // MARK: Universal Links

    /// Routes `/auth/link/<token>` and `/invite/<code>` links. Returns whether the URL was one of ours.
    @discardableResult
    func handle(url: URL) async -> Bool {
        guard let link = AppLink.parse(url, hosts: linkHosts) else { return false }
        switch link {
        case .signIn(let token):
            await verify(linkToken: token)
        case .invite(let code):
            pendingInviteCode = code
            await routePendingInvite()
        }
        return true
    }

    /// Uses the pending invite when the state allows: join when signed in without a household, alert when already in
    /// one. Signed out (or still restoring) it waits; `startLogin` sends it with `auth/start`.
    private func routePendingInvite() async {
        guard let code = pendingInviteCode else { return }
        switch state {
        case .needsHousehold:
            pendingInviteCode = nil
            suggestedInviteCode = code
            await performJoin(code)
        case .ready(let account):
            pendingInviteCode = nil
            let name = account.household?.name ?? "a household"
            alertMessage = "You're already in “\(name)”. Leave it in Settings before joining another household."
        case .signedOut, .restoring:
            break
        }
    }

    // MARK: Sign-out

    /// User-initiated sign-out: forgets everything locally at once, then revokes the session on the server (best effort).
    func signOut() async {
        let token = tokens.token()
        await endSession()
        if let token, !token.isEmpty {
            let api = api
            Task { try? await api.logout(token: token) }
        }
    }

    /// A request returned 401: the token is dead, so sign out without calling `logout`.
    func handleUnauthorized() async {
        guard state != .signedOut || tokens.token() != nil else { return }
        logger.info("Session rejected by the server; signing out")
        await endSession()
        errorMessage = "You were signed out. Sign in again to continue."
    }

    /// Clears token, cached account and pending sign-in, then the local list data (snapshot + pending ops). Idempotent.
    private func endSession() async {
        tokens.clear()
        defaults.removeObject(forKey: Self.accountDefaultsKey)
        let hadSession = state != .signedOut
        state = .signedOut
        pendingLogin = nil
        restoreFailed = false
        errorMessage = nil
        noticeMessage = nil
        suggestedInviteCode = nil
        if hadSession { await clearLocalData() }
    }

    // MARK: Helpers

    private func sendLoginEmail(to email: String) async {
        guard !isWorking else { return }
        isWorking = true
        defer { isWorking = false }
        await startPendingLogin(email: email, notice: nil)
    }

    /// `auth/start`: on success the code screen shows (with `notice`); on failure the current screen shows the error.
    private func startPendingLogin(email: String, notice: String?) async {
        errorMessage = nil
        noticeMessage = nil
        do {
            let response = try await api.startLogin(email: email, inviteCode: pendingInviteCode)
            let sentAt = now()
            pendingLogin = PendingLogin(
                email: email,
                loginID: response.loginID,
                sentAt: sentAt,
                resendAvailableAt: sentAt.addingTimeInterval(Self.resendCooldown)
            )
            noticeMessage = notice
        } catch {
            if case .rateLimited(let retryAfter?, _) = error as? APIError, pendingLogin?.email == email {
                pendingLogin?.resendAvailableAt = now().addingTimeInterval(TimeInterval(retryAfter))
            }
            errorMessage = Self.message(for: error, during: pendingLogin == nil ? .start : .resend)
        }
    }

    /// Stores the token, then loads `/api/me` (the login response lacks `can_create_household`); offline falls back to
    /// the login response.
    private func completeLogin(_ session: AuthSession) async {
        guard state == .signedOut, !isCompletingLogin else { return }
        isCompletingLogin = true
        defer { isCompletingLogin = false }
        do {
            try tokens.save(session.token)
        } catch {
            logger.error("Could not store the session token: \(String(describing: error))")
            errorMessage = "Couldn't save your sign-in on this device. Try again."
            return
        }
        pendingLogin = nil
        errorMessage = nil
        noticeMessage = nil
        var account = Account(user: session.user, household: session.household, canCreateHousehold: false)
        do {
            account = try await api.me()
        } catch {
            logger.debug("Loading the account after sign-in failed: \(String(describing: error))")
        }
        guard tokens.token() == session.token else { return } // signed out meanwhile
        // A pending invite went out with `auth/start`; if the login came back with a household the server applied it
        // (or the account already had one). Without a household, routing it calls `join` so its error shows.
        if account.household != nil { pendingInviteCode = nil }
        await apply(account)
        await routePendingInvite()
    }

    /// Caches the account and moves to `needsHousehold` / `ready`. Losing or changing the household clears the local list.
    private func apply(_ account: Account) async {
        let previousHouseholdID = state.isReady ? state.account?.household?.id : nil
        Self.saveCachedAccount(account, defaults)
        restoreFailed = false
        state = account.household == nil ? .needsHousehold(account) : .ready(account)
        if let previousHouseholdID, previousHouseholdID != account.household?.id {
            await clearLocalData()
        }
    }

    private static func loadCachedAccount(_ defaults: UserDefaults) -> Account? {
        guard let data = defaults.data(forKey: accountDefaultsKey) else { return nil }
        return try? JSONCoding.makeDecoder().decode(Account.self, from: data)
    }

    private static func saveCachedAccount(_ account: Account, _ defaults: UserDefaults) {
        guard let data = try? JSONCoding.makeEncoder().encode(account) else { return }
        defaults.set(data, forKey: accountDefaultsKey)
    }

    static func isPlausibleEmail(_ email: String) -> Bool {
        let parts = email.split(separator: "@", omittingEmptySubsequences: false)
        return parts.count == 2 && !parts[0].isEmpty && parts[1].contains(".") && !email.contains(" ")
            && !parts[1].hasPrefix(".") && !parts[1].hasSuffix(".")
    }

    enum Action { case start, resend, verifyCode, verifyLink, household }

    /// User-facing text for a failed call.
    static func message(for error: Error, during action: Action) -> String {
        guard let error = error as? APIError else {
            return "Something went wrong. Try again."
        }
        switch error {
        case .network:
            return "Can't reach the server. Check your connection and try again."
        case .rateLimited(_, let message):
            // The server's text says why and how long to wait ("Wait 25 seconds before sending another email.").
            return message.isEmpty ? "Too many attempts. Wait a few minutes and try again." : message
        case .server(400, let message):
            switch action {
            case .verifyCode: return "That code is wrong or has expired. Check the newest email, or send it again."
            case .verifyLink: return "This sign-in link has expired or was already used. Enter your email to get a new one."
            case .start, .resend, .household: return message
            }
        case .server(let status, _) where (status == 502 || status == 503) && (action == .start || action == .resend):
            return "Couldn't send the email. Try again in a moment."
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
