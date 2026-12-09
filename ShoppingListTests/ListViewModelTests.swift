import Foundation
import Testing
@testable import ShoppingList

@MainActor
struct ListViewModelTests {
    let api: FakeAPI
    let store: ListStore
    let defaults: UserDefaults

    init() async throws {
        let checked = utc(2026, 12, 1, 9, 0, 0)
        api = FakeAPI(list: .sample(
            seq: 1,
            groups: [
                ListGroup(id: "g2", name: "Hardware", position: 2),
                ListGroup(id: "g1", name: "Pancakes", position: 1),
            ],
            items: [
                ListItem(id: "milk", text: "Milk", position: 1),
                ListItem(id: "eggs", text: "Eggs", position: 2, checkedAt: checked),
                ListItem(id: "bread", text: "Bread", position: 3),
                ListItem(id: "flour", groupID: "g1", text: "Flour", position: 1),
                ListItem(id: "sugar", groupID: "g1", text: "Sugar", position: 2, checkedAt: checked),
            ]
        ))
        store = ListStore(directory: makeTempDirectory(), api: api)
        try await store.refresh()
        defaults = UserDefaults(suiteName: "ListViewModelTests-\(UUID().uuidString)")!
    }

    private func makeModel() async -> ListViewModel {
        let model = ListViewModel(store: store, defaults: defaults)
        model.start()
        // Wait for the first store emission.
        for _ in 0..<100 where model.groups.isEmpty { await Task.yield() }
        return model
    }

    @Test func publishesSortedSectionsHidingCompleted() async {
        let model = await makeModel()
        #expect(model.groups.map(\.id) == ["g1", "g2"])
        #expect(model.rootItems.map(\.id) == ["milk", "bread"])
        #expect(model.itemsByGroup["g1"]?.map(\.id) == ["flour"])
        #expect(model.itemsByGroup["g2"] == []) // empty group still listed

        model.showCompleted = true
        #expect(model.rootItems.map(\.id) == ["milk", "bread", "eggs"]) // checked after unchecked
        #expect(model.itemsByGroup["g1"]?.map(\.id) == ["flour", "sugar"])
        #expect(defaults.bool(forKey: ListViewModel.Keys.showCompleted))

        let second = ListViewModel(store: store, defaults: defaults)
        #expect(second.showCompleted)
    }

    @Test func addItemAppendsWithClientIDAndMaxPlusOne() async throws {
        let model = await makeModel()
        let id = try #require(model.addItem("  Butter  "))
        #expect(id == id.lowercased())
        #expect(UUID(uuidString: id) != nil)
        // Visible immediately, before the store round-trip.
        let butter = try #require(model.rootItems.last)
        #expect(butter.text == "Butter")
        #expect(butter.position == 4) // max over the section, including the checked "eggs" (2) and "bread" (3)

        let inGroup = try #require(model.addItem("Baking powder", groupID: "g1"))
        #expect(model.item(inGroup)?.position == 3)
        #expect(model.addItem("   ") == nil)
        #expect(model.addItem("X", groupID: "missing") == nil)

        await model.waitForOpsToReachStore()
        let pending = await store.pending.map(\.kind)
        #expect(pending == [
            .itemCreate(id: id, text: "Butter", note: nil, groupID: nil, position: 4),
            .itemCreate(id: inGroup, text: "Baking powder", note: nil, groupID: "g1", position: 3),
        ])
    }

    @Test func addItemAfterAnotherUsesMidpoint() async throws {
        let model = await makeModel()
        let id = try #require(model.addItem("Butter", afterItemID: "milk"))
        #expect(model.item(id)?.position == 2) // between milk (1) and bread (3) among unchecked-first order
        #expect(model.rootItems.map(\.id) == ["milk", id, "bread"])

        // After the last unchecked row: the checked "eggs" (position 2) is ignored, so this is last + 1.
        let last = try #require(model.addItem("Jam", afterItemID: "bread"))
        #expect(model.item(last)?.position == 4)
        #expect(model.rootItems.map(\.id) == ["milk", id, "bread", last])
    }

    @Test func reorderWithinSectionUsesMidpoint() async throws {
        let model = await makeModel()
        model.moveItems(inGroup: nil, fromOffsets: IndexSet(integer: 1), toOffset: 0) // bread above milk
        #expect(model.rootItems.map(\.id) == ["bread", "milk"])
        #expect(model.item("bread")?.position == 0)

        model.move("milk", toGroup: "g2")
        #expect(model.item("milk")?.groupID == "g2")
        #expect(model.item("milk")?.position == 1)
        #expect(model.itemsByGroup["g2"]?.map(\.id) == ["milk"])
    }

    @Test func reorderWithCompletedShownIgnoresCheckedRows() async throws {
        let model = await makeModel()
        model.showCompleted = true
        #expect(model.rootItems.map(\.id) == ["milk", "bread", "eggs"]) // positions 1, 3, 2 (eggs checked)

        // Drag milk to the very end (below the checked eggs): it becomes the last unchecked row.
        model.moveItems(inGroup: nil, fromOffsets: IndexSet(integer: 0), toOffset: 3)
        #expect(model.item("milk")?.position == 4)
        #expect(model.rootItems.map(\.id) == ["bread", "milk", "eggs"])

        // Drag bread between milk and eggs (destination 2): still after milk among unchecked rows.
        model.moveItems(inGroup: nil, fromOffsets: IndexSet(integer: 0), toOffset: 2)
        #expect(model.item("bread")?.position == 5)
        #expect(model.rootItems.map(\.id) == ["milk", "bread", "eggs"])
    }

    @Test func toggleRenameNoteAndDelete() async throws {
        let model = await makeModel()
        model.toggle("milk")
        #expect(model.item("milk")?.isChecked == true)
        #expect(!model.rootItems.contains { $0.id == "milk" })

        model.rename("bread", to: "Sourdough")
        #expect(model.item("bread")?.text == "Sourdough")
        model.updateNote("bread", to: "sliced")
        #expect(model.item("bread")?.note == "sliced")
        model.updateNote("bread", to: "  ")
        #expect(model.item("bread")?.note == nil)
        model.rename("bread", to: "")
        #expect(model.item("bread") == nil)

        await model.waitForOpsToReachStore()
        let types = await store.pending.map(\.kind.type)
        #expect(types == ["item.check", "item.update", "item.update", "item.update", "item.delete"])
        let notes = await store.pending.compactMap { op -> FieldUpdate<String>? in
            if case let .itemUpdate(_, _, note) = op.kind { return note }
            return nil
        }
        #expect(notes == [.keep, .set("sliced"), .clear])
    }

    @Test func clearCompletedSendsOnlyVisibleCheckedIDs() async throws {
        let model = await makeModel()
        model.showCompleted = true
        // The user saw eggs (checked), milk (unchecked) and sugar (checked)… but not some other id.
        model.clearCompleted(visibleIDs: ["eggs", "milk", "unknown"])
        #expect(model.item("eggs") == nil)
        #expect(model.item("milk") != nil)
        #expect(model.item("sugar") != nil) // checked but not in the visible ids

        await model.waitForOpsToReachStore()
        #expect(await store.pending.map(\.kind) == [.clearCompleted(ids: ["eggs"])])

        // Nothing checked among the visible ids → no op.
        model.clearCompleted(visibleIDs: ["milk"])
        await model.waitForOpsToReachStore()
        #expect(await store.pending.count == 1)
    }

    @Test func visibleCheckedIDsFollowShowCompleted() async {
        let model = await makeModel()
        #expect(model.visibleCheckedIDs.isEmpty)
        model.showCompleted = true
        #expect(Set(model.visibleCheckedIDs) == ["eggs", "sugar"])
    }

    @Test func groupIntents() async throws {
        let model = await makeModel()
        let id = try #require(model.createGroup("BBQ"))
        #expect(model.groups.map(\.id) == ["g1", "g2", id])
        #expect(model.group(id)?.position == 3)

        model.renameGroup(id, to: "Barbecue")
        #expect(model.group(id)?.name == "Barbecue")

        model.checkAll(inGroup: "g1")
        #expect(model.itemsByGroup["g1"] == [])
        #expect(model.groups.contains { $0.id == "g1" }) // group stays when all checked

        model.toggleCollapsed("g1")
        #expect(model.isCollapsed("g1"))
        let reloaded = ListViewModel(store: store, defaults: defaults)
        #expect(reloaded.collapsedGroups == ["g1"])

        model.deleteGroup("g1")
        #expect(!model.groups.contains { $0.id == "g1" })
        #expect(model.item("flour") == nil)
        #expect(!model.isCollapsed("g1"))

        model.moveGroups(fromOffsets: IndexSet(integer: 1), toOffset: 0) // Barbecue above Hardware
        #expect(model.groups.map(\.id) == [id, "g2"])

        await model.waitForOpsToReachStore()
        let types = await store.pending.map(\.kind.type)
        #expect(types == ["group.create", "group.update", "item.check", "group.delete", "group.update"])
    }

    @Test func createGroupNamedWithItemsSendsGroupThenItemsInOrder() async throws {
        let model = await makeModel()
        let id = model.createGroup(named: "  Pasta night ", items: ["Spaghetti", "  ", "Tomatoes", "Basil"])
        #expect(model.groups.map(\.id) == ["g1", "g2", id])
        #expect(model.group(id)?.name == "Pasta night")
        #expect(model.items(inGroup: id).map(\.text) == ["Spaghetti", "Tomatoes", "Basil"])

        await model.waitForOpsToReachStore()
        let kinds = await store.pending.map(\.kind)
        #expect(kinds.count == 4)
        #expect(kinds.first == .groupCreate(id: id, name: "Pasta night", position: 3))
        let created = kinds.dropFirst().compactMap { kind -> (String, String?, Double?)? in
            if case let .itemCreate(_, text, _, groupID, position) = kind { return (text, groupID, position) }
            return nil
        }
        #expect(created.map(\.0) == ["Spaghetti", "Tomatoes", "Basil"])
        #expect(created.allSatisfy { $0.1 == id })
        #expect(created.map(\.2) == [1, 2, 3])
    }

    @Test func createGroupNamedWithBlankNameUsesNewList() async {
        let model = await makeModel()
        let id = model.createGroup(named: "  ", items: [])
        #expect(model.group(id)?.name == "New List")
        #expect(model.items(inGroup: id).isEmpty)
    }

    @Test func createGroupNamedCutsOversizedInputToTheServerLimits() async {
        let model = await makeModel()
        let id = model.createGroup(named: String(repeating: "n", count: 250), items: [String(repeating: "i", count: 600)])
        #expect(model.group(id)?.name.count == ListLimits.groupName)
        #expect(model.items(inGroup: id).map(\.text.count) == [ListLimits.itemText])
    }

    @Test func opsReachStoreInOrderAndCallOnLocalChange() async throws {
        var changes = 0
        let model = ListViewModel(store: store, defaults: defaults, onLocalChange: { changes += 1 })
        model.start()
        for _ in 0..<100 where model.groups.isEmpty { await Task.yield() }

        let id = try #require(model.addItem("A"))
        model.toggle(id)
        model.rename(id, to: "B")
        model.delete(id)
        await model.waitForOpsToReachStore()
        #expect(await store.pending.map(\.kind.type) == ["item.create", "item.check", "item.update", "item.delete"])
        #expect(changes == 4)
        #expect(model.item(id) == nil)
    }

    @Test func lingeringCheckedRowStaysInPlaceUntilReleased() async throws {
        let model = await makeModel()
        model.beginLingering("milk")
        model.setChecked("milk", true)
        #expect(model.item("milk")?.isChecked == true)
        #expect(model.rootItems.map(\.id) == ["milk", "bread"]) // still shown, in its unchecked slot
        #expect(model.visibleCheckedIDs == ["milk"])

        model.releaseLingering("milk")
        #expect(model.rootItems.map(\.id) == ["bread"])
        #expect(!model.isLingering("milk"))

        model.showCompleted = true
        model.beginLingering("bread")
        model.setChecked("bread", true)
        #expect(model.rootItems.map(\.id) == ["bread", "milk", "eggs"]) // lingering row stays above the checked ones
        model.releaseLingering("bread")
        #expect(model.rootItems.map(\.id) == ["milk", "eggs", "bread"]) // checked rows by position
    }

    @Test func refreshFetchesServerChanges() async throws {
        let model = await makeModel()
        await api.externalWrite(.itemCreate(id: "jam", text: "Jam", note: nil, groupID: nil, position: 10))
        #expect(await model.refresh())
        for _ in 0..<100 where !model.rootItems.contains(where: { $0.id == "jam" }) { await Task.yield() }
        #expect(model.rootItems.map(\.id) == ["milk", "bread", "jam"])

        await api.setFetchError(.network(code: -1009, message: "offline"))
        #expect(await model.refresh() == false)
    }
}
