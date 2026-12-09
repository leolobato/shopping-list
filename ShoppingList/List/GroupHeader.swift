import SwiftUI

/// Section header for a group: bold name with a collapse chevron, the remaining count while collapsed, and a `…` menu
/// (also available as a context menu) with Rename, Check All and Delete Group.
struct GroupHeader: View {
    let group: ListGroup
    let isCollapsed: Bool
    /// Unchecked items in the group.
    let remainingCount: Int
    let onToggleCollapsed: () -> Void
    let onRename: () -> Void
    let onCheckAll: () -> Void
    let onDelete: () -> Void

    var body: some View {
        HStack(spacing: 8) {
            Button(action: onToggleCollapsed) {
                HStack(spacing: 8) {
                    Text(group.name)
                        .font(.title3.bold())
                        .foregroundStyle(Color.primary) // plain-list headers otherwise render it secondary
                        .multilineTextAlignment(.leading)
                    Image(systemName: "chevron.right")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Color.accentColor)
                        .rotationEffect(.degrees(isCollapsed ? 0 : 90))
                    Spacer(minLength: 8)
                    if isCollapsed {
                        Text("\(remainingCount)")
                            .font(.body)
                            .foregroundStyle(.secondary)
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(group.name)
            .accessibilityValue(isCollapsed ? collapsedValue : "expanded")
            .accessibilityHint(isCollapsed ? "Shows the group's items" : "Hides the group's items")
            .accessibilityAddTraits([.isHeader, .isButton])

            Menu {
                actions
            } label: {
                Image(systemName: "ellipsis.circle")
                    .font(.title3)
                    .foregroundStyle(Color.accentColor)
                    .contentShape(Rectangle())
            }
            .accessibilityLabel("Actions for \(group.name)")
        }
        .textCase(nil)
        .padding(.vertical, 4)
        .contextMenu { actions }
    }

    @ViewBuilder
    private var actions: some View {
        Button(action: onRename) {
            Label("Rename", systemImage: "pencil")
        }
        Button(action: onCheckAll) {
            Label("Check All", systemImage: "checkmark.circle")
        }
        .disabled(remainingCount == 0)
        Divider()
        Button(role: .destructive, action: onDelete) {
            Label("Delete Group", systemImage: "trash")
        }
    }

    private var collapsedValue: String {
        remainingCount == 1 ? "collapsed, 1 item" : "collapsed, \(remainingCount) items"
    }
}

#if DEBUG
#Preview("Headers") {
    List {
        Section {
            Text("Flour")
        } header: {
            GroupHeader(
                group: ListGroup(id: "g1", name: "Pancakes", position: 1), isCollapsed: false, remainingCount: 3,
                onToggleCollapsed: {}, onRename: {}, onCheckAll: {}, onDelete: {}
            )
        }
        Section {
        } header: {
            GroupHeader(
                group: ListGroup(id: "g2", name: "Hardware", position: 2), isCollapsed: true, remainingCount: 2,
                onToggleCollapsed: {}, onRename: {}, onCheckAll: {}, onDelete: {}
            )
        }
    }
    .listStyle(.plain)
}
#endif
