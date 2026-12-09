import Foundation

/// What the Share Extension's flow needs from the outside world; `LiveRecipeShareBackend` talks to the server and the App
/// Group outbox, tests use a fake.
protocol RecipeShareBackend: Sendable {
    /// `POST /api/recipes/parse` (multipart with every input).
    func parse(_ input: RecipeShareInput) async throws -> RecipePreview
    /// `POST /api/recipes/import` with the edited preview (JSON).
    func importRecipe(_ request: RecipeImportRequest) async throws -> RecipeImportResponse
    /// Writes one outbox file for the app to drain later.
    func saveToOutbox(_ entry: ShareOutboxEntry) async throws
}

struct LiveRecipeShareBackend: RecipeShareBackend {
    let api: APIClient
    let outbox: ShareOutbox

    /// Short timeouts: a stalled request should fall back to the outbox, not keep the share sheet spinning for a minute.
    init(tokens: any TokenStoring = TokenStore.shared, outbox: ShareOutbox = ShareOutbox()) {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 25
        configuration.timeoutIntervalForResource = 60
        configuration.waitsForConnectivity = false
        api = APIClient(session: URLSession(configuration: configuration), tokens: tokens)
        self.outbox = outbox
    }

    func parse(_ input: RecipeShareInput) async throws -> RecipePreview {
        try await api.parseRecipe(parts: input.multipartParts())
    }

    func importRecipe(_ request: RecipeImportRequest) async throws -> RecipeImportResponse {
        try await api.importRecipe(request)
    }

    func saveToOutbox(_ entry: ShareOutboxEntry) async throws {
        try outbox.save(entry)
    }
}

/// The Share Extension's flow (plan 9.2): sign-in check → parse → editable preview → import, with the outbox as the
/// offline fallback. Lives in `Shared/` so the app-hosted unit tests can exercise it.
@MainActor
final class ShareFlowModel: ObservableObject {
    enum Phase: Equatable {
        /// Collecting providers / waiting for `recipes/parse`.
        case loading
        case notSignedIn
        case preview
        case importing
        /// Imported; the sheet closes after a short pause.
        case done(itemCount: Int)
        /// Server unreachable; the share went to the outbox and the sheet closes after a short pause.
        case savedForLater
        case failed(title: String, message: String)
    }

    static let notFoundTitle = "Couldn't find any items in what was shared"
    static let addFailedTitle = "Couldn't add the items"
    static let saveFailedTitle = "Couldn't save the share"
    static let savedMessage = "Saved — will be added when Shopping List opens"
    static let signInMessage = "Open Shopping List to sign in"

    @Published private(set) var phase: Phase = .loading
    @Published var recipeName = ""
    @Published var ingredients: [ParsedIngredient] = []
    /// What the server found; only known once the preview is shown, so earlier messages stay neutral.
    @Published private(set) var kind: ShareKind = .recipe

    /// Called once the flow is over and the sheet should close (after the success / saved pause).
    var onFinish: (() -> Void)?

    /// One pair per share, reused by the import and by either outbox shape, so a retried import is idempotent.
    let opID: String
    let groupID: String

    private let backend: any RecipeShareBackend
    private let tokens: any TokenStoring
    private let sleep: @Sendable (TimeInterval) async -> Void
    /// Kept out of `@Published` state: it can hold several MB of file data.
    private var input: RecipeShareInput?
    private var sourceURL: String?
    private var finished = false
    private var cancelled = false

    init(
        backend: any RecipeShareBackend,
        tokens: any TokenStoring = TokenStore.shared,
        opID: String = ClientID.make(),
        groupID: String = ClientID.make(),
        sleep: @escaping @Sendable (TimeInterval) async -> Void = { seconds in
            try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
        }
    ) {
        self.backend = backend
        self.tokens = tokens
        self.opID = opID
        self.groupID = groupID
        self.sleep = sleep
    }

    var includedCount: Int { ingredients.filter(\.include).count }

    var addButtonTitle: String { includedCount == 1 ? "Add 1 Item" : "Add \(includedCount) Items" }

    var canAdd: Bool { phase == .preview && includedCount > 0 }

    var isList: Bool { kind == .list }

    /// Preview wording: a plain list from Notes or pasted text is a "New List", not a recipe. `kind` stays `.recipe`
    /// until the preview arrives, so the loading screen keeps the neutral title.
    var navigationTitle: String { isList ? "New List" : "Add to Shopping List" }
    var namePlaceholder: String { isList ? "List name" : "Recipe name" }
    var itemsHeader: String {
        let count = ingredients.count
        if isList { return count == 1 ? "1 Item" : "\(count) Items" }
        return count == 1 ? "1 Ingredient" : "\(count) Ingredients"
    }

    /// False (and shows the sign-in message) when there is no session token. Checked before loading any providers.
    @discardableResult
    func checkSignedIn() -> Bool {
        guard let token = tokens.token(), !token.isEmpty else {
            phase = .notSignedIn
            return false
        }
        return true
    }

    /// Parses what was shared and shows the preview (or the outcome that replaces it).
    func start(input: RecipeShareInput) async {
        guard checkSignedIn() else { return }
        guard !input.isEmpty else {
            phase = .failed(title: Self.notFoundTitle, message: "Nothing was shared that could be added to the list.")
            return
        }
        guard input.totalBytes <= RecipeShareInput.maxTotalBytes else {
            phase = .failed(title: "Too large", message: "What was shared is larger than the 15 MB limit.")
            return
        }
        self.input = input
        phase = .loading
        do {
            let preview = try await backend.parse(input)
            recipeName = preview.name
            sourceURL = preview.sourceURL
            ingredients = preview.ingredients
            kind = preview.kind
            phase = .preview
        } catch {
            await handle(error, whileImporting: false)
        }
    }

    func toggle(_ ingredient: ParsedIngredient) {
        guard let index = ingredients.firstIndex(where: { $0.id == ingredient.id }) else { return }
        ingredients[index].include.toggle()
    }

    /// The `recipes/import` body for the current preview: only the included items (a list says so with `kind`).
    var importRequest: RecipeImportRequest {
        RecipeImportRequest(
            opID: opID,
            groupID: groupID,
            name: recipeName.trimmingCharacters(in: .whitespacesAndNewlines),
            sourceURL: sourceURL,
            ingredients: ingredients.filter(\.include).map { .init(name: $0.name, note: $0.note) },
            kind: isList ? .list : nil
        )
    }

    func add() async {
        guard canAdd else { return }
        phase = .importing
        do {
            let response = try await backend.importRecipe(importRequest)
            input = nil
            phase = .done(itemCount: response.itemCount)
            await finish(after: 0.9)
        } catch {
            await handle(error, whileImporting: true)
        }
    }

    /// The user tapped Cancel: a request that fails afterwards must not queue the share or close the sheet again.
    func cancel() {
        cancelled = true
        input = nil
    }

    // MARK: Errors

    private func handle(_ error: Error, whileImporting: Bool) async {
        guard !cancelled else { return }
        guard let apiError = error as? APIError else {
            if error is CancellationError { return }
            phase = .failed(title: "Something went wrong", message: error.localizedDescription)
            return
        }
        switch apiError {
        case .notSignedIn, .unauthorized:
            phase = .notSignedIn
        case _ where apiError.isTransient:
            await saveForLater(whileImporting: whileImporting)
        case .server(422, let message):
            phase = .failed(
                title: whileImporting ? Self.addFailedTitle : Self.notFoundTitle,
                message: message
            )
        case .server(413, let message):
            phase = .failed(title: "Too large", message: message)
        case .server(_, let message), .rateLimited(_, let message): // rate limits are transient: saved for later above
            phase = .failed(title: Self.addFailedTitle, message: message)
        case .decoding(let message):
            phase = .failed(title: "Unexpected server response", message: message)
        case .network(_, let message):
            phase = .failed(title: "Couldn't reach the server", message: message) // unreachable: network is transient
        }
    }

    /// Offline / timeout / 5xx: the edited preview when parsing already worked, otherwise the raw input.
    private func saveForLater(whileImporting: Bool) async {
        guard !cancelled else { return }
        let entry: ShareOutboxEntry
        if whileImporting {
            entry = .edited(importRequest)
        } else if let input {
            entry = .raw(input, opID: opID, groupID: groupID)
        } else {
            phase = .failed(title: Self.saveFailedTitle, message: "Nothing to save.")
            return
        }
        do {
            try await backend.saveToOutbox(entry)
            input = nil
            phase = .savedForLater
            await finish(after: 1.6)
        } catch {
            phase = .failed(
                title: Self.saveFailedTitle,
                message: "Shopping List can't be reached and the share couldn't be saved for later."
            )
        }
    }

    private func finish(after seconds: TimeInterval) async {
        await sleep(seconds)
        guard !finished, !cancelled else { return }
        finished = true
        onFinish?()
    }
}
