import Foundation

enum APIError: Error, Sendable, Equatable {
    /// No token stored.
    case notSignedIn
    /// HTTP 401: the token was revoked or expired. Posts `Notification.Name.apiUnauthorized`.
    case unauthorized
    /// Transport failure (offline, timeout, TLS…). `code` is the `URLError.Code` raw value.
    case network(code: Int, message: String)
    /// HTTP 429, with the server's message and how long to wait (`retry_after` in the body, or `Retry-After`).
    case rateLimited(retryAfter: Int?, message: String)
    /// Any other non-2xx response, with the server's `detail` / `error` message when present.
    case server(status: Int, message: String)
    case decoding(String)

    /// Worth retrying later without changing the request (offline, timeouts, 5xx, 429).
    var isTransient: Bool {
        switch self {
        case .network, .rateLimited: true
        case .server(let status, _): status >= 500 || status == 429 || status == 408
        case .notSignedIn, .unauthorized, .decoding: false
        }
    }
}

extension Notification.Name {
    /// Posted (on any thread) when a request returns 401; the session layer signs the user out.
    static let apiUnauthorized = Notification.Name("ShoppingList.apiUnauthorized")
}

/// The calls the sync engine needs; `APIClient` implements them, tests use a fake.
protocol ListSyncAPI: Sendable {
    func fetchList() async throws -> ListSnapshot
    func sendOps(_ ops: [PendingOp]) async throws -> OpsResponse
    /// Posts a Share Extension outbox file (a JSON body for `recipes/import`) as-is.
    func importRecipe(rawJSON: Data) async throws -> RecipeImportResponse
    /// Posts a raw Share Extension outbox entry to `recipes/import` as multipart (`text`, `url`, repeated `file`, `op_id`,
    /// `group_id`).
    func importRecipe(parts: [MultipartPart]) async throws -> RecipeImportResponse
}

extension ListSyncAPI {
    /// Fallback for conformers without multipart support (previews): the server's JSON body, which carries one file only.
    func importRecipe(parts: [MultipartPart]) async throws -> RecipeImportResponse {
        var body: [String: String] = [:]
        for part in parts {
            switch part.name {
            case "file" where body["file_b64"] == nil:
                body["file_b64"] = part.data.base64EncodedString()
                body["file_name"] = part.fileName
            case "file":
                continue
            default:
                body[part.name] = String(decoding: part.data, as: UTF8.self)
            }
        }
        return try await importRecipe(rawJSON: JSONSerialization.data(withJSONObject: body))
    }
}

/// The calls the session layer needs (sign-in, account, household onboarding); `APIClient` implements them, tests use a fake.
protocol SessionAPI: Sendable {
    func startLogin(email: String, inviteCode: String?) async throws -> AuthStartResponse
    /// "Send again" for the sign-in `loginID` (from `startLogin`): a fresh code and link; its earlier emails stop working.
    /// 429 (`APIError.rateLimited`) within 30 s of the last email, 410 once the sign-in is finished or unknown.
    func resendLogin(loginID: String) async throws -> AuthStartResponse
    func verify(email: String, code: String) async throws -> AuthSession
    func verify(linkToken: String) async throws -> AuthSession
    /// Revokes the session `token` (best effort; the caller has already forgotten it locally).
    func logout(token: String) async throws
    func me() async throws -> Account
    func createHousehold(name: String) async throws -> HouseholdSummary
    func joinHousehold(inviteCode: String) async throws -> HouseholdSummary
}

/// `GET` / `PATCH /api/me` (`MeOut`): the user's fields flat at the top level, plus `household` (summary or null) and
/// `can_create_household`. Also cached on device so launch doesn't wait for the network.
struct Account: Codable, Sendable, Hashable {
    var user: User
    var household: HouseholdSummary?
    /// Admin email or `SIGNUP_MODE=open`: the "Create household" option is offered.
    var canCreateHousehold: Bool

    private enum CodingKeys: String, CodingKey {
        case id, email, name, household
        case canCreateHousehold = "can_create_household"
    }

    init(user: User, household: HouseholdSummary?, canCreateHousehold: Bool = false) {
        self.user = user
        self.household = household
        self.canCreateHousehold = canCreateHousehold
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        user = User(
            id: try c.decode(String.self, forKey: .id),
            email: try c.decode(String.self, forKey: .email),
            name: try c.decode(String.self, forKey: .name)
        )
        household = try c.decodeIfPresent(HouseholdSummary.self, forKey: .household)
        canCreateHousehold = try c.decode(Bool.self, forKey: .canCreateHousehold)
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(user.id, forKey: .id)
        try c.encode(user.email, forKey: .email)
        try c.encode(user.name, forKey: .name)
        try c.encode(household, forKey: .household)
        try c.encode(canCreateHousehold, forKey: .canCreateHousehold)
    }
}

/// One part of a `multipart/form-data` recipe upload (`text`, `url` or `file`, repeatable).
struct MultipartPart: Sendable, Hashable {
    var name: String
    var fileName: String?
    var contentType: String?
    var data: Data

    static func text(_ value: String) -> MultipartPart { .init(name: "text", data: Data(value.utf8)) }
    static func url(_ value: String) -> MultipartPart { .init(name: "url", data: Data(value.utf8)) }
    static func file(_ data: Data, fileName: String, contentType: String = "application/octet-stream") -> MultipartPart {
        .init(name: "file", fileName: fileName, contentType: contentType, data: data)
    }
    /// A plain form field (e.g. `op_id`, `group_id` on a raw import).
    static func field(_ name: String, _ value: String) -> MultipartPart { .init(name: name, data: Data(value.utf8)) }
}

/// HTTP client for every endpoint of the server's API surface. Bearer token from `TokenStoring`.
actor APIClient: ListSyncAPI, SessionAPI {
    private let baseURL: URL
    private let session: URLSession
    private let tokens: any TokenStoring
    private let decoder = JSONCoding.makeDecoder()
    private let encoder = JSONCoding.makeEncoder()

    init(baseURL: URL = AppConfig.baseURL, session: URLSession = .shared, tokens: any TokenStoring = TokenStore.shared) {
        self.baseURL = baseURL
        self.session = session
        self.tokens = tokens
    }

    // MARK: Auth

    func startLogin(email: String, inviteCode: String? = nil) async throws -> AuthStartResponse {
        struct Body: Encodable {
            let email: String
            let inviteCode: String?
            enum CodingKeys: String, CodingKey { case email, inviteCode = "invite_code" }
        }
        return try await send("POST", "api/auth/start", body: Body(email: email, inviteCode: inviteCode), authorized: false)
    }

    func resendLogin(loginID: String) async throws -> AuthStartResponse {
        struct Body: Encodable {
            let loginID: String
            enum CodingKeys: String, CodingKey { case loginID = "login_id" }
        }
        return try await send("POST", "api/auth/resend", body: Body(loginID: loginID), authorized: false)
    }

    func verify(email: String, code: String) async throws -> AuthSession {
        struct Body: Encodable { let email: String; let code: String }
        return try await send("POST", "api/auth/verify", body: Body(email: email, code: code), authorized: false)
    }

    func verify(linkToken: String) async throws -> AuthSession {
        struct Body: Encodable {
            let linkToken: String
            enum CodingKeys: String, CodingKey { case linkToken = "link_token" }
        }
        return try await send("POST", "api/auth/verify", body: Body(linkToken: linkToken), authorized: false)
    }

    /// `POST /api/auth/logout` (204). Pass `token` to revoke a session the token store no longer holds (sign-out clears
    /// it first).
    func logout(token: String) async throws {
        var request = try makeRequest("POST", "api/auth/logout", authorized: false)
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        _ = try await perform(request)
    }

    // MARK: Account

    func me() async throws -> Account {
        try await send("GET", "api/me")
    }

    func updateMe(name: String) async throws -> Account {
        struct Body: Encodable { let name: String }
        return try await send("PATCH", "api/me", body: Body(name: name))
    }

    // MARK: Household

    /// `POST /api/households` (201). 403 unless the account may create one (`Account.canCreateHousehold`); 409 if it
    /// already has a household.
    func createHousehold(name: String) async throws -> HouseholdSummary {
        struct Body: Encodable { let name: String }
        return try await send("POST", "api/households", body: Body(name: name))
    }

    /// `POST /api/households/join`. 400 for an invalid / expired code; 409 when already in another household.
    func joinHousehold(inviteCode: String) async throws -> HouseholdSummary {
        struct Body: Encodable {
            let inviteCode: String
            enum CodingKeys: String, CodingKey { case inviteCode = "invite_code" }
        }
        return try await send("POST", "api/households/join", body: Body(inviteCode: inviteCode))
    }

    func household() async throws -> Household {
        try await send("GET", "api/household")
    }

    func updateHousehold(name: String? = nil, staples: [String]? = nil, llmCleanup: Bool? = nil) async throws -> Household {
        struct Body: Encodable {
            let name: String?
            let staples: [String]?
            let llmCleanup: Bool?
            enum CodingKeys: String, CodingKey { case name, staples, llmCleanup = "llm_cleanup" }
        }
        return try await send("PATCH", "api/household", body: Body(name: name, staples: staples, llmCleanup: llmCleanup))
    }

    func invites() async throws -> [Invite] {
        try await send("GET", "api/household/invites")
    }

    /// `POST /api/household/invites` (201).
    func createInvite() async throws -> Invite {
        try await send("POST", "api/household/invites")
    }

    func revokeInvite(code: String) async throws {
        try await sendNoContent("DELETE", "api/household/invites/\(Self.escape(code))")
    }

    func removeMember(userID: String) async throws {
        try await sendNoContent("DELETE", "api/household/members/\(Self.escape(userID))")
    }

    func leaveHousehold() async throws {
        try await sendNoContent("POST", "api/household/leave")
    }

    // MARK: Tokens & connections

    func accessTokens() async throws -> [AccessToken] {
        try await send("GET", "api/tokens")
    }

    /// `POST /api/tokens` (201). The returned token's `token` field holds the plaintext, shown once.
    func createAccessToken(name: String) async throws -> AccessToken {
        struct Body: Encodable { let name: String }
        return try await send("POST", "api/tokens", body: Body(name: name))
    }

    func deleteAccessToken(id: String) async throws {
        try await sendNoContent("DELETE", "api/tokens/\(Self.escape(id))")
    }

    func connections() async throws -> [Connection] {
        try await send("GET", "api/connections")
    }

    func deleteConnection(id: String) async throws {
        try await sendNoContent("DELETE", "api/connections/\(Self.escape(id))")
    }

    // MARK: App sessions

    /// `POST /api/sessions/revoke-others`: signs out every other app session of the user, keeping this one. Returns how
    /// many were revoked. 403 for a personal access token.
    func revokeOtherSessions() async throws -> Int {
        struct Response: Decodable { let revoked: Int }
        let response: Response = try await send("POST", "api/sessions/revoke-others")
        return response.revoked
    }

    // MARK: List

    func fetchList() async throws -> ListSnapshot {
        try await send("GET", "api/list")
    }

    func sendOps(_ ops: [PendingOp]) async throws -> OpsResponse {
        try await send("POST", "api/ops", body: OpsRequest(ops: ops))
    }

    /// Authorized request for `GET /api/events` (SSE), for `EventStream`.
    func eventsRequest() throws -> URLRequest {
        var request = try makeRequest("GET", "api/events", authorized: true)
        request.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        request.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        request.timeoutInterval = 60 * 60 * 24
        return request
    }

    // MARK: Recipes

    func parseRecipe(_ input: RecipeInput) async throws -> RecipePreview {
        try await send("POST", "api/recipes/parse", body: input)
    }

    func parseRecipe(parts: [MultipartPart]) async throws -> RecipePreview {
        try await sendMultipart("api/recipes/parse", parts: parts)
    }

    /// Raw import as multipart: the server parses and skips staples. Idempotent when `op_id` / `group_id` fields are sent.
    func importRecipe(parts: [MultipartPart]) async throws -> RecipeImportResponse {
        try await sendMultipart("api/recipes/import", parts: parts)
    }

    /// Server parses the raw inputs and skips staples.
    func importRecipe(_ input: RecipeInput) async throws -> RecipeImportResponse {
        try await send("POST", "api/recipes/import", body: input)
    }

    /// Imports an edited preview. Idempotent on `op_id`.
    func importRecipe(_ request: RecipeImportRequest) async throws -> RecipeImportResponse {
        try await send("POST", "api/recipes/import", body: request)
    }

    func importRecipe(rawJSON: Data) async throws -> RecipeImportResponse {
        var request = try makeRequest("POST", "api/recipes/import", authorized: true)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = rawJSON
        return try await decode(perform(request))
    }

    // MARK: Plumbing

    private func makeRequest(_ method: String, _ path: String, authorized: Bool) throws -> URLRequest {
        var request = URLRequest(url: baseURL.appendingPathComponent(path))
        request.httpMethod = method
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if authorized {
            guard let token = tokens.token(), !token.isEmpty else { throw APIError.notSignedIn }
            request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        return request
    }

    private func send<Response: Decodable>(
        _ method: String, _ path: String, body: some Encodable, authorized: Bool = true
    ) async throws -> Response {
        var request = try makeRequest(method, path, authorized: authorized)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(body)
        return try await decode(perform(request))
    }

    private func send<Response: Decodable>(_ method: String, _ path: String) async throws -> Response {
        try await decode(perform(makeRequest(method, path, authorized: true)))
    }

    private func sendMultipart<Response: Decodable>(_ path: String, parts: [MultipartPart]) async throws -> Response {
        var request = try makeRequest("POST", path, authorized: true)
        let boundary = "Boundary-\(UUID().uuidString)"
        request.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        request.httpBody = Self.multipartBody(parts, boundary: boundary)
        return try await decode(perform(request))
    }

    private func sendNoContent(_ method: String, _ path: String) async throws {
        _ = try await perform(try makeRequest(method, path, authorized: true))
    }

    private func decode<Response: Decodable>(_ data: Data) throws -> Response {
        do {
            return try decoder.decode(Response.self, from: data)
        } catch {
            throw APIError.decoding(String(describing: error))
        }
    }

    private func perform(_ request: URLRequest) async throws -> Data {
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch let error as URLError {
            if error.code == .cancelled { throw CancellationError() }
            throw APIError.network(code: error.code.rawValue, message: error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else { return data }
        switch http.statusCode {
        case 200..<300:
            return data
        case 401:
            // Only a rejected token means "signed out". (Unauthenticated auth calls never get 401: a wrong code is 400.)
            if request.value(forHTTPHeaderField: "Authorization") != nil {
                NotificationCenter.default.post(name: .apiUnauthorized, object: nil)
            }
            throw APIError.unauthorized
        case 429:
            throw APIError.rateLimited(
                retryAfter: Self.retryAfter(from: data, header: http.value(forHTTPHeaderField: "Retry-After")),
                message: Self.errorMessage(from: data, status: 429)
            )
        default:
            throw APIError.server(status: http.statusCode, message: Self.errorMessage(from: data, status: http.statusCode))
        }
    }

    /// FastAPI errors are `{"detail": "..."}` or `{"detail": [{"msg": ...}]}`; some routes use `{"error": "..."}`.
    static func errorMessage(from data: Data, status: Int) -> String {
        if let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            if let detail = json["detail"] as? String { return detail }
            if let details = json["detail"] as? [[String: Any]] {
                let messages = details.compactMap { $0["msg"] as? String }
                if !messages.isEmpty { return messages.joined(separator: "; ") }
            }
            if let error = json["error"] as? String { return error }
            if let message = json["message"] as? String { return message }
        }
        if let text = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty,
           text.count < 300 {
            return text
        }
        return HTTPURLResponse.localizedString(forStatusCode: status)
    }

    /// Seconds to wait from a 429: the body's `retry_after`, else a numeric `Retry-After` header.
    static func retryAfter(from data: Data, header: String?) -> Int? {
        if let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let seconds = (json["retry_after"] as? NSNumber)?.intValue, seconds > 0 {
            return seconds
        }
        if let header, let seconds = Int(header.trimmingCharacters(in: .whitespaces)), seconds > 0 {
            return seconds
        }
        return nil
    }

    static func multipartBody(_ parts: [MultipartPart], boundary: String) -> Data {
        var body = Data()
        for part in parts {
            body.append(Data("--\(boundary)\r\n".utf8))
            var disposition = "Content-Disposition: form-data; name=\"\(part.name)\""
            if let fileName = part.fileName {
                disposition += "; filename=\"\(fileName.replacingOccurrences(of: "\"", with: "_"))\""
            }
            body.append(Data("\(disposition)\r\n".utf8))
            if let contentType = part.contentType {
                body.append(Data("Content-Type: \(contentType)\r\n".utf8))
            }
            body.append(Data("\r\n".utf8))
            body.append(part.data)
            body.append(Data("\r\n".utf8))
        }
        body.append(Data("--\(boundary)--\r\n".utf8))
        return body
    }

    private static func escape(_ component: String) -> String {
        component.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed.subtracting(CharacterSet(charactersIn: "/")))
            ?? component
    }
}
