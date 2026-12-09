import Foundation
import SwiftUI

/// The list as SwiftUI sees it (D7). Intents build ops with client ids and positions, apply them to the local state at
/// once (same replay as the store, so the UI never waits), and hand them to `ListStore` through one ordered channel.
@MainActor
final class ListViewModel: ObservableObject {
    enum Keys {
        static let showCompleted = "showCompleted"
        static let collapsedGroups = "collapsedGroups"
    }

    /// All groups, by position. A group stays even when all its items are checked.
    @Published private(set) var groups: [ListGroup] = []
    /// Items without a group, sorted (unchecked first), hiding checked ones unless `showCompleted`.
    @Published private(set) var rootItems: [ListItem] = []
    /// Items per group id, sorted and filtered like `rootItems`. Groups with no visible items map to `[]`.
    @Published private(set) var itemsByGroup: [String: [ListItem]] = [:]
    @Published private(set) var pendingCount = 0
    @Published var showCompleted: Bool {
        didSet {
            defaults.set(showCompleted, forKey: Keys.showCompleted)
            rebuild()
        }
    }

    /// Collapsed group ids (local only, persisted as a JSON array string, readable with `@AppStorage`).
    @Published private(set) var collapsedGroups: Set<String>

    /// Full visible state, including hidden checked items.
    private(set) var list: ListSnapshot = .empty

    /// Items just checked that stay on screen, in their unchecked slot, until the view releases them (the ~1 s fade-out
    /// of Reminders). Display-only: the check op is sent immediately.
    private(set) var lingeringIDs: Set<String> = []

    private let store: ListStore
    private let defaults: UserDefaults
    private let onLocalChange: @MainActor () -> Void
    private let opChannel: AsyncStream<PendingOp>.Continuation
    /// Ops applied locally that the store has not confirmed yet; replayed over store updates so they never flicker.
    private var unconfirmed: [PendingOp] = []
    private var tasks: [Task<Void, Never>] = []

    init(store: ListStore, defaults: UserDefaults = .standard, onLocalChange: @escaping @MainActor () -> Void = {}) {
        self.store = store
        self.defaults = defaults
        self.onLocalChange = onLocalChange
        showCompleted = defaults.bool(forKey: Keys.showCompleted)
        collapsedGroups = Self.loadCollapsed(defaults)

        var continuation: AsyncStream<PendingOp>.Continuation?
        let ops = AsyncStream<PendingOp> { continuation = $0 }
        opChannel = continuation!

        tasks.append(Task { [weak self, store] in
            for await op in ops {
                await store.enqueue(op)
                guard let self else { return }
                self.unconfirmed.removeAll { $0.opID == op.opID }
                self.onLocalChange()
            }
        })
    }

    deinit {
        opChannel.finish()
        for task in tasks { task.cancel() }
    }

    /// Starts observing the store. Call once (e.g. from the root view's `.task`).
    func start() {
        let store = store
        tasks.append(Task { [weak self] in
            for await state in await store.updates() {
                guard let self else { return }
                self.list = ListReplay.replay(self.unconfirmed, on: state.list)
                self.pendingCount = state.pendingCount
                self.rebuild()
            }
        })
    }

    /// Fetches the list from the server (pull to refresh). Returns false when the fetch failed (offline…).
    @discardableResult
    func refresh() async -> Bool {
        do {
            try await store.refresh()
            return true
        } catch {
            return false
        }
    }

    /// Lets tests wait until every intent so far has reached the store.
    func waitForOpsToReachStore() async {
        while !unconfirmed.isEmpty { await Task.yield() }
    }

    // MARK: Queries

    func items(inGroup groupID: String?) -> [ListItem] {
        guard let groupID else { return rootItems }
        return itemsByGroup[groupID] ?? []
    }

    func item(_ id: String) -> ListItem? { list.items.first { $0.id == id } }
    func group(_ id: String) -> ListGroup? { list.groups.first { $0.id == id } }

    /// All items in a group, checked or not (for "Delete "<name>" and its N items?").
    func itemCount(inGroup groupID: String) -> Int { list.items.filter { $0.groupID == groupID }.count }

    // MARK: Item intents

    /// Appends an item to a section (or inserts it right after `afterItemID`). Returns the new id, or nil for blank text.
    @discardableResult
    func addItem(_ text: String, note: String? = nil, groupID: String? = nil, afterItemID: String? = nil) -> String? {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return nil }
        if let groupID, group(groupID) == nil { return nil }

        let section = list.items.filter { $0.groupID == groupID }
        // New items are unchecked, so "right after X" is measured among the unchecked rows only.
        let unchecked = ListOrdering.sortedItems(section.filter { !$0.isChecked })
        let position: Double
        if let afterItemID, let index = unchecked.firstIndex(where: { $0.id == afterItemID }) {
            position = ListOrdering.position(insertingAt: index + 1, in: unchecked.map(\.position))
        } else {
            position = ListOrdering.appendPosition(section.map(\.position))
        }
        let id = ClientID.make()
        let note = note.flatMap { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0 }
        send(.itemCreate(id: id, text: text, note: note, groupID: groupID, position: position))
        return id
    }

    func toggle(_ itemID: String) {
        guard let item = item(itemID) else { return }
        send(.itemCheck(id: itemID, checked: !item.isChecked))
    }

    func setChecked(_ itemID: String, _ checked: Bool) {
        guard let item = item(itemID), item.isChecked != checked else { return }
        send(.itemCheck(id: itemID, checked: checked))
    }

    /// Renames an item; blank text deletes it (Reminders behaviour).
    func rename(_ itemID: String, to text: String) {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let item = item(itemID) else { return }
        if text.isEmpty {
            delete(itemID)
        } else if text != item.text {
            send(.itemUpdate(id: itemID, text: text))
        }
    }

    /// Sets the note; nil or blank clears it.
    func updateNote(_ itemID: String, to note: String?) {
        guard let item = item(itemID) else { return }
        let trimmed = note?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if trimmed.isEmpty {
            if item.note != nil { send(.itemUpdate(id: itemID, note: .clear)) }
        } else if trimmed != item.note {
            send(.itemUpdate(id: itemID, note: .set(trimmed)))
        }
    }

    /// Moves an item to the end of another section (`nil` = root).
    func move(_ itemID: String, toGroup groupID: String?) {
        guard let item = item(itemID), item.groupID != groupID else { return }
        if let groupID, group(groupID) == nil { return }
        let positions = list.items.filter { $0.groupID == groupID }.map(\.position)
        send(.itemMove(id: itemID, groupID: groupID, position: ListOrdering.appendPosition(positions)))
    }

    /// Reorders within one section, from SwiftUI's `onMove` over `items(inGroup:)`. Positions are computed among the rows
    /// with the moved row's checked state (the displayed rows are unchecked-then-checked, not one ascending sequence).
    func moveItems(inGroup groupID: String?, fromOffsets source: IndexSet, toOffset destination: Int) {
        let rows = items(inGroup: groupID)
        guard let from = source.first, rows.indices.contains(from) else { return }
        let moved = rows[from]
        let movedChecked = displaysChecked(moved)
        let peers = rows.filter { displaysChecked($0) == movedChecked }
        guard let peerFrom = peers.firstIndex(of: moved) else { return }
        let peerDestination = rows[..<min(max(destination, 0), rows.count)].filter { displaysChecked($0) == movedChecked }.count
        guard let position = ListOrdering.position(moving: peerFrom, to: peerDestination, in: peers.map(\.position)) else { return }
        send(.itemMove(id: moved.id, groupID: groupID, position: position))
    }

    func delete(_ itemID: String) {
        guard item(itemID) != nil else { return }
        send(.itemDelete(id: itemID))
    }

    /// Deletes the checked items among `visibleIDs` (the ones the user saw), never items checked elsewhere meanwhile.
    func clearCompleted(visibleIDs: some Sequence<String>) {
        let visible = Set(visibleIDs)
        let ids = list.items.filter { visible.contains($0.id) && $0.isChecked }.map(\.id).sorted()
        guard !ids.isEmpty else { return }
        send(.clearCompleted(ids: ids))
    }

    /// Ids of the checked items currently on screen (all checked items when completed ones are shown).
    var visibleCheckedIDs: [String] {
        (rootItems + itemsByGroup.values.flatMap { $0 }).filter(\.isChecked).map(\.id)
    }

    // MARK: Group intents

    @discardableResult
    func createGroup(_ name: String) -> String? {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { return nil }
        let id = ClientID.make()
        send(.groupCreate(id: id, name: name, position: ListOrdering.appendPosition(list.groups.map(\.position))))
        return id
    }

    /// Name used when a group is created from pasted text without a name.
    static let defaultGroupName = "New List"

    /// Creates a group at the end and appends `items` to it in order (blank texts skipped). A blank name becomes
    /// "New List". Local ops like every intent, so it works offline. Returns the new group's id.
    ///
    /// The sheet doesn't offer oversized input (`ListLimits.problem`); anything over the server's limits is cut to fit
    /// here all the same, so the server never rejects the ops.
    @discardableResult
    func createGroup(named name: String, items: [String]) -> String {
        let trimmed = ListLimits.truncated(name, to: ListLimits.groupName)
        let id = createGroup(trimmed.isEmpty ? Self.defaultGroupName : trimmed)!
        for item in items { addItem(ListLimits.truncated(item, to: ListLimits.itemText), groupID: id) }
        return id
    }

    func renameGroup(_ groupID: String, to name: String) {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let group = group(groupID), !name.isEmpty, name != group.name else { return }
        send(.groupUpdate(id: groupID, name: name))
    }

    /// Deletes the group and all its items.
    func deleteGroup(_ groupID: String) {
        guard group(groupID) != nil else { return }
        send(.groupDelete(id: groupID))
        if collapsedGroups.remove(groupID) != nil { saveCollapsed() }
    }

    func moveGroups(fromOffsets source: IndexSet, toOffset destination: Int) {
        guard let from = source.first, groups.indices.contains(from),
              let position = ListOrdering.position(moving: from, to: destination, in: groups.map(\.position)) else { return }
        send(.groupUpdate(id: groups[from].id, position: position))
    }

    /// Checks every unchecked item in a group.
    func checkAll(inGroup groupID: String) {
        let unchecked = ListOrdering.sortedItems(list.items.filter { $0.groupID == groupID && !$0.isChecked })
        for item in unchecked { send(.itemCheck(id: item.id, checked: true)) }
    }

    // MARK: Lingering checked rows (local)

    /// Keeps `itemID` displayed in place (as if unchecked) until `releaseLingering` — call before checking it.
    func beginLingering(_ itemID: String) {
        guard lingeringIDs.insert(itemID).inserted else { return }
        rebuild()
    }

    /// Lets a lingering row move to its checked place (or disappear when completed items are hidden).
    func releaseLingering(_ itemID: String) {
        guard lingeringIDs.remove(itemID) != nil else { return }
        rebuild()
    }

    func isLingering(_ itemID: String) -> Bool { lingeringIDs.contains(itemID) }

    // MARK: Collapsing (local)

    func isCollapsed(_ groupID: String) -> Bool { collapsedGroups.contains(groupID) }

    func toggleCollapsed(_ groupID: String) {
        if collapsedGroups.remove(groupID) == nil { collapsedGroups.insert(groupID) }
        saveCollapsed()
    }

    // MARK: Internals

    private func send(_ kind: OpKind) {
        let op = PendingOp(kind: kind)
        ListReplay.apply(op, to: &list)
        unconfirmed.append(op)
        rebuild()
        opChannel.yield(op)
    }

    private func rebuild() {
        let sortedGroups = ListOrdering.sortedGroups(list.groups)
        let visibleItems = showCompleted ? list.items : list.items.filter { !displaysChecked($0) }
        let groupIDs = Set(sortedGroups.map(\.id))
        var byGroup: [String: [ListItem]] = Dictionary(uniqueKeysWithValues: sortedGroups.map { ($0.id, []) })
        var root: [ListItem] = []
        for item in visibleItems {
            if let groupID = item.groupID {
                if groupIDs.contains(groupID) { byGroup[groupID, default: []].append(item) }
            } else {
                root.append(item)
            }
        }
        for key in byGroup.keys { byGroup[key] = sortedForDisplay(byGroup[key] ?? []) }

        if groups != sortedGroups { groups = sortedGroups }
        let sortedRoot = sortedForDisplay(root)
        if rootItems != sortedRoot { rootItems = sortedRoot }
        if itemsByGroup != byGroup { itemsByGroup = byGroup }
    }

    /// Checked, and not lingering in its unchecked slot.
    private func displaysChecked(_ item: ListItem) -> Bool { item.isChecked && !lingeringIDs.contains(item.id) }

    /// `ListOrdering.sortedItems`, except lingering rows sort with the unchecked ones.
    private func sortedForDisplay(_ items: [ListItem]) -> [ListItem] {
        guard !lingeringIDs.isEmpty else { return ListOrdering.sortedItems(items) }
        return items.sorted { lhs, rhs in
            let l = displaysChecked(lhs), r = displaysChecked(rhs)
            if l != r { return !l }
            return (lhs.position, lhs.id) < (rhs.position, rhs.id)
        }
    }

    private func saveCollapsed() {
        let array = collapsedGroups.sorted()
        if let data = try? JSONEncoder().encode(array), let string = String(data: data, encoding: .utf8) {
            defaults.set(string, forKey: Keys.collapsedGroups)
        }
    }

    private static func loadCollapsed(_ defaults: UserDefaults) -> Set<String> {
        guard let string = defaults.string(forKey: Keys.collapsedGroups),
              let array = try? JSONDecoder().decode([String].self, from: Data(string.utf8)) else { return [] }
        return Set(array)
    }
}
