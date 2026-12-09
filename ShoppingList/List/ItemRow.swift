import SwiftUI

/// One item: completion circle, inline-editable name, and a right-aligned inline note (full note on tap when long;
/// a "Add Note" field under the name while editing).
/// Edits commit on Return or when focus leaves; an emptied name deletes the item (the view model handles that).
struct ItemRow: View {
    let item: ListItem
    var focus: FocusState<ListField?>.Binding
    let onToggle: () -> Void
    let onRename: (String) -> Void
    let onUpdateNote: (String?) -> Void

    @State private var text: String
    @State private var note: String
    @State private var isNoteExpanded = false
    @ScaledMetric(relativeTo: .subheadline) private var inlineNoteMaxWidth: CGFloat = 140

    init(
        item: ListItem,
        focus: FocusState<ListField?>.Binding,
        onToggle: @escaping () -> Void,
        onRename: @escaping (String) -> Void,
        onUpdateNote: @escaping (String?) -> Void
    ) {
        self.item = item
        self.focus = focus
        self.onToggle = onToggle
        self.onRename = onRename
        self.onUpdateNote = onUpdateNote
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
                    TextField("", text: returnEndsEditing($text), axis: .vertical)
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
            .alignmentGuide(.listRowSeparatorLeading) { $0[.leading] }
        }
        .padding(.vertical, 2)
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
        Binding(
            get: { binding.wrappedValue },
            set: { newValue in
                guard newValue.contains(where: \.isNewline) else {
                    binding.wrappedValue = newValue
                    return
                }
                binding.wrappedValue = newValue
                    .components(separatedBy: .newlines)
                    .map { $0.trimmingCharacters(in: .whitespaces) }
                    .filter { !$0.isEmpty }
                    .joined(separator: " ")
                focus.wrappedValue = nil
            }
        )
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
