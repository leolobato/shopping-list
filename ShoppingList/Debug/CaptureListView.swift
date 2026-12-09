import SwiftUI

/// Debug-only screen listing Paprika share captures written by the share extension (plan step 0.3).
struct CaptureListView: View {
    struct Capture: Identifiable {
        let id: String
        let folder: URL
        let summary: String
        let files: [URL]
    }

    @State private var captures: [Capture] = []

    var body: some View {
        List {
            if AppGroup.paprikaCapturesURL == nil {
                Text("App Group unavailable (unsigned build).").foregroundStyle(.secondary)
            }
            ForEach(captures) { capture in
                VStack(alignment: .leading, spacing: 6) {
                    Text(capture.id).font(.headline)
                    Text(capture.summary).font(.footnote).foregroundStyle(.secondary)
                    ShareLink(items: capture.files) { Label("Export files", systemImage: "square.and.arrow.up") }
                        .font(.footnote)
                }
            }
        }
        .navigationTitle("Captures")
        .onAppear(perform: load)
    }

    private func load() {
        let fm = FileManager.default
        guard let base = AppGroup.paprikaCapturesURL,
              let dirs = try? fm.contentsOfDirectory(at: base, includingPropertiesForKeys: nil) else {
            captures = []
            return
        }
        captures = dirs.sorted { $0.lastPathComponent > $1.lastPathComponent }.map { dir in
            let files = ((try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil)) ?? [])
                .sorted { $0.lastPathComponent < $1.lastPathComponent }
            return Capture(id: dir.lastPathComponent, folder: dir, summary: summarize(dir), files: files)
        }
    }

    private func summarize(_ dir: URL) -> String {
        guard let data = try? Data(contentsOf: dir.appendingPathComponent("manifest.json")),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let providers = json["providers"] as? [[String: Any]] else { return "No manifest" }
        var lines = ["\(providers.count) attachments"]
        for p in providers {
            let types = (p["registeredTypeIdentifiers"] as? [String] ?? []).joined(separator: ", ")
            let files = (p["savedFiles"] as? [String] ?? []).joined(separator: ", ")
            lines.append("\(types) -> \(files.isEmpty ? "(nothing saved)" : files)")
        }
        return lines.joined(separator: "\n")
    }
}

/// Debug-only switch for `ShareCaptureSettings.isEnabled` (App Group defaults, read by the Share Extension).
struct ShareCaptureToggle: View {
    @State private var isOn = ShareCaptureSettings.isEnabled

    var body: some View {
        Toggle(isOn: $isOn) {
            Label("Save Share Captures", systemImage: "tray.and.arrow.down")
        }
        .disabled(ShareCaptureSettings.defaults == nil)
        .onChange(of: isOn) { ShareCaptureSettings.isEnabled = $0 }
    }
}
