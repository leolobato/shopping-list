import SwiftUI

/// The quick-add row, at the end of a section or right below the item where Return was pressed. It focuses itself when it appears. Return (a newline in the multi-line
/// field, so the keyboard stays up) calls `onReturn` with the typed text; losing focus calls `onEndEditing`.
struct NewItemRow: View {
    /// This row's identity. Focus is keyed by it, so a row that replaces another in the same section can take focus.
    let rowID: UUID
    @Binding var text: String
    var focus: FocusState<ListField?>.Binding
    /// Changes when the row should take focus again while it is already on screen.
    var focusRequest: Int = 0
    let onReturn: (String) -> Void
    let onEndEditing: () -> Void

    /// The text last handed to `onReturn`. The text view can deliver the same newline edit twice; the repeat is dropped.
    @State private var submitted: String?
    /// False until focus has actually held. A focus request UIKit can't grant yet (e.g. right after the previous field
    /// resigned) first reads as focused and is then reverted; that revert must not close the row.
    @State private var settled = false

    private var isFocused: Bool { focus.wrappedValue == .draft(rowID) }

    var body: some View {
        // Centered: an empty field's placeholder has no usable first baseline.
        HStack(alignment: .center, spacing: 12) {
            Image(systemName: "circle")
                .font(.title2)
                .foregroundStyle(Color(uiColor: .systemGray2))
                .accessibilityHidden(true)

            TextField("New Item", text: interceptingReturn, axis: .vertical)
                .focused(focus, equals: .draft(rowID))
        }
        .modifier(CompactListRow())
        .moveDisabled(true)
        .deleteDisabled(true)
        .task(id: focusRequest) { await focusWhenReady() }
        .onChange(of: isFocused) { focused in
            if !focused && settled { onEndEditing() }
        }
    }

    /// A focus request made while `List` is still inserting the row (or scrolling to it) is sometimes dropped, leaving an
    /// unfocused row whose typing goes nowhere. Ask again until the field has focus, for up to about a second.
    private func focusWhenReady() async {
        settled = false
        for _ in 0..<20 {
            if !isFocused { focus.wrappedValue = .draft(rowID) }
            try? await Task.sleep(nanoseconds: 75_000_000)
            if Task.isCancelled { return }
            guard isFocused else { continue }
            // Hold for a moment: a focus UIKit couldn't grant is reverted shortly after being set.
            try? await Task.sleep(nanoseconds: 250_000_000)
            if Task.isCancelled { return }
            if isFocused {
                settled = true
                return
            }
        }
        // Gave up: don't leave an unfocused empty row behind.
        settled = true
        if !isFocused { onEndEditing() }
    }

    private var interceptingReturn: Binding<String> {
        Binding(
            get: { text },
            set: { newValue in
                guard newValue.contains(where: \.isNewline) else {
                    submitted = nil
                    text = newValue
                    return
                }
                guard newValue != submitted else { return }
                submitted = newValue
                text = ""
                onReturn(newValue)
            }
        )
    }
}
