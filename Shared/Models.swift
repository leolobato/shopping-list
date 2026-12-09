import Foundation

// MARK: - List

/// A section of the list. Named `ListGroup` (not `Group`) so it never shadows `SwiftUI.Group`.
struct ListGroup: Codable, Sendable, Identifiable, Hashable {
    var id: String
    var name: String
    var position: Double
    var source: String
    var sourceURL: String?
    var createdAt: Date?

    init(id: String, name: String, position: Double, source: String = "manual", sourceURL: String? = nil, createdAt: Date? = nil) {
        self.id = id
        self.name = name
        self.position = position
        self.source = source
        self.sourceURL = sourceURL
        self.createdAt = createdAt
    }

    enum CodingKeys: String, CodingKey {
        case id, name, position, source
        case sourceURL = "source_url"
        case createdAt = "created_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        name = try c.decode(String.self, forKey: .name)
        position = try c.decode(Double.self, forKey: .position)
        source = try c.decodeIfPresent(String.self, forKey: .source) ?? "manual"
        sourceURL = try c.decodeIfPresent(String.self, forKey: .sourceURL)
        createdAt = try c.decodeIfPresent(Date.self, forKey: .createdAt)
    }
}

struct ListItem: Codable, Sendable, Identifiable, Hashable {
    var id: String
    var groupID: String?
    var text: String
    var note: String?
    var position: Double
    var checkedAt: Date?
    /// Nil for items created locally and not yet confirmed by a refresh.
    var createdBy: String?
    var updatedAt: Date?

    var isChecked: Bool { checkedAt != nil }

    init(
        id: String, groupID: String? = nil, text: String, note: String? = nil, position: Double,
        checkedAt: Date? = nil, createdBy: String? = nil, updatedAt: Date? = nil
    ) {
        self.id = id
        self.groupID = groupID
        self.text = text
        self.note = note
        self.position = position
        self.checkedAt = checkedAt
        self.createdBy = createdBy
        self.updatedAt = updatedAt
    }

    enum CodingKeys: String, CodingKey {
        case id, text, note, position
        case groupID = "group_id"
        case checkedAt = "checked_at"
        case createdBy = "created_by"
        case updatedAt = "updated_at"
    }
}

/// `GET /api/list` response; also the persisted local snapshot.
struct ListSnapshot: Codable, Sendable, Equatable {
    var seq: Int
    var groups: [ListGroup]
    var items: [ListItem]

    static let empty = ListSnapshot(seq: 0, groups: [], items: [])
}

// MARK: - Account & household

/// `UserOut` on the server: `{id, email, name}` (all required).
struct User: Codable, Sendable, Identifiable, Hashable {
    var id: String
    var email: String
    var name: String

    init(id: String, email: String, name: String = "") {
        self.id = id
        self.email = email
        self.name = name
    }
}

/// `HouseholdSummary` on the server: `{id, name}`. Returned by `auth/verify`, `/api/me`, `POST /api/households`
/// and `POST /api/households/join`.
struct HouseholdSummary: Codable, Sendable, Identifiable, Hashable {
    var id: String
    var name: String
}

struct HouseholdSettings: Codable, Sendable, Hashable {
    var staples: [String]
    var llmCleanup: Bool

    enum CodingKeys: String, CodingKey {
        case staples
        case llmCleanup = "llm_cleanup"
    }

    init(staples: [String] = [], llmCleanup: Bool = false) {
        self.staples = staples
        self.llmCleanup = llmCleanup
    }
}

/// `GET` / `PATCH /api/household` (`HouseholdOut`): `{id, name, members[], settings{staples, llm_cleanup}, llm_available}`.
struct Household: Codable, Sendable, Identifiable, Hashable {
    var id: String
    var name: String
    var members: [User]
    var settings: HouseholdSettings
    /// Whether the server can run LLM cleanup at all (`ANTHROPIC_API_KEY` set); hide the toggle when false.
    var llmAvailable: Bool

    enum CodingKeys: String, CodingKey {
        case id, name, members, settings
        case llmAvailable = "llm_available"
    }

    init(id: String, name: String, members: [User] = [], settings: HouseholdSettings = .init(), llmAvailable: Bool = false) {
        self.id = id
        self.name = name
        self.members = members
        self.settings = settings
        self.llmAvailable = llmAvailable
    }

    var summary: HouseholdSummary { HouseholdSummary(id: id, name: name) }
}

/// `GET /api/household/invites` element and `POST /api/household/invites` (201) response.
struct Invite: Codable, Sendable, Identifiable, Hashable {
    var code: String
    var url: String
    var expiresAt: Date

    var id: String { code }

    enum CodingKeys: String, CodingKey {
        case code, url
        case expiresAt = "expires_at"
    }
}

/// A personal access token (`TokenOut`). `token` (plaintext) is only present in the `POST /api/tokens` (201) response.
struct AccessToken: Codable, Sendable, Identifiable, Hashable {
    var id: String
    var name: String
    var token: String?
    var createdAt: Date
    var lastUsedAt: Date?

    enum CodingKeys: String, CodingKey {
        case id, name, token
        case createdAt = "created_at"
        case lastUsedAt = "last_used_at"
    }

    init(id: String, name: String, token: String? = nil, createdAt: Date, lastUsedAt: Date? = nil) {
        self.id = id
        self.name = name
        self.token = token
        self.createdAt = createdAt
        self.lastUsedAt = lastUsedAt
    }
}

/// An OAuth grant (an MCP client connected to the account), `ConnectionOut`.
struct Connection: Codable, Sendable, Identifiable, Hashable {
    var id: String
    var clientID: String?
    var clientName: String
    var createdAt: Date
    var lastUsedAt: Date?

    enum CodingKeys: String, CodingKey {
        case id
        case clientID = "client_id"
        case clientName = "client_name"
        case createdAt = "created_at"
        case lastUsedAt = "last_used_at"
    }
}

// MARK: - Auth

/// `POST /api/auth/start` (202) response. `login_id` is an opaque value the app no longer uses (sign-in finishes with the
/// emailed code or link).
struct AuthStartResponse: Codable, Sendable, Hashable {
    var loginID: String
    enum CodingKeys: String, CodingKey { case loginID = "login_id" }
}

/// `POST /api/auth/verify` response (`LoginResponse`).
struct AuthSession: Codable, Sendable, Hashable {
    var token: String
    var user: User
    var household: HouseholdSummary?
}

// MARK: - Ops

enum OpStatus: Sendable, Hashable, Codable {
    case applied, duplicate, noop, error
    case unknown(String)

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        switch raw {
        case "applied": self = .applied
        case "duplicate": self = .duplicate
        case "noop": self = .noop
        case "error": self = .error
        default: self = .unknown(raw)
        }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .applied: try c.encode("applied")
        case .duplicate: try c.encode("duplicate")
        case .noop: try c.encode("noop")
        case .error: try c.encode("error")
        case .unknown(let raw): try c.encode(raw)
        }
    }
}

struct OpResult: Codable, Sendable, Hashable {
    var opID: String
    var status: OpStatus
    var error: String?

    enum CodingKeys: String, CodingKey {
        case opID = "op_id"
        case status, error
    }
}

struct OpsResponse: Codable, Sendable, Hashable {
    var seq: Int
    var results: [OpResult]
}

// MARK: - Recipes

struct ParsedIngredient: Codable, Sendable, Identifiable, Hashable {
    /// Local identity for SwiftUI lists; not part of the wire format.
    var id = UUID()
    var name: String
    var note: String?
    var raw: String
    var isStaple: Bool
    var include: Bool

    enum CodingKeys: String, CodingKey {
        case name, note, raw, include
        case isStaple = "is_staple"
    }

    init(name: String, note: String? = nil, raw: String = "", isStaple: Bool = false, include: Bool = true) {
        self.name = name
        self.note = note
        self.raw = raw
        self.isStaple = isStaple
        self.include = include
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.decode(String.self, forKey: .name)
        note = try c.decodeIfPresent(String.self, forKey: .note)
        raw = try c.decodeIfPresent(String.self, forKey: .raw) ?? ""
        isStaple = try c.decodeIfPresent(Bool.self, forKey: .isStaple) ?? false
        include = try c.decodeIfPresent(Bool.self, forKey: .include) ?? !isStaple
    }
}

/// What `recipes/parse` found in a share: a recipe (quantities split into notes, staples unchecked) or a plain list
/// (Notes, pasted text: one item per line, kept as typed, nothing unchecked).
enum ShareKind: String, Codable, Sendable, Hashable {
    case recipe
    case list
}

/// `POST /api/recipes/parse` response.
struct RecipePreview: Codable, Sendable, Hashable {
    var name: String
    var sourceURL: String?
    var ingredients: [ParsedIngredient]
    /// Missing (older servers) or unknown values decode as `.recipe`.
    var kind: ShareKind = .recipe

    enum CodingKeys: String, CodingKey {
        case name, ingredients, kind
        case sourceURL = "source_url"
    }
}

extension RecipePreview {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.decode(String.self, forKey: .name)
        sourceURL = try c.decodeIfPresent(String.self, forKey: .sourceURL)
        ingredients = try c.decode([ParsedIngredient].self, forKey: .ingredients)
        let rawKind = try? c.decodeIfPresent(String.self, forKey: .kind)
        kind = rawKind.flatMap(ShareKind.init(rawValue:)) ?? .recipe
    }
}

/// Raw recipe inputs, sent as JSON to `recipes/parse` or `recipes/import` (the server parses them). The JSON body carries
/// at most one file; use multipart for more. `opID` / `groupID` make a raw import idempotent (ignored by `parse`).
struct RecipeInput: Codable, Sendable, Hashable {
    var text: String?
    var url: String?
    var fileB64: String?
    var fileName: String?
    var opID: String?
    var groupID: String?

    enum CodingKeys: String, CodingKey {
        case text, url
        case fileB64 = "file_b64"
        case fileName = "file_name"
        case opID = "op_id"
        case groupID = "group_id"
    }

    init(
        text: String? = nil, url: String? = nil, fileData: Data? = nil, fileName: String? = nil,
        opID: String? = nil, groupID: String? = nil
    ) {
        self.text = text
        self.url = url
        self.fileB64 = fileData?.base64EncodedString()
        self.fileName = fileName
        self.opID = opID
        self.groupID = groupID
    }
}

/// `POST /api/recipes/import` body for an edited preview.
struct RecipeImportRequest: Codable, Sendable, Hashable {
    struct Ingredient: Codable, Sendable, Hashable {
        var name: String
        var note: String?
    }

    var opID: String
    var groupID: String
    var name: String
    var sourceURL: String?
    var ingredients: [Ingredient]
    /// `.list` makes the server create a plain group (source "manual", default name "Shared List"); omitted for recipes.
    var kind: ShareKind? = nil

    enum CodingKeys: String, CodingKey {
        case name, ingredients, kind
        case opID = "op_id"
        case groupID = "group_id"
        case sourceURL = "source_url"
    }
}

struct RecipeImportResponse: Codable, Sendable, Hashable {
    var groupID: String
    var itemCount: Int
    var seq: Int

    enum CodingKeys: String, CodingKey {
        case seq
        case groupID = "group_id"
        case itemCount = "item_count"
    }
}

// MARK: - IDs

extension UUID {
    /// Lowercase string form used for every client-generated id on the wire.
    var lowercasedString: String { uuidString.lowercased() }
}

enum ClientID {
    static func make() -> String { UUID().lowercasedString }
}
