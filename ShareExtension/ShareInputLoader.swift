import Foundation
import os
import UIKit
import UniformTypeIdentifiers

private let logger = Logger(subsystem: Bundle.main.bundleIdentifier ?? "ShareExtension", category: "capture")

/// Collects every attachment the host app shared (plan 9.1, D9) into a `RecipeShareInput`: text (per item, plain text,
/// or RTF / HTML converted to plain text when that is all there is, e.g. Notes; merged with `attributedContentText`
/// without duplicates by `SharedTextMerger`), a web URL, and file data (the first registered type that isn't text, a URL
/// or an image; file URLs are read directly). Files are capped at
/// 10 MB each and 15 MB in total; images are never loaded. When "Save share captures" is on, the same data is also dumped
/// to the App Group's `paprika-captures/` for the app's debug Captures screen.
@MainActor
enum ShareInputLoader {
    private struct LoadedProvider {
        var types: [String]
        var suggestedName: String?
        var text: String?
        /// `text` was converted from RTF / RTFD / HTML (the provider had no plain text).
        var textIsRich = false
        var url: String?
        var file: RecipeShareInput.File?
    }

    static func load(items: [NSExtensionItem]) async -> RecipeShareInput {
        var providers: [LoadedProvider] = []
        var attributedTexts: [String] = []
        var itemTexts: [SharedItemText] = []
        var totalFileBytes = 0

        for item in items {
            var itemText = SharedItemText()
            if let attributed = item.attributedContentText?.string, !attributed.isEmpty {
                attributedTexts.append(attributed)
                itemText.attributed = attributed
                logger.log("attributedContentText: \(attributed.count) chars")
            }
            for provider in item.attachments ?? [] {
                var loaded = await load(provider)
                if let file = loaded.file {
                    if totalFileBytes + file.data.count > RecipeShareInput.maxTotalBytes {
                        logger.error("Skipping \(file.name, privacy: .public): over the total size limit")
                        loaded.file = nil
                    } else {
                        totalFileBytes += file.data.count
                    }
                }
                if let text = loaded.text {
                    if loaded.textIsRich { itemText.rich.append(text) } else { itemText.plain.append(text) }
                }
                providers.append(loaded)
            }
            itemTexts.append(itemText)
        }

        let input = RecipeShareInput(
            text: SharedTextMerger.text(from: itemTexts),
            url: providers.lazy.compactMap(\.url).first,
            files: providers.compactMap(\.file)
        )
        logger.log("Collected text=\(input.text?.count ?? 0) chars url=\(input.url != nil) files=\(input.files.count)")

        if ShareCaptureSettings.isEnabled {
            saveCapture(providers: providers, attributedText: attributedTexts.first)
        }
        return input
    }

    // MARK: Providers

    private static func load(_ provider: NSItemProvider) async -> LoadedProvider {
        let types = provider.registeredTypeIdentifiers
        logger.log("provider types=\(types.joined(separator: ","), privacy: .public) suggestedName=\(provider.suggestedName ?? "nil", privacy: .public)")
        var loaded = LoadedProvider(types: types, suggestedName: provider.suggestedName)
        let utTypes = types.compactMap { UTType($0) }
        let isMedia = utTypes.contains { $0.conforms(to: .image) || $0.conforms(to: .audiovisualContent) }

        if provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier) {
            loaded.text = await loadString(provider)
        }
        if !isMedia, loaded.text?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true,
           let rich = await loadRichText(provider) {
            loaded.text = rich
            loaded.textIsRich = true
        }
        if provider.hasItemConformingToTypeIdentifier(UTType.url.identifier), let url = await loadURL(provider) {
            if url.isFileURL {
                if !isMedia { loaded.file = readFile(at: url) }
            } else {
                loaded.url = url.absoluteString
            }
        }
        if loaded.file == nil, !isMedia {
            let fileType = types.first { id in
                guard let type = UTType(id) else { return true }
                return !type.conforms(to: .text) && !type.conforms(to: .url)
            }
            if let fileType {
                loaded.file = await loadFile(provider, type: fileType)
            }
        }
        if isMedia { logger.log("Skipped media attachment") }
        return loaded
    }

    private static func loadString(_ provider: NSItemProvider) async -> String? {
        await withCheckedContinuation { (continuation: CheckedContinuation<String?, Never>) in
            provider.loadItem(forTypeIdentifier: UTType.plainText.identifier, options: nil) { item, _ in
                if let string = item as? String {
                    continuation.resume(returning: string)
                } else if let data = item as? Data {
                    continuation.resume(returning: String(data: data, encoding: .utf8))
                } else if let url = item as? URL, url.isFileURL {
                    continuation.resume(returning: try? String(contentsOf: url, encoding: .utf8))
                } else if let attributed = item as? NSAttributedString {
                    continuation.resume(returning: attributed.string)
                } else {
                    continuation.resume(returning: nil)
                }
            }
        }
    }

    /// RTF, flat RTFD or HTML (in that order) converted to plain text, else any `NSAttributedString` the provider makes.
    private static func loadRichText(_ provider: NSItemProvider) async -> String? {
        for type in RichTextConverter.types where provider.hasItemConformingToTypeIdentifier(type.identifier) {
            guard let data = await loadData(provider, type: type.identifier) else { continue }
            if let text = RichTextConverter.plainText(from: data, type: type) {
                logger.log("Converted \(type.identifier, privacy: .public) to \(text.count) chars of plain text")
                return text
            }
        }
        guard provider.canLoadObject(ofClass: NSAttributedString.self) else { return nil }
        return await withCheckedContinuation { (continuation: CheckedContinuation<String?, Never>) in
            _ = provider.loadObject(ofClass: NSAttributedString.self) { object, _ in
                let text = (object as? NSAttributedString)?.string.trimmingCharacters(in: .whitespacesAndNewlines)
                continuation.resume(returning: text?.isEmpty == false ? text : nil)
            }
        }
    }

    private static func loadData(_ provider: NSItemProvider, type: String) async -> Data? {
        await withCheckedContinuation { (continuation: CheckedContinuation<Data?, Never>) in
            _ = provider.loadDataRepresentation(forTypeIdentifier: type) { data, _ in
                continuation.resume(returning: data.flatMap { $0.count <= RichTextConverter.maxBytes ? $0 : nil })
            }
        }
    }

    private static func loadURL(_ provider: NSItemProvider) async -> URL? {
        await withCheckedContinuation { (continuation: CheckedContinuation<URL?, Never>) in
            provider.loadItem(forTypeIdentifier: UTType.url.identifier, options: nil) { item, _ in
                if let url = item as? URL {
                    continuation.resume(returning: url)
                } else if let string = item as? String {
                    continuation.resume(returning: URL(string: string))
                } else if let data = item as? Data {
                    continuation.resume(returning: URL(dataRepresentation: data, relativeTo: nil))
                } else {
                    continuation.resume(returning: nil)
                }
            }
        }
    }

    private static func loadFile(_ provider: NSItemProvider, type: String) async -> RecipeShareInput.File? {
        let suggestedName = provider.suggestedName
        return await withCheckedContinuation { (continuation: CheckedContinuation<RecipeShareInput.File?, Never>) in
            _ = provider.loadFileRepresentation(forTypeIdentifier: type) { url, error in
                // The temporary file is deleted when this handler returns: read it now.
                guard let url else {
                    logger.error("loadFileRepresentation failed: \(error?.localizedDescription ?? "nil", privacy: .public)")
                    continuation.resume(returning: nil)
                    return
                }
                var file = readFile(at: url)
                if let name = suggestedName, !name.isEmpty, file != nil, (name as NSString).pathExtension.isEmpty {
                    let ext = url.pathExtension.isEmpty ? (UTType(type)?.preferredFilenameExtension ?? "") : url.pathExtension
                    file?.name = ext.isEmpty ? name : "\(name).\(ext)"
                }
                continuation.resume(returning: file)
            }
        }
    }

    /// Reads a file of at most `RecipeShareInput.maxFileBytes`; nil when it is larger, unreadable or an image.
    nonisolated private static func readFile(at url: URL) -> RecipeShareInput.File? {
        if let type = UTType(filenameExtension: url.pathExtension), type.conforms(to: .image) {
            return nil
        }
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        let size = (try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
        guard size <= RecipeShareInput.maxFileBytes else {
            logger.error("File too large (\(size) bytes), skipped")
            return nil
        }
        guard let data = try? Data(contentsOf: url, options: .mappedIfSafe), data.count <= RecipeShareInput.maxFileBytes else {
            return nil
        }
        return RecipeShareInput.File(name: url.lastPathComponent.isEmpty ? "file" : url.lastPathComponent, data: data)
    }

    // MARK: Debug captures

    private struct ProviderManifest: Codable {
        var registeredTypeIdentifiers: [String]
        var suggestedName: String?
        var savedFiles: [String]
    }

    private struct Manifest: Codable {
        var capturedAt: String
        var attributedContentTextFile: String?
        var providers: [ProviderManifest]
    }

    /// Same folder layout and `manifest.json` as the step-0.3 spike, so the app's Captures screen keeps working.
    private static func saveCapture(providers: [LoadedProvider], attributedText: String?) {
        guard let base = AppGroup.paprikaCapturesURL else { return }
        let stamp = ISO8601DateFormatter().string(from: Date()).replacingOccurrences(of: ":", with: "-")
        let folder = base.appendingPathComponent(stamp, isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        } catch {
            logger.error("Cannot create capture folder: \(error.localizedDescription, privacy: .public)")
            return
        }
        var manifest = Manifest(capturedAt: stamp, attributedContentTextFile: nil, providers: [])
        if let attributedText {
            let name = "attributedContentText.txt"
            if write(Data(attributedText.utf8), to: folder.appendingPathComponent(name)) {
                manifest.attributedContentTextFile = name
            }
        }
        for (offset, provider) in providers.enumerated() {
            let prefix = String(format: "%02d", offset + 1)
            var saved: [String] = []
            if let text = provider.text {
                let name = "\(prefix)-text.txt"
                if write(Data(text.utf8), to: folder.appendingPathComponent(name)) { saved.append(name) }
            }
            if let url = provider.url {
                let name = "\(prefix)-url.txt"
                if write(Data(url.utf8), to: folder.appendingPathComponent(name)) { saved.append(name) }
            }
            if let file = provider.file {
                let name = "\(prefix)-\(sanitize(file.name)).bin"
                if write(file.data, to: folder.appendingPathComponent(name)) { saved.append(name) }
            }
            manifest.providers.append(ProviderManifest(
                registeredTypeIdentifiers: provider.types, suggestedName: provider.suggestedName, savedFiles: saved
            ))
        }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        if let data = try? encoder.encode(manifest) {
            _ = write(data, to: folder.appendingPathComponent("manifest.json"))
        }
    }

    private static func sanitize(_ string: String) -> String {
        String(string.map { $0.isLetter || $0.isNumber || $0 == "." || $0 == "-" || $0 == "_" ? $0 : "_" })
    }

    private static func write(_ data: Data, to url: URL) -> Bool {
        do {
            try data.write(to: url, options: .atomic)
            return true
        } catch {
            logger.error("Write failed \(url.lastPathComponent, privacy: .public): \(error.localizedDescription, privacy: .public)")
            return false
        }
    }
}
