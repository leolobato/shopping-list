import Foundation

/// The server's length limits for what the app sends (`Name` and `Text` in `server/src/shopping_server/schemas/ops.py`),
/// counted the way the server counts them: Unicode code points, after trimming whitespace. An op over a limit is rejected
/// by the server, so input is checked (or cut) before it becomes an op.
enum ListLimits {
    /// Group names.
    static let groupName = 200
    /// Item texts.
    static let itemText = 500

    /// Length as the server measures it.
    static func length(_ text: String) -> Int {
        text.trimmingCharacters(in: .whitespacesAndNewlines).unicodeScalars.count
    }

    /// `text` trimmed and, when longer than `limit`, cut to fit, dropping whole characters (an emoji is never split).
    static func truncated(_ text: String, to limit: Int) -> String {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard text.unicodeScalars.count > limit else { return text }
        var result = ""
        var count = 0
        for character in text {
            count += character.unicodeScalars.count
            if count > limit { break }
            result.append(character)
        }
        return result.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Why a group with this name and these items can't be created, for the "New Group from Text" sheet; nil when it
    /// can. Only the first offending item is named, by its first 30 characters.
    static func problem(groupName name: String, items: [String]) -> String? {
        if length(name) > groupName {
            return "Name is too long (max \(groupName) characters)"
        }
        if let item = items.first(where: { length($0) > itemText }) {
            let trimmed = item.trimmingCharacters(in: .whitespacesAndNewlines)
            return "“\(trimmed.prefix(30))…” is too long (max \(itemText) characters)"
        }
        return nil
    }
}
