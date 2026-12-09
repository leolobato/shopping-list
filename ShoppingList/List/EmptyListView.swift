import SwiftUI

/// Empty state (iOS 16, so no `ContentUnavailableView`): nothing on the list, or only hidden completed items.
struct EmptyListView: View {
    /// True when the list has items but they are all completed and hidden.
    var allDone = false

    var body: some View {
        VStack(spacing: 8) {
            Image(systemName: allDone ? "checkmark.circle" : "cart")
                .font(.system(size: 48))
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
            Text(allDone ? "All Done" : "No Items")
                .font(.title2.bold())
            Text(allDone ? "Completed items are hidden." : "Tap New Item to add something to buy.")
                .font(.body)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
        }
        .padding(.horizontal, 32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .accessibilityElement(children: .combine)
    }
}

#if DEBUG
#Preview("Empty") { EmptyListView() }
#Preview("All done") { EmptyListView(allDone: true) }
#endif
