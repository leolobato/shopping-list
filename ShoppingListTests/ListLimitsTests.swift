import Testing
@testable import ShoppingList

struct ListLimitsTests {
    @Test func acceptsInputWithinTheLimits() {
        let name = String(repeating: "n", count: ListLimits.groupName)
        let item = String(repeating: "i", count: ListLimits.itemText)
        #expect(ListLimits.problem(groupName: name, items: [item, "Milk"]) == nil)
        #expect(ListLimits.problem(groupName: "", items: []) == nil)
        // Surrounding whitespace doesn't count, as on the server.
        #expect(ListLimits.problem(groupName: "  \(name)\n", items: [" \(item) "]) == nil)
    }

    @Test func namesATooLongName() {
        let name = String(repeating: "n", count: ListLimits.groupName + 1)
        #expect(ListLimits.problem(groupName: name, items: ["Milk"]) == "Name is too long (max 200 characters)")
    }

    @Test func namesTheFirstTooLongItemByItsStart() {
        let long = "Pasted paragraph that never ends " + String(repeating: "x", count: ListLimits.itemText)
        let other = String(repeating: "y", count: ListLimits.itemText + 1)
        #expect(
            ListLimits.problem(groupName: "Groceries", items: ["Milk", long, other])
                == "“Pasted paragraph that never en…” is too long (max 500 characters)"
        )
    }

    @Test func countsCodePointsLikeTheServer() {
        // 👍🏽 is one Character but two code points: 200 of them are 400 code points to the server.
        let thumbs = String(repeating: "👍🏽", count: 101)
        #expect(ListLimits.length(thumbs) == 202)
        #expect(ListLimits.problem(groupName: thumbs, items: []) != nil)
    }

    @Test func truncatesToTheLimitWithoutSplittingCharacters() {
        #expect(ListLimits.truncated("  Milk  ", to: 500) == "Milk")
        #expect(ListLimits.truncated(String(repeating: "a", count: 510), to: 500).count == 500)
        // 3 code points fit: one 👍🏽 (2) and "a" (1), never half an emoji.
        #expect(ListLimits.truncated("👍🏽a👍🏽", to: 3) == "👍🏽a")
        #expect(ListLimits.truncated("a👍🏽", to: 2) == "a")
        #expect(ListLimits.truncated("abc def", to: 4) == "abc") // trailing space trimmed
    }
}
