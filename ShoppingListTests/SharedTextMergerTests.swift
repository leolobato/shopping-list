import Testing
@testable import ShoppingList

struct SharedTextMergerTests {
    @Test func attributedTextWithTheSameLinesIsDropped() {
        // Notes: the plain text has "1. " numbers, `attributedContentText` doesn't.
        let item = SharedItemText(attributed: "Milk\nEggs", plain: ["1. Milk\n2. Eggs"])
        #expect(SharedTextMerger.text(from: [item]) == "1. Milk\n2. Eggs")
        let bullets = SharedItemText(attributed: "Milk\nEggs", rich: ["•\tMilk\n•\tEggs"])
        #expect(SharedTextMerger.text(from: [bullets]) == "•\tMilk\n•\tEggs")
    }

    @Test func plainTextWinsOverRichTextInTheSameItem() {
        let item = SharedItemText(plain: ["Milk\nEggs"], rich: ["•\tMilk\n•\tEggs\n•\tExtra from HTML"])
        #expect(SharedTextMerger.text(from: [item]) == "Milk\nEggs")
        let blankPlain = SharedItemText(plain: [" \n"], rich: ["•\tMilk"])
        #expect(SharedTextMerger.text(from: [blankPlain]) == "•\tMilk")
    }

    @Test func repeatedLinesWithinATextAreKept() {
        let item = SharedItemText(attributed: "Milk\nMilk", plain: ["Milk\nMilk"])
        #expect(SharedTextMerger.text(from: [item]) == "Milk\nMilk")
        // "Milk" twice is not the same list as "Milk" once: the fuller text stays, alone.
        let fuller = SharedItemText(attributed: "Milk", plain: ["Milk\nMilk"])
        #expect(SharedTextMerger.text(from: [fuller]) == "Milk\nMilk")
    }

    @Test func aTextContainedInAnotherKeepsOnlyTheLongerOne() {
        // A title-only attributed text next to the full text: one text, so the share isn't a two-line list by accident.
        let title = SharedItemText(attributed: "Fluffy Pancakes", plain: ["Fluffy Pancakes\nhttps://example.com/p"])
        #expect(SharedTextMerger.text(from: [title]) == "Fluffy Pancakes\nhttps://example.com/p")
        let attributedIsFuller = SharedItemText(attributed: "Groceries:\nMilk\nEggs", plain: ["Milk\nEggs"])
        #expect(SharedTextMerger.text(from: [attributedIsFuller]) == "Groceries:\nMilk\nEggs")
    }

    @Test func differentTextsAreAllKept() {
        let item = SharedItemText(attributed: "Bread", plain: ["Milk\nEggs"])
        #expect(SharedTextMerger.text(from: [item]) == "Milk\nEggs\n\nBread")
        // Only an item's own attributed text is compared: separate items and providers are all kept.
        let items = [SharedItemText(plain: ["Milk"]), SharedItemText(attributed: "Eggs"), SharedItemText(plain: ["Milk"])]
        #expect(SharedTextMerger.text(from: items) == "Milk\n\nEggs\n\nMilk")
        #expect(SharedTextMerger.text(from: [SharedItemText(plain: ["Milk", "Milk"])]) == "Milk\n\nMilk")
        // The attributed text compares with the item's provider texts together.
        let split = SharedItemText(attributed: "Milk\nEggs", plain: ["Milk", "Eggs"])
        #expect(SharedTextMerger.text(from: [split]) == "Milk\n\nEggs")
    }

    @Test func nothingUsableIsNil() {
        #expect(SharedTextMerger.text(from: []) == nil)
        #expect(SharedTextMerger.text(from: [SharedItemText(attributed: "  ", plain: ["- \n☐"])]) == nil)
    }

    @Test func containsMatchesContiguousRunsOnly() {
        #expect(SharedTextMerger.contains(["a", "b", "c"], ["b", "c"]))
        #expect(SharedTextMerger.contains(["a", "b"], ["a", "b"]))
        #expect(!SharedTextMerger.contains(["a", "b", "c"], ["a", "c"]))
        #expect(!SharedTextMerger.contains(["a"], ["a", "a"]))
        #expect(!SharedTextMerger.contains(["a"], []))
    }
}
