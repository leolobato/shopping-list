import Foundation
import Testing
@testable import ShoppingList

struct ReplayTests {
    let base = ListSnapshot.sample(
        seq: 5,
        groups: [ListGroup(id: "g1", name: "Pancakes", position: 1)],
        items: [
            ListItem(id: "milk", text: "Milk", position: 1),
            ListItem(id: "eggs", text: "Eggs", position: 2, checkedAt: utc(2026, 12, 1, 9, 0, 0)),
            ListItem(id: "flour", groupID: "g1", text: "Flour", note: "2 cups", position: 1),
            ListItem(id: "sugar", groupID: "g1", text: "Sugar", position: 2, checkedAt: utc(2026, 12, 1, 9, 0, 0)),
        ]
    )

    private func op(_ kind: OpKind, at date: Date = utc(2026, 12, 9, 12, 0, 0)) -> PendingOp {
        PendingOp(kind: kind, createdAt: date)
    }

    @Test func createAppendsAndIsIdempotent() {
        let create = op(.itemCreate(id: "bread", text: "Bread", groupID: "g1", position: 3))
        let once = ListReplay.replay([create], on: base)
        #expect(once.items.count == 5)
        #expect(once.items.last == ListItem(id: "bread", groupID: "g1", text: "Bread", position: 3, updatedAt: create.createdAt))
        // Replaying an op the server already applied (now in the snapshot) changes nothing.
        #expect(ListReplay.replay([create], on: once) == once)
    }

    @Test func createWithoutPositionAppendsInItsSection() {
        let result = ListReplay.replay([op(.itemCreate(id: "x", text: "X"))], on: base)
        #expect(result.items.first { $0.id == "x" }?.position == 3) // root max is 2
    }

    @Test func createInMissingGroupIsDropped() {
        let result = ListReplay.replay([op(.itemCreate(id: "x", text: "X", groupID: "gone"))], on: base)
        #expect(result == base)
    }

    @Test func createInGroupCreatedEarlierInQueue() {
        let ops = [
            op(.groupCreate(id: "g2", name: "BBQ", position: 2)),
            op(.itemCreate(id: "x", text: "Charcoal", groupID: "g2", position: 1)),
        ]
        let result = ListReplay.replay(ops, on: base)
        #expect(result.groups.map(\.id) == ["g1", "g2"])
        #expect(result.items.first { $0.id == "x" }?.groupID == "g2")
    }

    @Test func updateTextAndNote() {
        var result = ListReplay.replay([op(.itemUpdate(id: "flour", text: "Bread flour"))], on: base)
        var flour = result.items.first { $0.id == "flour" }
        #expect(flour?.text == "Bread flour")
        #expect(flour?.note == "2 cups") // note kept

        result = ListReplay.replay([op(.itemUpdate(id: "flour", note: .clear))], on: base)
        flour = result.items.first { $0.id == "flour" }
        #expect(flour?.text == "Flour")
        #expect(flour?.note == nil)

        result = ListReplay.replay([op(.itemUpdate(id: "milk", note: .set("oat")))], on: base)
        #expect(result.items.first { $0.id == "milk" }?.note == "oat")
    }

    @Test func checkKeepsOriginalTimestampAndUncheckClears() {
        let checkAgain = op(.itemCheck(id: "eggs", checked: true))
        let result = ListReplay.replay([checkAgain], on: base)
        #expect(result.items.first { $0.id == "eggs" }?.checkedAt == utc(2026, 12, 1, 9, 0, 0))

        let check = op(.itemCheck(id: "milk", checked: true))
        let checked = ListReplay.replay([check], on: base)
        #expect(checked.items.first { $0.id == "milk" }?.checkedAt == check.createdAt)

        let unchecked = ListReplay.replay([op(.itemCheck(id: "eggs", checked: false))], on: base)
        #expect(unchecked.items.first { $0.id == "eggs" }?.isChecked == false)
    }

    @Test func moveBetweenSections() {
        let toRoot = ListReplay.replay([op(.itemMove(id: "flour", groupID: nil, position: 10))], on: base)
        let flour = toRoot.items.first { $0.id == "flour" }
        #expect(flour?.groupID == nil)
        #expect(flour?.position == 10)

        let toMissing = ListReplay.replay([op(.itemMove(id: "milk", groupID: "gone", position: 1))], on: base)
        #expect(toMissing == base)
    }

    @Test func missingTargetsAreNoops() {
        let ops: [PendingOp] = [
            op(.itemUpdate(id: "nope", text: "X")),
            op(.itemCheck(id: "nope", checked: true)),
            op(.itemMove(id: "nope", groupID: nil, position: 1)),
            op(.itemDelete(id: "nope")),
            op(.groupUpdate(id: "nope", name: "X")),
            op(.groupDelete(id: "nope")),
        ]
        #expect(ListReplay.replay(ops, on: base) == base)
    }

    @Test func deleteItem() {
        let result = ListReplay.replay([op(.itemDelete(id: "milk")), op(.itemDelete(id: "milk"))], on: base)
        #expect(!result.items.contains { $0.id == "milk" })
        #expect(result.items.count == 3)
    }

    @Test func groupDeleteCascadesItems() {
        let result = ListReplay.replay([op(.groupDelete(id: "g1"))], on: base)
        #expect(result.groups.isEmpty)
        #expect(result.items.map(\.id) == ["milk", "eggs"])
    }

    @Test func groupCreateAndUpdate() {
        let result = ListReplay.replay([
            op(.groupCreate(id: "g2", name: "BBQ")),
            op(.groupCreate(id: "g2", name: "Duplicate")),
            op(.groupUpdate(id: "g2", name: "Barbecue")),
            op(.groupUpdate(id: "g1", position: 5)),
        ], on: base)
        #expect(result.groups.count == 2)
        #expect(result.groups.first { $0.id == "g2" }?.name == "Barbecue")
        #expect(result.groups.first { $0.id == "g2" }?.position == 2)
        #expect(result.groups.first { $0.id == "g1" }?.position == 5)
    }

    @Test func clearCompletedRemovesOnlyListedCheckedItems() {
        // "milk" is listed but unchecked (someone unchecked it meanwhile): it stays. "sugar" is checked but not listed: stays.
        let result = ListReplay.replay([op(.clearCompleted(ids: ["eggs", "milk"]))], on: base)
        #expect(result.items.map(\.id) == ["milk", "flour", "sugar"])
    }

    @Test func replayAppliesInOrder() {
        let result = ListReplay.replay([
            op(.itemCreate(id: "x", text: "X", position: 5)),
            op(.itemCheck(id: "x", checked: true)),
            op(.itemUpdate(id: "x", text: "Y")),
            op(.itemDelete(id: "x")),
            op(.itemCreate(id: "x", text: "Z", position: 6)),
        ], on: base)
        let x = result.items.first { $0.id == "x" }
        #expect(x?.text == "Z")
        #expect(x?.isChecked == false)
    }
}

struct OrderingTests {
    @Test func appendIsMaxPlusOne() {
        #expect(ListOrdering.appendPosition([]) == 1)
        #expect(ListOrdering.appendPosition([3, 1, 2]) == 4)
        #expect(ListOrdering.appendPosition([-2.5]) == -1.5)
    }

    @Test func insertUsesMidpoint() {
        let positions: [Double] = [1, 2, 4]
        #expect(ListOrdering.position(insertingAt: 0, in: positions) == 0)
        #expect(ListOrdering.position(insertingAt: 1, in: positions) == 1.5)
        #expect(ListOrdering.position(insertingAt: 2, in: positions) == 3)
        #expect(ListOrdering.position(insertingAt: 3, in: positions) == 5)
        #expect(ListOrdering.position(insertingAt: 0, in: []) == 1)
    }

    @Test func moveFollowsOnMoveSemantics() {
        let positions: [Double] = [1, 2, 3, 4]
        // Move the first row to the end.
        #expect(ListOrdering.position(moving: 0, to: 4, in: positions) == 5)
        // Move the last row to the top.
        #expect(ListOrdering.position(moving: 3, to: 0, in: positions) == 0)
        // Move row 0 between rows 2 and 3 (destination 3 = before the row at index 3).
        #expect(ListOrdering.position(moving: 0, to: 3, in: positions) == 3.5)
        // Move row 3 between rows 0 and 1.
        #expect(ListOrdering.position(moving: 3, to: 1, in: positions) == 1.5)
        // Dropping in place does nothing.
        #expect(ListOrdering.position(moving: 1, to: 1, in: positions) == nil)
        #expect(ListOrdering.position(moving: 1, to: 2, in: positions) == nil)
    }

    @Test func sortsUncheckedFirstThenByPositionThenID() {
        let checked = utc(2026, 12, 1, 0, 0, 0)
        let items = [
            ListItem(id: "c", text: "", position: 1, checkedAt: checked),
            ListItem(id: "b", text: "", position: 2),
            ListItem(id: "a2", text: "", position: 1),
            ListItem(id: "a1", text: "", position: 1),
            ListItem(id: "d", text: "", position: 0, checkedAt: checked),
        ]
        #expect(ListOrdering.sortedItems(items).map(\.id) == ["a1", "a2", "b", "d", "c"])
    }

    @Test func sortsGroupsByPositionThenID() {
        let groups = [ListGroup(id: "b", name: "", position: 1), ListGroup(id: "a", name: "", position: 1), ListGroup(id: "c", name: "", position: 0)]
        #expect(ListOrdering.sortedGroups(groups).map(\.id) == ["c", "a", "b"])
    }
}
