import SwiftUI

/// One item: completion circle, inline-editable name, and a right-aligned inline note (full note on tap when long;
/// a "Add Note" field under the name while editing).
/// Edits commit when focus leaves; an emptied name deletes the item (the view model handles that). Return in the name
/// calls `onReturn` (Reminders opens a new row below), or ends editing when the name is empty; Return in the note ends editing.
struct ItemRow: View {
    let item: ListItem
    var focus: FocusState<ListField?>.Binding
    let onToggle: () -> Void
    let onRename: (String) -> Void
    let onUpdateNote: (String?) -> Void
    let onReturn: () -> Void

    @State private var text: String
    @State private var note: String
    @State private var isNoteExpanded = false
    @ScaledMetric(relativeTo: .subheadline) private var inlineNoteMaxWidth: CGFloat = 140

    init(
        item: ListItem,
        focus: FocusState<ListField?>.Binding,
        onToggle: @escaping () -> Void,
        onRename: @escaping (String) -> Void,
        onUpdateNote: @escaping (String?) -> Void,
        onReturn: @escaping () -> Void = {}
    ) {
        self.item = item
        self.focus = focus
        self.onToggle = onToggle
        self.onRename = onRename
        self.onUpdateNote = onUpdateNote
        self.onReturn = onReturn
        _text = State(initialValue: item.text)
        _note = State(initialValue: item.note ?? "")
    }

    private var isEditingText: Bool { focus.wrappedValue == .item(item.id) }
    private var isEditingNote: Bool { focus.wrappedValue == .note(item.id) }

    private var isEditing: Bool { isEditingText || isEditingNote }
    private var showsInlineNote: Bool { !note.isEmpty && !isEditing && !isNoteExpanded }

    /// Right-aligned, single-line note. Plain text when it fits; otherwise a tappable truncated note that expands.
    private var inlineNote: some View {
        ViewThatFits(in: .horizontal) {
            Text(note)
                .lineLimit(1)
                .fixedSize(horizontal: true, vertical: false)
            Button { setExpanded(true) } label: {
                Text(note)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
            .buttonStyle(.plain)
            .accessibilityHint("Shows the full note")
        }
        .font(.subheadline)
        .foregroundStyle(.secondary)
        .frame(maxWidth: inlineNoteMaxWidth, alignment: .trailing)
    }

    private func setExpanded(_ expanded: Bool) {
        withAnimation { isNoteExpanded = expanded }
    }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            CheckButton(isChecked: item.isChecked, title: item.text, action: onToggle)

            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    TextField("", text: returnOpensNewRow($text), axis: .vertical)
                        .focused(focus, equals: .item(item.id))
                        .foregroundStyle(item.isChecked ? .secondary : .primary)
                        .layoutPriority(1)

                    if showsInlineNote {
                        inlineNote
                            .layoutPriority(2)
                    }
                }

                if isEditing {
                    TextField("Add Note", text: returnEndsEditing($note), axis: .vertical)
                        .focused(focus, equals: .note(item.id))
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                } else if isNoteExpanded && !note.isEmpty {
                    Text(note)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .contentShape(Rectangle())
                        .onTapGesture { setExpanded(false) }
                        .accessibilityAddTraits(.isButton)
                        .accessibilityHint("Hides the full note")
                }
            }
        }
        .modifier(CompactListRow())
        .onChange(of: isEditingText) { editing in
            if !editing { onRename(text) }
        }
        .onChange(of: isEditingNote) { editing in
            if !editing { onUpdateNote(note) }
        }
        // Remote changes win unless the user is typing in that field.
        .onChange(of: item.text) { newValue in
            if !isEditingText { text = newValue }
        }
        .onChange(of: item.note) { newValue in
            if !isEditingNote { note = newValue ?? "" }
        }
    }

    /// Multi-line fields wrap long names; Return arrives as a newline, which ends editing (and so commits) instead.
    private func returnEndsEditing(_ binding: Binding<String>) -> Binding<String> {
        interceptingNewlines(binding) { _ in focus.wrappedValue = nil }
    }

    /// Return in the name keeps the keyboard up and asks for a new row below; the new row taking focus commits the rename.
    /// An emptied name ends editing instead (the item is deleted, so there's nothing to add below), as does pasting
    /// several lines.
    private func returnOpensNewRow(_ binding: Binding<String>) -> Binding<String> {
        interceptingNewlines(binding) { isReturn in
            if isReturn && !binding.wrappedValue.trimmingCharacters(in: .whitespaces).isEmpty {
                onReturn()
            } else {
                focus.wrappedValue = nil
            }
        }
    }

    /// Strips newlines (joining pasted lines with spaces), then calls `handle` with whether the edit was a typed Return
    /// rather than a multi-line paste: one newline, added on its own or at the end (Return can arrive in the same edit as
    /// an accepted autocorrection).
    private func interceptingNewlines(_ binding: Binding<String>, handle: @escaping (Bool) -> Void) -> Binding<String> {
        Binding(
            get: { binding.wrappedValue },
            set: { newValue in
                guard newValue.contains(where: \.isNewline) else {
                    binding.wrappedValue = newValue
                    return
                }
                let isReturn = newValue.filter(\.isNewline).count == 1
                    && (newValue.last?.isNewline == true || newValue.count == binding.wrappedValue.count + 1)
                binding.wrappedValue = newValue
                    .components(separatedBy: .newlines)
                    .map { $0.trimmingCharacters(in: .whitespaces) }
                    .filter { !$0.isEmpty }
                    .joined(separator: " ")
                handle(isReturn)
            }
        )
    }
}

/// Reminders-style rows: no separators and tight vertical insets, so a one-line item is about 44pt tall. Before iOS 26
/// a row's vertical insets can't be set without also fixing its horizontal ones, so those rows keep the default height.
struct CompactListRow: ViewModifier {
    func body(content: Content) -> some View {
        if #available(iOS 26.0, *) {
            content
                .listRowSeparator(.hidden)
                .listRowInsets(.vertical, 8)
        } else {
            content
                .listRowSeparator(.hidden)
        }
    }
}

/// The Reminders completion circle: gray ring, or a filled accent circle when checked.
struct CheckButton: View {
    let isChecked: Bool
    let title: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: isChecked ? "largecircle.fill.circle" : "circle")
                .font(.title2)
                .foregroundStyle(isChecked ? Color.accentColor : Color(uiColor: .systemGray2))
                .contentShape(Rectangle())
        }
        .buttonStyle(.borderless)
        .accessibilityLabel(title)
        .accessibilityValue(isChecked ? "completed" : "not completed")
        .accessibilityHint(isChecked ? "Marks the item as not completed" : "Marks the item as completed")
    }
}

#if DEBUG
private struct ItemRowPreview: View {
    @FocusState private var focus: ListField?
    let items = [
        ListItem(id: "1", text: "Milk", position: 1),
        ListItem(id: "2", text: "Eggs", note: "A dozen, free range, from the farmers market if they have them", position: 2),
        ListItem(id: "3", text: "Coffee beans", note: "200 g", position: 3, checkedAt: Date()),
        ListItem(id: "4", text: "Bananas", note: "2", position: 4),
    ]

    var body: some View {
        List(items) { item in
            ItemRow(item: item, focus: $focus, onToggle: {}, onRename: { _ in }, onUpdateNote: { _ in })
        }
        .listStyle(.plain)
    }
}

#Preview("Rows") {
    ItemRowPreview()
}
#endif
