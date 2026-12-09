import Testing
@testable import ShoppingList

struct ListTextTests {
    @Test func splitsLinesTrimsAndDropsEmpties() {
        let text = "  Milk \n\n\tEggs\r\nSourdough bread\n   \n"
        #expect(ListText.items(from: text) == ["Milk", "Eggs", "Sourdough bread"])
        #expect(ListText.items(from: "") == [])
        #expect(ListText.items(from: "\n \n") == [])
    }

    @Test(arguments: [
        "- ", "* ", "• ", "◦ ", "▪ ", "– ", "▢ ", "☐ ", "☑ ", "✓ ", "✔ ",
        "- [ ] ", "- [x] ", "- [X] ", "[ ] ", "[x] ", "[X] ",
        "1. ", "2) ", "10. ", "12)  ",
        // Beyond the basic set, as on the server.
        "+ ", "— ", "* [ ] ", "[✓] ", "☒ ", "•", "☐",
    ])
    func stripsListMarkers(marker: String) {
        #expect(ListText.items(from: "\(marker)Flour") == ["Flour"])
        #expect(ListText.items(from: "   \(marker)Flour  ") == ["Flour"])
    }

    @Test func skipsMarkerOnlyLines() {
        let text = "-\n- \n•\n- [ ]\n[x]\n1.\n2)\n☐ \nButter"
        #expect(ListText.items(from: text) == ["Butter"])
    }

    @Test func keepsTextThatOnlyLooksLikeAMarker() {
        #expect(ListText.items(from: "1.5 kg flour") == ["1.5 kg flour"])
        #expect(ListText.items(from: "2 eggs") == ["2 eggs"])
        #expect(ListText.items(from: "-5% coupon") == ["-5% coupon"])
        #expect(ListText.items(from: "*special* cheese") == ["*special* cheese"])
        #expect(ListText.items(from: "[optional] chives") == ["[optional] chives"])
        #expect(ListText.items(from: "1234. Main St") == ["1234. Main St"]) // numbers are 1-3 digits
    }

    @Test func stripsStackedMarkersInvisiblesAndExtraSpaces() {
        #expect(ListText.items(from: "• ☐ Milk") == ["Milk"])
        #expect(ListText.items(from: "1. - [ ] Eggs") == ["Eggs"])
        // Notes checklists copy as U+FFFC attachments; zero-width spaces and BOMs are dropped too.
        #expect(ListText.items(from: "\u{FFFC}Milk\n\u{FEFF}\u{200B}Eggs\n\u{FFFC}") == ["Milk", "Eggs"])
        #expect(ListText.items(from: "-\u{00A0}Butter") == ["Butter"])
        #expect(ListText.items(from: "Red   \t onions") == ["Red onions"])
        // No-break spaces (U+00A0, common in text copied from web pages) collapse too, as on the server.
        #expect(ListText.items(from: "Red \u{00A0} onions\n\u{00A0}Leeks\u{00A0}") == ["Red onions", "Leeks"])
    }

    @Test func keepsQuantitiesVerbatim() {
        let text = "- 200 g butter (soft)\n• 2 x 400 g tins tomatoes"
        #expect(ListText.items(from: text) == ["200 g butter (soft)", "2 x 400 g tins tomatoes"])
    }

    @Test func notesStyleChecklist() {
        let text = """
        Groceries:
        - [ ] Milk
        - [x] Eggs
        • Bread
        1) Apples
        """
        let (title, body) = ListText.title(from: text)
        #expect(title == "Groceries")
        #expect(ListText.items(from: body) == ["Milk", "Eggs", "Bread", "Apples"])
    }

    @Test func titleFromHashOrColon() {
        #expect(ListText.title(from: "# Pasta night\nSpaghetti").title == "Pasta night")
        #expect(ListText.title(from: "## Pasta night:\nSpaghetti").title == "Pasta night")
        #expect(ListText.title(from: "\n  Ingredients:  \nFlour").title == "Ingredients")
        #expect(ListText.title(from: "\n  Ingredients:  \nFlour").body == "Flour")
        #expect(ListText.items(from: ListText.title(from: "#Party\n- Cake\n- Candles").body) == ["Cake", "Candles"])
    }

    @Test func noTitleWhenFirstLineIsAnItem() {
        let text = "Milk\nIngredients:\n# Eggs"
        let (title, body) = ListText.title(from: text)
        #expect(title == nil)
        #expect(body == text)
        // Later lines are items, kept verbatim.
        #expect(ListText.items(from: body) == ["Milk", "Ingredients:", "# Eggs"])
    }

    @Test func titleIgnoresMarkdownEmphasis() {
        #expect(ListText.title(from: "**Groceries:**\nMilk").title == "Groceries")
        #expect(ListText.title(from: "_Party_:\nCake").title == "Party")
        // A marker on the first line stays part of the title (as on the server).
        #expect(ListText.title(from: "- Groceries:\nMilk").title == "- Groceries")
    }

    @Test func emptyTitleLineIsDroppedWithoutATitle() {
        let (title, body) = ListText.title(from: "#\nMilk")
        #expect(title == nil)
        #expect(ListText.items(from: body) == ["Milk"])
        #expect(ListText.title(from: "").title == nil)
        #expect(ListText.title(from: "Shopping:").title == "Shopping")
        #expect(ListText.title(from: "Shopping:").body == "")
    }

    @Test func keepsURLLinesAsItems() {
        #expect(ListText.items(from: "Milk\nhttps://example.com/a") == ["Milk", "https://example.com/a"])
    }
}
