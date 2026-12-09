import Foundation
import UIKit
import UniformTypeIdentifiers

// MARK: - Shared input

/// Everything the Share Extension collected from the host app's item providers (plan 9.1, D9): the server picks the best
/// source (Paprika file > text > URL), so the extension forwards all of it.
struct RecipeShareInput: Sendable, Equatable {
    struct File: Sendable, Equatable {
        var name: String
        var data: Data
    }

    /// Per-file cap applied while loading providers.
    static let maxFileBytes = 10 * 1024 * 1024
    /// The server's whole-request cap (`MAX_PAYLOAD_BYTES`); anything bigger is answered with 413.
    static let maxTotalBytes = 15 * 1024 * 1024

    var text: String?
    var url: String?
    var files: [File]

    init(text: String? = nil, url: String? = nil, files: [File] = []) {
        self.text = text
        self.url = url
        self.files = files
    }

    var isEmpty: Bool {
        (text?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true)
            && (url?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true)
            && files.isEmpty
    }

    var totalBytes: Int {
        (text?.utf8.count ?? 0) + (url?.utf8.count ?? 0) + files.reduce(0) { $0 + $1.data.count }
    }

    /// `multipart/form-data` parts for `recipes/parse` / `recipes/import`: `text`, `url`, repeated `file`, plus optional
    /// `op_id` / `group_id` form fields (read by the server's raw import for idempotency).
    func multipartParts(opID: String? = nil, groupID: String? = nil) -> [MultipartPart] {
        var parts: [MultipartPart] = []
        if let text, !text.isEmpty { parts.append(.text(text)) }
        if let url, !url.isEmpty { parts.append(.url(url)) }
        for file in files { parts.append(.file(file.data, fileName: file.name)) }
        if let opID { parts.append(.field("op_id", opID)) }
        if let groupID { parts.append(.field("group_id", groupID)) }
        return parts
    }
}

// MARK: - Shared text

/// The text of one shared `NSExtensionItem`, as the Share Extension found it.
struct SharedItemText: Sendable, Equatable {
    /// The item's `attributedContentText` (e.g. a note's or a selection's text), often the same text as a provider's.
    var attributed: String?
    /// Plain-text (`public.plain-text`) representations from the item's providers.
    var plain: [String] = []
    /// Rich text (RTF, RTFD, HTML) converted to plain text, from providers that had no plain text.
    var rich: [String] = []
}

/// Joins the shared items' texts into the single `text` sent to the server, without saying the same thing twice.
///
/// Per item, one provider representation: the plain texts when there are any, else the converted rich texts. Next to
/// them the item's `attributedContentText` is usually the same text again, perhaps with different bullets ("•\t",
/// "1. " or none), so the two are compared as `ListText.items` line lists: when one's lines are a run within the
/// other's (equal included), only the longer one is kept (the provider's when equal); when they differ, both are.
/// Repeated lines within a text are kept.
enum SharedTextMerger {
    static func text(from items: [SharedItemText]) -> String? {
        var texts: [String] = []
        for item in items {
            let hasPlain = item.plain.contains { !ListText.items(from: $0).isEmpty }
            var chosen = (hasPlain ? item.plain : item.rich).filter { !ListText.items(from: $0).isEmpty }
            if let attributed = item.attributed {
                let attributedLines = ListText.items(from: attributed)
                let providerLines = ListText.items(from: chosen.joined(separator: "\n"))
                if attributedLines.isEmpty || contains(providerLines, attributedLines) {
                    // Nothing new in it.
                } else if contains(attributedLines, providerLines) {
                    chosen = [attributed]
                } else {
                    chosen.append(attributed)
                }
            }
            texts += chosen
        }
        return texts.isEmpty ? nil : texts.joined(separator: "\n\n")
    }

    /// True when `part` occurs in `lines` as a contiguous run, in order.
    static func contains(_ lines: [String], _ part: [String]) -> Bool {
        guard !part.isEmpty, part.count <= lines.count else { return false }
        return (0...(lines.count - part.count)).contains { start in
            lines[start..<(start + part.count)].elementsEqual(part)
        }
    }
}

// MARK: - Rich text

/// Plain text from a rich-text share. Notes' "Send a Copy" and some other apps may offer only RTF, RTFD or HTML (no
/// `public.plain-text`), and the server needs lines of text: list bullets become "•\t", which it strips.
enum RichTextConverter {
    /// Rich text is converted in memory; anything larger is not a shopping list.
    static let maxBytes = 2 * 1024 * 1024

    /// Rich-text types the Share Extension tries, in order, when a provider has no plain text.
    static let types: [UTType] = [.rtf, .flatRTFD, .html]

    /// Must run on the main thread (the HTML importer uses WebKit).
    @MainActor
    static func plainText(from data: Data, type: UTType) -> String? {
        guard !data.isEmpty, data.count <= maxBytes else { return nil }
        let documentType: NSAttributedString.DocumentType
        if type.conforms(to: .html) {
            documentType = .html
        } else if type.conforms(to: .flatRTFD) || type.conforms(to: .rtfd) {
            documentType = .rtfd
        } else if type.conforms(to: .rtf) {
            documentType = .rtf
        } else {
            return nil
        }
        var options: [NSAttributedString.DocumentReadingOptionKey: Any] = [.documentType: documentType]
        if documentType == .html {
            options[.characterEncoding] = String.Encoding.utf8.rawValue
        }
        guard let attributed = try? NSAttributedString(data: data, options: options, documentAttributes: nil) else {
            return nil
        }
        let text = attributed.string.trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }
}

// MARK: - Outbox

/// One `outbox/*.json` file written by the Share Extension when the server can't be reached (D8), drained by the app's
/// `SyncCoordinator`. Two shapes, both carrying the share's client-generated `op_id` / `group_id` (so a retry of an
/// import that actually reached the server is a duplicate, not a second group):
/// - **raw** `{op_id, group_id, text?, url?, files:[{name, data_b64}]}`: parsing never succeeded; the drain sends it as
///   multipart to `recipes/import` (the server's JSON body only takes a single `file_b64`).
/// - **edited** `{op_id, group_id, name, source_url?, kind?, ingredients:[{name, note?}]}`: the user's edited preview; it is
///   exactly a `recipes/import` JSON body and the drain posts the file as-is.
struct ShareOutboxEntry: Codable, Sendable, Equatable {
    struct File: Codable, Sendable, Equatable {
        var name: String
        /// Base64 on the wire (`JSONEncoder`'s default `Data` strategy).
        var data: Data

        enum CodingKeys: String, CodingKey {
            case name
            case data = "data_b64"
        }
    }

    var opID: String
    var groupID: String
    // Raw shape
    var text: String?
    var url: String?
    var files: [File]?
    // Edited shape
    var name: String?
    var sourceURL: String?
    var ingredients: [RecipeImportRequest.Ingredient]?
    var kind: ShareKind?

    enum CodingKeys: String, CodingKey {
        case text, url, files, name, ingredients, kind
        case opID = "op_id"
        case groupID = "group_id"
        case sourceURL = "source_url"
    }

    static func raw(_ input: RecipeShareInput, opID: String, groupID: String) -> ShareOutboxEntry {
        ShareOutboxEntry(
            opID: opID, groupID: groupID, text: input.text, url: input.url,
            files: input.files.map { File(name: $0.name, data: $0.data) }
        )
    }

    static func edited(_ request: RecipeImportRequest) -> ShareOutboxEntry {
        ShareOutboxEntry(
            opID: request.opID, groupID: request.groupID, name: request.name, sourceURL: request.sourceURL,
            ingredients: request.ingredients, kind: request.kind
        )
    }

    /// True for the edited-preview shape (a ready `recipes/import` JSON body).
    var isEdited: Bool { ingredients != nil }

    var rawInput: RecipeShareInput {
        RecipeShareInput(text: text, url: url, files: (files ?? []).map { .init(name: $0.name, data: $0.data) })
    }

    /// Multipart parts for a raw entry, including `op_id` / `group_id` fields.
    var multipartParts: [MultipartPart] { rawInput.multipartParts(opID: opID, groupID: groupID) }

    /// Nil for anything that isn't one of the two shapes (e.g. a legacy hand-written file).
    static func decode(_ data: Data) -> ShareOutboxEntry? {
        try? JSONCoding.makeDecoder().decode(ShareOutboxEntry.self, from: data)
    }
}

/// Writes outbox entries as `outbox/<timestamp>-<op_id>.json`, atomically (the app may be draining concurrently; it only
/// ever sees whole files). The timestamp prefix keeps the drain's name order equal to share order.
struct ShareOutbox: Sendable {
    enum OutboxError: Error, Equatable {
        /// No App Group container (unsigned build).
        case unavailable
    }

    let directory: URL?

    init(directory: URL? = AppGroup.outboxURL) {
        self.directory = directory
    }

    @discardableResult
    func save(_ entry: ShareOutboxEntry) throws -> URL {
        guard let directory else { throw OutboxError.unavailable }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let stamp = String(format: "%013.0f", Date().timeIntervalSince1970 * 1000)
        let file = directory.appendingPathComponent("\(stamp)-\(entry.opID).json")
        let data = try JSONCoding.makeEncoder().encode(entry)
        try data.write(to: file, options: .atomic)
        return file
    }
}

// MARK: - Capture flag

/// "Save share captures": when on, the Share Extension also dumps every share into the App Group's `paprika-captures/`
/// (shown in the app's debug Captures screen). Stored in the App Group's `UserDefaults` so the app can toggle it.
enum ShareCaptureSettings {
    static let key = "saveShareCaptures"

    #if DEBUG
    static let defaultValue = true
    #else
    static let defaultValue = false
    #endif

    static var defaults: UserDefaults? {
        AppGroup.identifier.isEmpty ? nil : UserDefaults(suiteName: AppGroup.identifier)
    }

    static var isEnabled: Bool {
        get { (defaults?.object(forKey: key) as? Bool) ?? defaultValue }
        set { defaults?.set(newValue, forKey: key) }
    }
}
