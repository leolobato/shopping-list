import SwiftUI

/// "Move…" destination picker: No Group (root) plus every group, with the current one checked.
struct MoveItemSheet: View {
    let item: ListItem
    let groups: [ListGroup]
    let onMove: (String?) -> Void

    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                destination("No Group", systemImage: "tray", groupID: nil)
                if !groups.isEmpty {
                    Section("Groups") {
                        ForEach(groups) { group in
                            destination(group.name, systemImage: "list.bullet", groupID: group.id)
                        }
                    }
                }
            }
            .listStyle(.insetGrouped)
            .navigationTitle("Move “\(item.text)”")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
        .presentationDetents([.medium, .large])
    }

    private func destination(_ title: String, systemImage: String, groupID: String?) -> some View {
        let isCurrent = item.groupID == groupID
        return Button {
            if !isCurrent { onMove(groupID) }
            dismiss()
        } label: {
            HStack {
                Label(title, systemImage: systemImage)
                    .foregroundStyle(.primary)
                Spacer()
                if isCurrent {
                    Image(systemName: "checkmark")
                        .fontWeight(.semibold)
                        .foregroundStyle(Color.accentColor)
                }
            }
        }
        .accessibilityAddTraits(isCurrent ? .isSelected : [])
    }
}

#if DEBUG
#Preview("Move") {
    Color.clear.sheet(isPresented: .constant(true)) {
        MoveItemSheet(
            item: ListItem(id: "1", groupID: "g1", text: "Flour", position: 1),
            groups: [ListGroup(id: "g1", name: "Pancakes", position: 1), ListGroup(id: "g2", name: "Hardware", position: 2)],
            onMove: { _ in }
        )
    }
}
#endif
