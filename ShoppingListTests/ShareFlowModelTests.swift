import Foundation
import Testing
@testable import ShoppingList

// MARK: - Doubles

/// `RecipeShareBackend` double: canned parse/import outcomes, outbox writes go to a real `ShareOutbox` in a temp folder.
actor FakeShareBackend: RecipeShareBackend {
    var parseResult: Result<RecipePreview, APIError>
    var importResult: Result<RecipeImportResponse, APIError> = .success(RecipeImportResponse(groupID: "g", itemCount: 2, seq: 7))
    private(set) var parsedInputs: [RecipeShareInput] = []
    private(set) var importRequests: [RecipeImportRequest] = []
    let outbox: ShareOutbox

    init(parse: Result<RecipePreview, APIError> = .success(.pancakes), outboxDirectory: URL? = makeTempDirectory()) {
        parseResult = parse
        outbox = ShareOutbox(directory: outboxDirectory)
    }

    func setImportResult(_ result: Result<RecipeImportResponse, APIError>) { importResult = result }

    func parse(_ input: RecipeShareInput) async throws -> RecipePreview {
        parsedInputs.append(input)
        return try parseResult.get()
    }

    func importRecipe(_ request: RecipeImportRequest) async throws -> RecipeImportResponse {
        importRequests.append(request)
        return try importResult.get()
    }

    func saveToOutbox(_ entry: ShareOutboxEntry) async throws {
        try outbox.save(entry)
    }

    nonisolated func outboxFiles() throws -> [URL] {
        guard let directory = outbox.directory,
              let files = try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
        else { return [] }
        return files.sorted { $0.lastPathComponent < $1.lastPathComponent }
    }
}

extension RecipePreview {
    static let pancakes = RecipePreview(
        name: "Fluffy Pancakes",
        sourceURL: "https://example.com/pancakes",
        ingredients: [
            ParsedIngredient(name: "All-purpose flour", note: "2 cups, sifted", raw: "2 cups all-purpose flour, sifted",
                             isStaple: false, include: true),
            ParsedIngredient(name: "Salt", note: "1 tsp", raw: "1 tsp salt", isStaple: true, include: false),
            ParsedIngredient(name: "Milk", note: "1 cup", raw: "1 cup milk", isStaple: false, include: true),
        ]
    )
}

extension RecipePreview {
    static let groceries = RecipePreview(
        name: "Shared List",
        sourceURL: nil,
        ingredients: ["Milk", "Salt", "2 avocados, ripe"].map {
            ParsedIngredient(name: $0, note: nil, raw: $0, isStaple: false, include: true)
        },
        kind: .list
    )
}

private let offline = APIError.network(code: URLError.notConnectedToInternet.rawValue, message: "Offline")
private let sharedInput = RecipeShareInput(
    text: "Pancakes\n2 cups flour",
    url: "https://example.com/pancakes",
    files: [.init(name: "Pancakes.paprikarecipe", data: Data([0x1f, 0x8b, 0x08, 0x00, 0xff]))]
)

// MARK: - Flow

@MainActor
struct ShareFlowModelTests {
    private func makeModel(_ backend: FakeShareBackend, token: String? = "tok") -> ShareFlowModel {
        ShareFlowModel(backend: backend, tokens: InMemoryTokenStore(token), opID: "op-1", groupID: "group-1", sleep: { _ in })
    }

    @Test func notSignedInShowsMessageWithoutCallingServer() async {
        let backend = FakeShareBackend()
        let model = makeModel(backend, token: nil)

        #expect(model.checkSignedIn() == false)
        await model.start(input: sharedInput)

        #expect(model.phase == .notSignedIn)
        #expect(await backend.parsedInputs.isEmpty)
    }

    @Test func unauthorizedParseShowsSignInMessage() async {
        let model = makeModel(FakeShareBackend(parse: .failure(.unauthorized)))
        await model.start(input: sharedInput)
        #expect(model.phase == .notSignedIn)
    }

    @Test func parseShowsPreviewWithStaplesUnchecked() async {
        let backend = FakeShareBackend()
        let model = makeModel(backend)

        await model.start(input: sharedInput)

        #expect(model.phase == .preview)
        #expect(await backend.parsedInputs == [sharedInput])
        #expect(model.recipeName == "Fluffy Pancakes")
        #expect(model.ingredients.map(\.name) == ["All-purpose flour", "Salt", "Milk"])
        #expect(model.ingredients.map(\.include) == [true, false, true])
        #expect(model.includedCount == 2)
        #expect(model.addButtonTitle == "Add 2 Items")
        #expect(model.canAdd)
    }

    @Test func importSendsOnlyIncludedIngredientsAndFinishes() async throws {
        let backend = FakeShareBackend()
        let model = makeModel(backend)
        var finished = 0
        model.onFinish = { finished += 1 }
        await model.start(input: sharedInput)

        model.toggle(model.ingredients[0]) // drop flour
        model.toggle(model.ingredients[1]) // keep the staple after all
        model.recipeName = "  Sunday Pancakes "
        await model.add()

        let request = try #require(await backend.importRequests.first)
        #expect(request.opID == "op-1")
        #expect(request.groupID == "group-1")
        #expect(request.name == "Sunday Pancakes")
        #expect(request.sourceURL == "https://example.com/pancakes")
        #expect(request.ingredients == [.init(name: "Salt", note: "1 tsp"), .init(name: "Milk", note: "1 cup")])
        #expect(model.phase == .done(itemCount: 2))
        #expect(finished == 1)
        #expect(try backend.outboxFiles().isEmpty)

        // The wire body is the server's `ImportIn`.
        let json = try jsonObject(request)
        #expect(json["op_id"] as? String == "op-1")
        #expect(json["group_id"] as? String == "group-1")
        #expect((json["ingredients"] as? [[String: Any]])?.count == 2)
    }

    @Test func recipePreviewUsesRecipeWording() async {
        let model = makeModel(FakeShareBackend())
        #expect(model.navigationTitle == "Add to Shopping List")
        await model.start(input: sharedInput)
        #expect(model.kind == .recipe)
        #expect(model.navigationTitle == "Add to Shopping List")
        #expect(model.namePlaceholder == "Recipe name")
        #expect(model.itemsHeader == "3 Ingredients")
        #expect(model.importRequest.kind == nil)
    }

    @Test func plainListShowsNewListAndImportsEveryLine() async throws {
        let backend = FakeShareBackend(parse: .success(.groceries))
        let model = makeModel(backend)
        let input = RecipeShareInput(text: "Milk\nSalt\n2 avocados, ripe")

        await model.start(input: input)

        #expect(model.phase == .preview)
        #expect(model.kind == .list)
        #expect(model.navigationTitle == "New List")
        #expect(model.namePlaceholder == "List name")
        #expect(model.itemsHeader == "3 Items")
        #expect(model.recipeName == "Shared List")
        #expect(model.includedCount == 3)
        #expect(model.addButtonTitle == "Add 3 Items")

        model.recipeName = "Weekend"
        await model.add()

        let request = try #require(await backend.importRequests.first)
        #expect(request.kind == .list)
        #expect(request.name == "Weekend")
        #expect(request.ingredients == [.init(name: "Milk"), .init(name: "Salt"), .init(name: "2 avocados, ripe")])
        let json = try jsonObject(request)
        #expect(json["kind"] as? String == "list")
        #expect(model.phase == .done(itemCount: 2))
    }

    @Test func plainListSavedForLaterKeepsItsKind() async throws {
        let backend = FakeShareBackend(parse: .success(.groceries))
        await backend.setImportResult(.failure(offline))
        let model = makeModel(backend)
        await model.start(input: RecipeShareInput(text: "Milk\nSalt\n2 avocados, ripe"))

        await model.add()

        #expect(model.phase == .savedForLater)
        let data = try Data(contentsOf: try #require(try backend.outboxFiles().first))
        let json = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        #expect(json["kind"] as? String == "list")
        let entry = try #require(ShareOutboxEntry.decode(data))
        #expect(entry.isEdited && entry.kind == .list)
    }

    @Test func addIsDisabledWithNothingIncluded() async {
        let backend = FakeShareBackend()
        let model = makeModel(backend)
        await model.start(input: sharedInput)

        for ingredient in model.ingredients where ingredient.include { model.toggle(ingredient) }
        #expect(model.includedCount == 0)
        #expect(!model.canAdd)

        await model.add()
        #expect(await backend.importRequests.isEmpty)
        #expect(model.phase == .preview)
    }

    @Test func notFoundShowsServerMessage() async throws {
        let backend = FakeShareBackend(parse: .failure(.server(status: 422, message: "No ingredients found in the recipe.")))
        let model = makeModel(backend)

        await model.start(input: sharedInput)

        #expect(model.phase == .failed(title: ShareFlowModel.notFoundTitle, message: "No ingredients found in the recipe."))
        #expect(try backend.outboxFiles().isEmpty)
    }

    @Test func tooLargeIsNotQueued() async throws {
        let backend = FakeShareBackend(parse: .failure(.server(status: 413, message: "Payload too large (limit 15 MB)")))
        let model = makeModel(backend)

        await model.start(input: sharedInput)

        #expect(model.phase == .failed(title: "Too large", message: "Payload too large (limit 15 MB)"))
        #expect(try backend.outboxFiles().isEmpty)
    }

    @Test func emptyShareFailsWithoutCallingServer() async {
        let backend = FakeShareBackend()
        let model = makeModel(backend)
        await model.start(input: RecipeShareInput(text: "  "))
        guard case .failed(let title, _) = model.phase else {
            Issue.record("expected failure, got \(model.phase)")
            return
        }
        #expect(title == ShareFlowModel.notFoundTitle)
        #expect(await backend.parsedInputs.isEmpty)
    }

    @Test func offlineParseSavesRawInputToOutbox() async throws {
        let backend = FakeShareBackend(parse: .failure(offline))
        let model = makeModel(backend)
        var finished = 0
        model.onFinish = { finished += 1 }

        await model.start(input: sharedInput)

        #expect(model.phase == .savedForLater)
        #expect(finished == 1)
        let files = try backend.outboxFiles()
        #expect(files.count == 1)
        #expect(files.first?.lastPathComponent.hasSuffix("-op-1.json") == true)
        let data = try Data(contentsOf: try #require(files.first))

        let json = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        #expect(json["op_id"] as? String == "op-1")
        #expect(json["group_id"] as? String == "group-1")
        #expect(json["text"] as? String == sharedInput.text)
        #expect(json["url"] as? String == sharedInput.url)
        #expect(json["ingredients"] == nil)
        let file = try #require((json["files"] as? [[String: Any]])?.first)
        #expect(file["name"] as? String == "Pancakes.paprikarecipe")
        #expect(file["data_b64"] as? String == sharedInput.files[0].data.base64EncodedString())

        let entry = try #require(ShareOutboxEntry.decode(data))
        #expect(!entry.isEdited)
        #expect(entry.rawInput == sharedInput)
    }

    @Test func serverErrorDuringImportSavesEditedPreview() async throws {
        let backend = FakeShareBackend()
        await backend.setImportResult(.failure(.server(status: 503, message: "Service Unavailable")))
        let model = makeModel(backend)
        await model.start(input: sharedInput)
        model.toggle(model.ingredients[2]) // drop milk

        await model.add()

        #expect(model.phase == .savedForLater)
        let files = try backend.outboxFiles()
        #expect(files.count == 1)
        let data = try Data(contentsOf: try #require(files.first))
        let json = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        #expect(json["files"] == nil)
        #expect(json["text"] == nil)

        // The file is exactly an edited-preview `recipes/import` body.
        let request = try JSONCoding.makeDecoder().decode(RecipeImportRequest.self, from: data)
        #expect(request == RecipeImportRequest(
            opID: "op-1", groupID: "group-1", name: "Fluffy Pancakes", sourceURL: "https://example.com/pancakes",
            ingredients: [.init(name: "All-purpose flour", note: "2 cups, sifted")]
        ))
        #expect(ShareOutboxEntry.decode(data)?.isEdited == true)
    }

    @Test func cancelledShareIsNotQueuedWhenRequestFailsLater() async throws {
        let backend = FakeShareBackend(parse: .failure(offline))
        let model = makeModel(backend)
        var finished = false
        model.onFinish = { finished = true }

        model.cancel()
        await model.start(input: sharedInput)

        #expect(model.phase == .loading)
        #expect(try backend.outboxFiles().isEmpty)
        #expect(!finished)
    }

    @Test func unavailableOutboxShowsError() async {
        let backend = FakeShareBackend(parse: .failure(offline), outboxDirectory: nil)
        let model = makeModel(backend)
        var finished = false
        model.onFinish = { finished = true }

        await model.start(input: sharedInput)

        guard case .failed(let title, _) = model.phase else {
            Issue.record("expected failure, got \(model.phase)")
            return
        }
        #expect(title == ShareFlowModel.saveFailedTitle)
        #expect(!finished)
    }
}

// MARK: - Outbox ↔ drain round trip

@MainActor
struct ShareOutboxDrainTests {
    let api = FakeAPI()
    let outboxDirectory = makeTempDirectory()

    private func drain() async -> Int {
        let store = ListStore(directory: makeTempDirectory(), api: api)
        let coordinator = SyncCoordinator(store: store, api: api, events: nil, outboxDirectory: outboxDirectory, sleep: { _ in })
        return await coordinator.drainOutbox()
    }

    @Test func rawEntryIsSentAsMultipartWithIDs() async throws {
        try ShareOutbox(directory: outboxDirectory).save(.raw(sharedInput, opID: "op-1", groupID: "group-1"))

        #expect(await drain() == 1)

        #expect(await api.importedBodies.isEmpty)
        let parts = try #require(await api.importedParts.first)
        #expect(parts.map(\.name) == ["text", "url", "file", "op_id", "group_id"])
        #expect(parts[0].data == Data(sharedInput.text!.utf8))
        #expect(parts[1].data == Data(sharedInput.url!.utf8))
        #expect(parts[2].fileName == "Pancakes.paprikarecipe")
        #expect(parts[2].data == sharedInput.files[0].data)
        #expect(parts[3].data == Data("op-1".utf8))
        #expect(parts[4].data == Data("group-1".utf8))
        #expect(try FileManager.default.contentsOfDirectory(atPath: outboxDirectory.path).isEmpty)

        // And the multipart body carries them as the server's form fields.
        let body = String(decoding: APIClient.multipartBody(parts, boundary: "B"), as: UTF8.self)
        #expect(body.contains("name=\"op_id\"\r\n\r\nop-1\r\n"))
        #expect(body.contains("name=\"file\"; filename=\"Pancakes.paprikarecipe\""))
    }

    @Test func editedEntryIsPostedAsJSONImportBody() async throws {
        let request = RecipeImportRequest(
            opID: "op-2", groupID: "group-2", name: "Soup", sourceURL: nil,
            ingredients: [.init(name: "Leeks", note: "2"), .init(name: "Stock", note: nil)]
        )
        try ShareOutbox(directory: outboxDirectory).save(.edited(request))

        #expect(await drain() == 1)

        #expect(await api.importedParts.isEmpty)
        let body = try #require(await api.importedBodies.first)
        #expect(try JSONCoding.makeDecoder().decode(RecipeImportRequest.self, from: body) == request)
        let json = try #require(JSONSerialization.jsonObject(with: body) as? [String: Any])
        #expect(Set(json.keys) == ["op_id", "group_id", "name", "ingredients"])
    }

    @Test func entriesDrainInShareOrder() async throws {
        let outbox = ShareOutbox(directory: outboxDirectory)
        try outbox.save(.raw(RecipeShareInput(text: "first"), opID: "zzz", groupID: "g1"))
        try await Task.sleep(nanoseconds: 2_000_000)
        try outbox.save(.raw(RecipeShareInput(text: "second"), opID: "aaa", groupID: "g2"))

        #expect(await drain() == 2)
        #expect(await api.importedParts.map { $0[0].data } == [Data("first".utf8), Data("second".utf8)])
    }
}
