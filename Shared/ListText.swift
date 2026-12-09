import Foundation

/// Turns a pasted or shared plain-text list (from Notes, Reminders, markdown, a message…) into item texts, one per line.
///
/// Mirrors the server's plain-list mode (`extract_list_from_text` / `strip_list_marker` in
/// `server/src/shopping_server/recipes/sources.py`): same markers, same title rule, same space collapsing, URL lines kept
/// as items. Keep the two in step. Items are otherwise verbatim (no quantity parsing).
enum ListText {
    /// One item per non-empty line: trimmed, inner runs of spaces/tabs/no-break spaces collapsed, leading list markers (`- `, `• `,
    /// `- [ ] `, `☐`, `1. `, `2) `…) removed, repeatedly (`• ☐ Milk`). Lines holding only markers are skipped.
    static func items(from text: String) -> [String] {
        text.components(separatedBy: .newlines).compactMap { line in
            let item = collapseSpaces(stripMarkers(line))
            return item.isEmpty ? nil : item
        }
    }

    /// Splits off a title: when the first non-empty line ends with `:` or starts with `#` (after removing markdown
    /// bold/italics), it is the title, without the `#`s and `:`s around it, and `body` is the text after it. Otherwise
    /// `title` is nil and `body` is the whole text. A title line with nothing else in it (`#`) is dropped, title nil.
    static func title(from text: String) -> (title: String?, body: String) {
        let lines = text.components(separatedBy: .newlines)
        guard let index = lines.firstIndex(where: { !clean($0).isEmpty }) else { return (nil, text) }
        let first = stripMarkdown(clean(lines[index]))
        guard first.hasPrefix("#") || first.hasSuffix(":") else { return (nil, text) }

        let title = first.trimmingCharacters(in: CharacterSet(charactersIn: " #:\t"))
        let body = lines[(index + 1)...].joined(separator: "\n")
        return (title.isEmpty ? nil : title, body)
    }

    // MARK: Internals

    private static let space = #"[\s ]"#

    /// Notes' checklist attachments (U+FFFC), zero-width spaces/joiners, BOM.
    private static let invisible = try! NSRegularExpression(pattern: "[\u{FFFC}\u{200B}\u{200C}\u{200D}\u{2060}\u{FEFF}]")

    private static let marker = try! NSRegularExpression(pattern: "^(?:"
        + #"[-*+]\#(space)*\[[ xX✓✔]?\](?=\#(space)|$)"# // "- [ ] ", "- [x] ", "* [X] "
        + #"|\[[ xX✓✔]?\](?=\#(space)|$)"# // "[ ] ", "[x] "
        + #"|[-*+–—](?=\#(space)|$)"# // ASCII bullets and dashes need a space ("-5" is not a bullet)
        + "|[•◦▪▫‣⁃∙·○●■□▢◻◼☐☑☒✓✔✗✘]" // Unicode bullets and checkboxes, with or without a space
        + #"|\d{1,3}[.)](?=\#(space)|$)"# // "1. " / "1) " (not "1.5 kg")
        + #")\#(space)*"#)

    /// Spaces, tabs and no-break spaces (U+00A0), as the server's `_INNER_SPACES_RE`.
    private static let spaces = try! NSRegularExpression(pattern: "[\t \u{00A0}]+")
    private static let bold = try! NSRegularExpression(pattern: #"\*\*|__"#)
    private static let italicStar = try! NSRegularExpression(pattern: #"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])"#)
    private static let italicUnderscore = try! NSRegularExpression(pattern: #"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])"#)

    /// Without invisible characters, trimmed.
    private static func clean(_ line: String) -> String {
        replace(invisible, in: line, with: "").trimmingCharacters(in: .whitespaces)
    }

    /// Linear: matches anchored at a moving offset (`^` holds at the start of the search range) instead of re-slicing.
    private static func stripMarkers(_ line: String) -> String {
        let string = clean(line)
        let s = string as NSString
        var location = 0
        while let match = marker.firstMatch(in: string, options: .anchored,
                                            range: NSRange(location: location, length: s.length - location)),
              match.range.length > 0 {
            location = NSMaxRange(match.range)
            while location < s.length, let scalar = Unicode.Scalar(s.character(at: location)),
                  CharacterSet.whitespaces.contains(scalar) {
                location += 1
            }
        }
        return s.substring(from: location)
    }

    private static func collapseSpaces(_ text: String) -> String {
        replace(spaces, in: text, with: " ")
    }

    private static func stripMarkdown(_ text: String) -> String {
        var s = replace(bold, in: text, with: "")
        s = replace(italicStar, in: s, with: "$1")
        s = replace(italicUnderscore, in: s, with: "$1")
        return s.trimmingCharacters(in: .whitespaces)
    }

    private static func replace(_ regex: NSRegularExpression, in text: String, with template: String) -> String {
        regex.stringByReplacingMatches(in: text, range: NSRange(text.startIndex..., in: text), withTemplate: template)
    }
}
