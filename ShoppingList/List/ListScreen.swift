import SwiftUI
import UIKit

/// A section of the list screen: the root items (no group) or one group.
enum ListSection: Hashable {
    case root
    case group(String)

    var groupID: String? {
        switch self {
        case .root: nil
        case .group(let id): id
        }
    }
}

/// Every text field on the list screen, for one `@FocusState`.
enum ListField: Hashable {
    case item(String)
    case note(String)
    /// The new-item row, by its row id (`ListScreen.draftRowID`).
    case draft(UUID)
}

/// The household's shopping list, styled after an Apple Reminders list (plan step 8.1).
///
/// Owns its `NavigationStack`, so present it as a root view. Reads the `ListViewModel` from the environment; the caller
/// creates it and calls `start()` once.
struct ListScreen: View {
    @EnvironmentObject private var model: ListViewModel

    /// Large title, shown in the accent color.
    let householdName: String
    /// Whether the live event stream is connected (`SyncCoordinator.isLive`). With pending changes and no stream, a small
    /// "Offline" indicator shows in the bottom bar.
    var isLive: Bool = true
    /// "Household & Settings" in the `…` menu. When nil, a placeholder sheet is shown.
    var onOpenSettings: (() -> Void)?

    @FocusState private var focus: ListField?
    @State private var draftSection: ListSection?
    /// The item the new-item row sits right below (Return in an item's name); nil puts it at the end of the section.
    @State private var draftAnchorID: String?
    @State private var draftText = ""
    /// Bumped to ask an already-visible new-item row to take focus again (it retries until the field has it).
    @State private var draftFocusRequest = 0

    @State private var movingItem: ListItem?
    @State private var isCreatingGroup = false
    @State private var isCreatingGroupFromText = false
    /// A group just created from text, to scroll to once the sheet is gone.
    @State private var revealGroupID: String?
    @State private var renamingGroup: ListGroup?
    @State private var groupNameText = ""
    @State private var deletingGroup: ListGroup?
    @State private var clearingIDs: [String]?
    @State private var showsSettingsPlaceholder = false

    /// A fresh identity for every new-item row. `List` keeps a row's `@State` for a reused id, so a second row with the same
    /// id inherited the first one's focus bookkeeping and closed itself before it could take focus.
    @State private var draftRowID = UUID()

    var body: some View {
        NavigationStack {
            ScrollViewReader { proxy in
                list
                    // A new row id means a new-item row just opened (possibly in the same section as the last one).
                    .onChange(of: draftRowID) { rowID in
                        Task { @MainActor in
                            guard draftSection != nil else { return }
                            withAnimation { proxy.scrollTo(SectionRow.draftID(rowID), anchor: .bottom) }
                        }
                    }
                    .onChange(of: revealGroupID) { groupID in
                        guard let groupID else { return }
                        revealGroupID = nil
                        reveal(groupID, with: proxy)
                    }
            }
            .navigationTitle(householdName)
            .navigationBarTitleDisplayMode(.large)
            .background(LargeTitleTint())
            .toolbar { toolbarContent }
            .sheet(item: $movingItem) { item in
                MoveItemSheet(item: item, groups: model.groups) { groupID in
                    withAnimation { model.move(item.id, toGroup: groupID) }
                }
            }
            .sheet(isPresented: $isCreatingGroupFromText) {
                NewGroupFromTextSheet { name, items in addGroup(named: name, items: items) }
            }
            .sheet(isPresented: $showsSettingsPlaceholder) { SettingsPlaceholderSheet(householdName: householdName) }
            .confirmationDialog(
                clearTitle, isPresented: isPresent($clearingIDs), titleVisibility: .visible, presenting: clearingIDs
            ) { ids in
                Button("Clear Completed", role: .destructive) {
                    withAnimation { model.clearCompleted(visibleIDs: ids) }
                }
            }
        }
    }

    // MARK: List

    private var list: some View {
        List {
            Section {
                rows(for: .root)
            }
            .listSectionSeparator(.hidden)
            ForEach(model.groups) { group in
                Section {
                    if !model.isCollapsed(group.id) {
                        rows(for: .group(group.id))
                    }
                } header: {
                    GroupHeader(
                        group: group,
                        isCollapsed: model.isCollapsed(group.id),
                        remainingCount: remainingCount(in: group.id),
                        onToggleCollapsed: { withAnimation { model.toggleCollapsed(group.id) } },
                        onRename: {
                            groupNameText = group.name
                            renamingGroup = group
                        },
                        onCheckAll: { withAnimation { model.checkAll(inGroup: group.id) } },
                        onDelete: { deletingGroup = group }
                    )
                }
                .listSectionSeparator(.hidden)
            }
        }
        .listStyle(.plain)
        .environment(\.defaultMinListRowHeight, 0) // item rows size themselves; keeps the tap-to-add gaps short
        .scrollDismissesKeyboard(.interactively)
        .overlay {
            if isEmpty {
                EmptyListView(allDone: !model.list.items.isEmpty)
                    .allowsHitTesting(false)
            }
        }
        .refreshable { await model.refresh() }
        .alert("New Group", isPresented: $isCreatingGroup) {
            TextField("Name", text: $groupNameText)
            Button("Cancel", role: .cancel) {}
            Button("Create") {
                let id = withAnimation { model.createGroup(groupNameText) }
                if let id { startDraft(in: .group(id)) }
            }
        } message: {
            Text("Enter a name for this group.")
        }
        .alert("Rename Group", isPresented: isPresent($renamingGroup), presenting: renamingGroup) { group in
            TextField("Name", text: $groupNameText)
            Button("Cancel", role: .cancel) {}
            Button("Save") { model.renameGroup(group.id, to: groupNameText) }
        }
        .confirmationDialog(
            deleteGroupTitle, isPresented: isPresent($deletingGroup), titleVisibility: .visible, presenting: deletingGroup
        ) { group in
            Button("Delete Group", role: .destructive) {
                if draftSection == .group(group.id) { endDraft(in: .group(group.id)) }
                withAnimation { model.deleteGroup(group.id) }
            }
        }
    }

    @ViewBuilder
    private func rows(for section: ListSection) -> some View {
        let items = model.items(inGroup: section.groupID)
        let draftIndex = draftSection == section ? draftInsertionIndex(in: items) : nil
        let rows = SectionRow.rows(items: items, draftRowID: draftRowID, at: draftIndex)

        // One `ForEach` for the items and the new-item row, so the row keeps its identity (and the keyboard) as it moves
        // down after each Return. `onMove` offsets skip it to match `items(inGroup:)`.
        ForEach(rows) { row in
            switch row {
            case .item(let item):
                itemRow(item, in: section)
            case .draft(let rowID):
                NewItemRow(
                    rowID: rowID,
                    text: $draftText,
                    focus: $focus,
                    focusRequest: draftFocusRequest,
                    onReturn: { text in submitDraft(text, in: section) },
                    onEndEditing: { endDraft(in: section, rowID: rowID) }
                )
            }
        }
        .onMove { source, destination in
            let itemOffset = { (offset: Int) in
                guard let draftIndex, offset > draftIndex else { return offset }
                return offset - 1
            }
            model.moveItems(
                inGroup: section.groupID,
                fromOffsets: IndexSet(source.filter { $0 != draftIndex }.map(itemOffset)),
                toOffset: itemOffset(destination)
            )
        }

        if showsTapToAdd(in: section, draftAtEnd: draftIndex == appendIndex(in: items)) {
            TapToAddRow(
                height: isLastSection(section) ? 160 : 16,
                accessibilityLabel: tapToAddLabel(for: section)
            ) {
                startDraft(in: section)
            }
        }
    }

    private func itemRow(_ item: ListItem, in section: ListSection) -> some View {
        ItemRow(
            item: item,
            focus: $focus,
            onToggle: { toggle(item) },
            onRename: { text in withAnimation { model.rename(item.id, to: text) } },
            onUpdateNote: { note in model.updateNote(item.id, to: note) },
            onReturn: { returnInItem(item, in: section) }
        )
        .swipeActions(edge: .trailing, allowsFullSwipe: true) {
            Button(role: .destructive) {
                delete(item)
            } label: {
                Label("Delete", systemImage: "trash")
            }
            Button {
                movingItem = item
            } label: {
                Label("Move…", systemImage: "folder")
            }
            .tint(.indigo)
        }
        .contextMenu {
            Button {
                movingItem = item
            } label: {
                Label("Move to…", systemImage: "folder")
            }
            Button(role: .destructive) {
                delete(item)
            } label: {
                Label("Delete", systemImage: "trash")
            }
        }
    }

    /// Where the new-item row goes, matching where `addItem(afterItemID:)` will put what's typed: right below its anchor
    /// while that is an unchecked row here, otherwise where an appended item shows.
    private func draftInsertionIndex(in items: [ListItem]) -> Int {
        if let draftAnchorID, let index = items.firstIndex(where: { $0.id == draftAnchorID }), !items[index].isChecked {
            return index + 1
        }
        return appendIndex(in: items)
    }

    /// Where an appended (unchecked) item shows: after the unchecked rows, above any completed rows shown at the end.
    private func appendIndex(in items: [ListItem]) -> Int {
        items.firstIndex { $0.isChecked && !model.isLingering($0.id) } ?? items.count
    }

    // MARK: Toolbar

    @ToolbarContentBuilder
    private var toolbarContent: some ToolbarContent {
        ToolbarItem(placement: .navigationBarTrailing) {
            if focus != nil {
                Button("Done") { focus = nil }
                    .fontWeight(.semibold)
            } else {
                moreMenu
            }
        }
        ToolbarItemGroup(placement: .bottomBar) {
            Button {
                startDraft(in: .root)
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "plus.circle.fill")
                    Text("New Item")
                }
                .font(.body.bold())
            }
            .accessibilityLabel("New Item")
            Spacer()
            if !isLive && model.pendingCount > 0 {
                OfflineIndicator(pendingCount: model.pendingCount)
            }
        }
    }

    private var moreMenu: some View {
        Menu {
            Button {
                groupNameText = ""
                isCreatingGroup = true
            } label: {
                Label("New Group", systemImage: "folder.badge.plus")
            }
            Button {
                focus = nil
                isCreatingGroupFromText = true
            } label: {
                Label("New Group from Text…", systemImage: "doc.on.clipboard")
            }
            Button {
                withAnimation { model.showCompleted.toggle() }
            } label: {
                if model.showCompleted {
                    Label("Hide Completed", systemImage: "eye.slash")
                } else {
                    Label("Show Completed", systemImage: "eye")
                }
            }
            Button(role: .destructive) {
                clearingIDs = model.visibleCheckedIDs
            } label: {
                Label("Clear Completed", systemImage: "trash")
            }
            .disabled(model.visibleCheckedIDs.isEmpty)
            Divider()
            Button {
                openSettings()
            } label: {
                Label("Household & Settings", systemImage: "house")
            }
        } label: {
            Image(systemName: "ellipsis.circle")
                .accessibilityLabel("More")
        }
    }

    // MARK: Actions

    private func toggle(_ item: ListItem) {
        let model = model
        if item.isChecked {
            model.releaseLingering(item.id)
            withAnimation { model.setChecked(item.id, false) }
        } else {
            UIImpactFeedbackGenerator(style: .light).impactOccurred()
            // Keep the checked row in place for a moment, then let it fade out (or drop to the completed rows).
            model.beginLingering(item.id)
            withAnimation(.easeInOut(duration: 0.15)) { model.setChecked(item.id, true) }
            let id = item.id
            Task { @MainActor in
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                withAnimation(.easeOut(duration: 0.35)) { model.releaseLingering(id) }
            }
        }
    }

    private func delete(_ item: ListItem) {
        if focus == .item(item.id) || focus == .note(item.id) { focus = nil }
        withAnimation { model.delete(item.id) }
    }

    /// "New Group from Text…": the group and its items in one go, then scroll to it.
    private func addGroup(named name: String, items: [String]) {
        let id = withAnimation { model.createGroup(named: name, items: items) }
        revealGroupID = id
    }

    /// Scrolls so the group's header and first rows are in view, after the sheet's dismissal has settled.
    private func reveal(_ groupID: String, with proxy: ScrollViewProxy) {
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 350_000_000)
            let target = model.items(inGroup: groupID).first?.id ?? groupID
            withAnimation { proxy.scrollTo(target, anchor: .center) }
        }
    }

    private func openSettings() {
        focus = nil
        if let onOpenSettings {
            onOpenSettings()
        } else {
            showsSettingsPlaceholder = true
        }
    }

    // MARK: Quick add

    /// Opens the new-item row at the end of `section`, or right below `anchorID`.
    private func startDraft(in section: ListSection, after anchorID: String? = nil) {
        if draftSection == section && draftAnchorID == anchorID {
            draftFocusRequest += 1
            return
        }
        if let current = draftSection {
            addDraftText(to: current)
        }
        draftText = ""
        draftAnchorID = anchorID
        draftRowID = UUID()
        draftSection = section // `NewItemRow` focuses itself when it appears
    }

    /// Return in an item's name (Reminders): a new row right below it, keeping the keyboard up. The item field keeps
    /// focus until the new row takes it, which commits the rename. Deferred: this runs inside the text view's edit callback.
    private func returnInItem(_ item: ListItem, in section: ListSection) {
        Task { @MainActor in
            // The text view can deliver the Return twice; act only while the item is still being edited.
            guard focus == .item(item.id) else { return }
            // A checked item has no "below" among the unchecked rows new items join; add at the end of the section.
            startDraft(in: section, after: item.isChecked ? nil : item.id)
        }
    }

    /// Return in the new-item row: adds what was typed (one item per line when pasted) and keeps a fresh row open;
    /// Return on an empty row ends adding.
    private func submitDraft(_ text: String, in section: ListSection) {
        draftText = text
        if lines(of: text).isEmpty {
            draftText = ""
            // This runs inside the text view's edit callback. Clearing focus and removing the focused row right here left
            // `focus` stuck on the removed row (the toolbar kept "Done" and the `…` menu never came back). Resign on the
            // next turn; losing focus makes `NewItemRow` call `endDraft`, which closes the row.
            Task { @MainActor in
                focus = nil
                // Close the row even if the focus change isn't reported back to `NewItemRow`.
                endDraft(in: section)
            }
        } else {
            addDraftText(to: section)
        }
    }

    /// Focus left the new-item row: keep what was typed and close it. With `rowID`, only if that row is still the open one
    /// (a replaced row reports losing focus after its successor opened).
    private func endDraft(in section: ListSection, rowID: UUID? = nil) {
        guard draftSection == section, rowID == nil || rowID == draftRowID else { return }
        addDraftText(to: section)
        draftSection = nil
        draftAnchorID = nil
    }

    /// Adds what was typed to `section`: at the end, or below the anchor, which then moves to the last added item so the
    /// new-item row follows it down.
    private func addDraftText(to section: ListSection) {
        let lines = lines(of: draftText)
        draftText = ""
        guard !lines.isEmpty else { return }
        let anchored = draftSection == section && draftAnchorID != nil
        withAnimation {
            for line in lines {
                // A pasted line over the server's limit is cut to fit rather than rejected by the server.
                let text = ListLimits.truncated(line, to: ListLimits.itemText)
                let id = model.addItem(text, groupID: section.groupID, afterItemID: anchored ? draftAnchorID : nil)
                if anchored, let id { draftAnchorID = id }
            }
        }
    }

    /// One item per line, with list markers (`- [ ] `, `• `, `1. `…) stripped, as when pasting a list from Notes.
    private func lines(of text: String) -> [String] {
        ListText.items(from: text)
    }

    // MARK: Derived state

    private var isEmpty: Bool {
        model.groups.isEmpty && model.rootItems.isEmpty && draftSection == nil
    }

    private func remainingCount(in groupID: String) -> Int {
        model.items(inGroup: groupID).filter { !$0.isChecked }.count
    }

    private func isLastSection(_ section: ListSection) -> Bool {
        if let last = model.groups.last { return section == .group(last.id) }
        return section == .root
    }

    /// The root section only gets a tap target when it has rows or is the only section (the bottom bar covers the rest).
    /// None while the new-item row is already where an appended item goes.
    private func showsTapToAdd(in section: ListSection, draftAtEnd: Bool) -> Bool {
        if draftAtEnd { return false }
        return section != .root || !model.rootItems.isEmpty || model.groups.isEmpty
    }

    private func tapToAddLabel(for section: ListSection) -> String {
        if let groupID = section.groupID, let group = model.group(groupID) {
            return "New item in \(group.name)"
        }
        return "New item"
    }

    private var deleteGroupTitle: String {
        guard let group = deletingGroup else { return "" }
        let count = model.itemCount(inGroup: group.id)
        switch count {
        case 0: return "Delete “\(group.name)”?"
        case 1: return "Delete “\(group.name)” and its item?"
        default: return "Delete “\(group.name)” and its \(count) items?"
        }
    }

    private var clearTitle: String {
        let count = clearingIDs?.count ?? 0
        return count == 1 ? "Clear 1 completed item?" : "Clear \(count) completed items?"
    }

    private func isPresent<T>(_ binding: Binding<T?>) -> Binding<Bool> {
        Binding(get: { binding.wrappedValue != nil }, set: { if !$0 { binding.wrappedValue = nil } })
    }
}

/// A row of a section: an item, or the new-item row.
private enum SectionRow: Identifiable {
    case item(ListItem)
    case draft(UUID)

    static func draftID(_ rowID: UUID) -> String { "draft-\(rowID.uuidString)" }

    /// Items keep their own ids, so `scrollTo(item.id)` still finds them.
    var id: String {
        switch self {
        case .item(let item): item.id
        case .draft(let rowID): Self.draftID(rowID)
        }
    }

    static func rows(items: [ListItem], draftRowID: UUID, at draftIndex: Int?) -> [SectionRow] {
        var rows = items.map(SectionRow.item)
        if let draftIndex { rows.insert(.draft(draftRowID), at: min(draftIndex, rows.count)) }
        return rows
    }
}

/// Clear space at the end of a section; tapping it opens a new item there (Reminders behaviour).
private struct TapToAddRow: View {
    let height: CGFloat
    let accessibilityLabel: String
    let action: () -> Void

    var body: some View {
        Color.clear
            .frame(maxWidth: .infinity, minHeight: height, maxHeight: height)
            .contentShape(Rectangle())
            .onTapGesture(perform: action)
            .listRowSeparator(.hidden)
            .listRowInsets(EdgeInsets())
            .moveDisabled(true)
            .deleteDisabled(true)
            .accessibilityElement()
            .accessibilityLabel(accessibilityLabel)
            .accessibilityAddTraits(.isButton)
            .accessibilityAction(.default, action)
    }
}

/// Shown in the bottom bar when changes are waiting and the live connection is down.
struct OfflineIndicator: View {
    let pendingCount: Int

    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: "icloud.slash")
            Text("Offline")
        }
        .font(.footnote)
        .foregroundStyle(.secondary)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(pendingCount == 1 ? "Offline, 1 change waiting to sync" : "Offline, \(pendingCount) changes waiting to sync")
    }
}

/// Stand-in until the settings screen (step 8.2) exists.
private struct SettingsPlaceholderSheet: View {
    let householdName: String
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            VStack(spacing: 8) {
                Image(systemName: "house")
                    .font(.largeTitle)
                    .foregroundStyle(.secondary)
                Text(householdName).font(.title2.bold())
                Text("Household settings are coming soon.")
                    .foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .navigationTitle("Household & Settings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
    }
}

#if DEBUG
#Preview("List") {
    ListScreen(householdName: "Home")
        .environmentObject(ListPreviewData.makeModel())
}

#Preview("Empty") {
    ListScreen(householdName: "Home")
        .environmentObject(ListPreviewData.makeModel(.empty))
}

#Preview("Offline, completed shown") {
    ListScreen(householdName: "Home", isLive: false)
        .environmentObject(ListPreviewData.makeModel(showCompleted: true, pendingEdit: true))
}
#endif
