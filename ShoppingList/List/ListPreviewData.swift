#if DEBUG
import Foundation

/// In-memory server for previews and the `-UIPreviewList` harness: acks every op and applies it to its copy of the list.
actor PreviewListAPI: ListSyncAPI {
    private var list: ListSnapshot

    init(list: ListSnapshot) {
        self.list = list
    }

    func fetchList() async throws -> ListSnapshot { list }

    func sendOps(_ ops: [PendingOp]) async throws -> OpsResponse {
        for op in ops { ListReplay.apply(op, to: &list) }
        list.seq += 1
        return OpsResponse(seq: list.seq, results: ops.map { OpResult(opID: $0.opIDString, status: .applied, error: nil) })
    }

    func importRecipe(rawJSON: Data) async throws -> RecipeImportResponse {
        RecipeImportResponse(groupID: "", itemCount: 0, seq: list.seq)
    }
}

/// Sample list and a ready-to-use `ListViewModel` backed by a temp-directory `ListStore` and `PreviewListAPI`.
enum ListPreviewData {
    static let sample: ListSnapshot = {
        let checked = Date(timeIntervalSinceNow: -3600)
        return ListSnapshot(
            seq: 1,
            groups: [
                ListGroup(id: "pancakes", name: "Fluffy Pancakes", position: 1, source: "recipe"),
                ListGroup(id: "hardware", name: "Hardware Store", position: 2),
                ListGroup(id: "party", name: "Birthday Party", position: 3),
            ],
            items: [
                ListItem(id: "milk", text: "Milk", position: 1),
                ListItem(id: "eggs", text: "Eggs", note: "A dozen, free range, from the farmers market if they have them", position: 2),
                ListItem(id: "bread", text: "Sourdough bread", position: 3),
                ListItem(id: "coffee", text: "Coffee beans", position: 4, checkedAt: checked),
                ListItem(id: "bananas", text: "Bananas", position: 5),
                ListItem(id: "flour", groupID: "pancakes", text: "All-purpose flour", note: "2 cups", position: 1),
                ListItem(id: "buttermilk", groupID: "pancakes", text: "Buttermilk", note: "1 ½ cups", position: 2),
                ListItem(id: "powder", groupID: "pancakes", text: "Baking powder", position: 3, checkedAt: checked),
                ListItem(id: "syrup", groupID: "pancakes", text: "Maple syrup", position: 4),
                ListItem(id: "bulbs", groupID: "hardware", text: "Light bulbs", note: "E27, warm white", position: 1),
                ListItem(id: "batteries", groupID: "hardware", text: "AA batteries", position: 2),
                ListItem(id: "candles", groupID: "party", text: "Candles", position: 1),
                ListItem(id: "balloons", groupID: "party", text: "Balloons", position: 2),
                ListItem(id: "cake", groupID: "party", text: "Cake", position: 3),
            ]
        )
    }()

    /// - Parameters:
    ///   - collapsed: group ids shown collapsed (the sample collapses "Birthday Party").
    ///   - pendingEdit: leaves one unacked change in the queue (to preview the offline indicator).
    @MainActor
    static func makeModel(
        _ snapshot: ListSnapshot = sample,
        showCompleted: Bool = false,
        collapsed: [String] = ["party"],
        pendingEdit: Bool = false,
        suiteName: String = "ListPreviewData"
    ) -> ListViewModel {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("ListPreview-\(UUID().uuidString)", isDirectory: true)
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        // `ListStore` loads `snapshot.json` synchronously in its initializer.
        if let data = try? JSONCoding.makeEncoder().encode(snapshot) {
            try? data.write(to: directory.appendingPathComponent("snapshot.json"))
        }
        let store = ListStore(directory: directory, api: PreviewListAPI(list: snapshot))

        let defaults = UserDefaults(suiteName: suiteName) ?? .standard
        defaults.removePersistentDomain(forName: suiteName)
        defaults.set(showCompleted, forKey: ListViewModel.Keys.showCompleted)
        if let data = try? JSONEncoder().encode(collapsed), let json = String(data: data, encoding: .utf8) {
            defaults.set(json, forKey: ListViewModel.Keys.collapsedGroups)
        }

        let model = ListViewModel(store: store, defaults: defaults, onLocalChange: {
            guard !pendingEdit else { return }
            Task { _ = await store.flush() }
        })
        model.start()
        if pendingEdit { model.addItem("Oat milk") }
        return model
    }
}
#endif
