import SwiftUI

/// "New Group from Text…": paste or type a list (one item per line, e.g. copied from Notes) and add it as a new group.
///
/// A first line like `Groceries:` or `# Groceries` fills in the name (until the user types one) and is not an item.
/// List markers (`- `, `• `, `- [ ] `, `1. `…) are stripped; see `ListText`. A name or item over the server's limits
/// (`ListLimits`) is named in the footer and Add stays disabled.
struct NewGroupFromTextSheet: View {
    /// Called with the name (possibly blank) and the items when the user taps Add; the sheet dismisses itself.
    let onAdd: (_ name: String, _ items: [String]) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    /// True until the user types a name; while true the name follows the title detected in the text.
    @State private var nameFollowsText = true
    @State private var text = ""
    @FocusState private var focusedField: Field?

    private enum Field { case name, text }

    private var parsed: (title: String?, items: [String]) {
        let (title, body) = ListText.title(from: text)
        return (title, ListText.items(from: body))
    }

    var body: some View {
        let items = parsed.items
        let problem = ListLimits.problem(groupName: name, items: items)
        NavigationStack {
            Form {
                Section {
                    TextField("New List", text: nameBinding)
                        .focused($focusedField, equals: .name)
                        .submitLabel(.next)
                        .onSubmit { focusedField = .text }
                        .accessibilityLabel("Name")
                        .accessibilityIdentifier("groupName")
                } header: {
                    Text("Name")
                }

                Section {
                    editor
                    PasteButton(payloadType: String.self) { @Sendable strings in
                        let pasted = strings.joined(separator: "\n")
                        Task { @MainActor in append(pasted) }
                    }
                    .labelStyle(.titleAndIcon)
                } header: {
                    Text("Items")
                } footer: {
                    footer(for: items, problem: problem)
                }
            }
            .navigationTitle("New Group from Text")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Add") {
                        onAdd(name, items)
                        dismiss()
                    }
                    .fontWeight(.semibold)
                    .disabled(items.isEmpty || problem != nil)
                }
            }
            .onChange(of: text) { _ in
                if nameFollowsText { name = parsed.title ?? "" }
            }
        }
    }

    private var editor: some View {
        TextEditor(text: $text)
            .focused($focusedField, equals: .text)
            .frame(minHeight: 200)
            .autocorrectionDisabled()
            .accessibilityLabel("Items")
            .accessibilityIdentifier("groupItemsText")
            .overlay(alignment: .topLeading) {
                if text.isEmpty {
                    Text("One item per line")
                        .foregroundStyle(Color(uiColor: .placeholderText))
                        // Line up with the text view's own insets.
                        .padding(.top, 8)
                        .padding(.leading, 5)
                        .allowsHitTesting(false)
                        .accessibilityHidden(true)
                }
            }
    }

    @ViewBuilder
    private func footer(for items: [String], problem: String?) -> some View {
        if let problem {
            Text(problem)
                .foregroundStyle(.red)
                .accessibilityIdentifier("groupTextProblem")
        } else if items.isEmpty {
            Text("Paste a list from Notes or anywhere else. List markers like “- ” or “☐ ” are removed.")
        } else {
            let preview = items.prefix(3).joined(separator: ", ") + (items.count > 3 ? ", …" : "")
            Text("\(items.count == 1 ? "1 item" : "\(items.count) items"): \(preview)")
        }
    }

    /// Typing a name stops the name from following the text; clearing it lets it follow again.
    private var nameBinding: Binding<String> {
        Binding(
            get: { name },
            set: { newValue in
                name = newValue
                nameFollowsText = newValue.isEmpty
            }
        )
    }

    private func append(_ pasted: String) {
        guard !pasted.isEmpty else { return }
        if text.isEmpty || text.hasSuffix("\n") {
            text += pasted
        } else {
            text += "\n" + pasted
        }
    }
}

#if DEBUG
#Preview {
    NewGroupFromTextSheet { _, _ in }
}
#endif
