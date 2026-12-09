import SwiftUI

/// Screens pushed from the settings form.
enum SettingsPage: String, Hashable {
    case staples
    case tokens
    case connections
    #if DEBUG
    case captures
    #endif
}

/// "Household & Settings" (plan step 8.2), presented as a sheet from the list screen: household name, members and
/// invites; recipe staples and AI cleanup; personal access tokens and connected apps; the account, Leave Household and
/// Sign Out.
struct SettingsView: View {
    @StateObject private var model: SettingsModel
    @ObservedObject private var session: SessionModel
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL

    @State private var path: [SettingsPage]
    @State private var householdName = ""
    @State private var userName = ""
    @FocusState private var focus: Field?
    @State private var removingMember: User?
    @State private var confirmsLeave = false
    @State private var confirmsSignOut = false
    @State private var confirmsSignOutOthers = false

    private enum Field { case householdName, userName }

    init(api: any SettingsAPI, session: SessionModel, initialPath: [SettingsPage] = []) {
        _model = StateObject(wrappedValue: SettingsModel(api: api, session: session))
        self.session = session
        _path = State(initialValue: initialPath)
    }

    init(model: SettingsModel, initialPath: [SettingsPage] = []) {
        _model = StateObject(wrappedValue: model)
        session = model.session
        _path = State(initialValue: initialPath)
    }

    var body: some View {
        NavigationStack(path: $path) {
            form
                .navigationTitle("Settings")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Done") { dismiss() }
                    }
                }
                .navigationDestination(for: SettingsPage.self) { page in
                    destination(for: page)
                }
        }
        .task { await model.load() }
        .alert("Something Went Wrong", isPresented: isPresent($model.actionError)) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(model.actionError ?? "")
        }
        .sheet(item: $model.createdInvite) { invite in
            InviteSheet(invite: invite, householdName: model.household?.name ?? "")
        }
        .sheet(item: tokenSheetBinding) { token in
            NewTokenSheet(token: token)
        }
    }

    // MARK: Form

    private var form: some View {
        Form {
            householdSection
            if model.household != nil {
                invitesSection
                recipesSection
                connectionsSection
            }
            accountSection
            sessionSection
            #if DEBUG
            Section("Developer") {
                ShareCaptureToggle()
                NavigationLink(value: SettingsPage.captures) {
                    Label("Paprika Captures", systemImage: "ladybug")
                }
            }
            #endif
        }
        .refreshable { await model.load() }
        .confirmationDialog(
            removeMemberTitle, isPresented: isPresent($removingMember), titleVisibility: .visible, presenting: removingMember
        ) { member in
            Button("Remove Member", role: .destructive) {
                Task { await model.removeMember(member) }
            }
        } message: { _ in
            Text("They will lose access to the list until they are invited again.")
        }
        .confirmationDialog(leaveTitle, isPresented: $confirmsLeave, titleVisibility: .visible) {
            Button("Leave Household", role: .destructive) {
                Task { await model.leaveHousehold() }
            }
        } message: {
            Text("You'll need a new invite to join again. The list is removed from this device.")
        }
        .confirmationDialog("Sign out of Shopping List?", isPresented: $confirmsSignOut, titleVisibility: .visible) {
            Button("Sign Out", role: .destructive) {
                Task { await model.signOut() }
            }
        } message: {
            Text("The list and any recipes waiting to be added are removed from this device.")
        }
        .confirmationDialog("Sign out other devices?", isPresented: $confirmsSignOutOthers, titleVisibility: .visible) {
            Button("Sign Out Other Devices", role: .destructive) {
                Task { await model.signOutOtherDevices() }
            }
        } message: {
            Text("Every other iPhone or Mac signed in to your account has to sign in again. This device stays signed in.")
        }
        .onAppear(perform: syncFields)
        .onChange(of: model.household?.name) { _ in syncFields() }
        .onChange(of: session.account?.user.name) { _ in syncFields() }
        .onChange(of: focus) { [focus] _ in
            // Leaving a name field saves it, like pressing Return.
            switch focus {
            case .householdName: Task { await saveHouseholdName() }
            case .userName: Task { await saveUserName() }
            case nil: break
            }
        }
    }

    @ViewBuilder
    private var householdSection: some View {
        Section {
            if let household = model.household {
                TextField("Household Name", text: $householdName)
                    .font(.body.weight(.semibold))
                    .focused($focus, equals: .householdName)
                    .submitLabel(.done)
                    .onSubmit { Task { await saveHouseholdName() } }
                    .accessibilityLabel("Household name")
                ForEach(household.members) { member in
                    MemberRow(member: member, isSelf: model.isSelf(member))
                        .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                            if !model.isSelf(member) {
                                Button {
                                    removingMember = member
                                } label: {
                                    Label("Remove", systemImage: "person.badge.minus")
                                }
                                .tint(.red)
                            }
                        }
                }
            } else if let loadError = model.loadError {
                VStack(alignment: .leading, spacing: 8) {
                    Label("Couldn't load the household", systemImage: "exclamationmark.triangle")
                        .font(.headline)
                    Text(loadError)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    Button("Try Again") { Task { await model.load() } }
                        .buttonStyle(.bordered)
                }
                .padding(.vertical, 4)
            } else {
                HStack {
                    Spacer()
                    ProgressView()
                    Spacer()
                }
                .padding(.vertical, 8)
            }
        } header: {
            Text("Household")
        } footer: {
            if let household = model.household, household.members.count > 1 {
                Text("Swipe a member to remove them from the household.")
            }
        }
    }

    private var invitesSection: some View {
        Section {
            ForEach(model.invites) { invite in
                InviteRow(invite: invite)
                    .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                        Button {
                            Task { await model.revokeInvite(invite) }
                        } label: {
                            Label("Revoke", systemImage: "xmark.circle")
                        }
                        .tint(.red)
                    }
            }
            Button {
                Task { await model.createInvite() }
            } label: {
                Label("Invite Member", systemImage: "person.badge.plus")
            }
            .disabled(model.isWorking)
        } header: {
            Text("Invites")
        } footer: {
            Text(model.invites.isEmpty
                ? "Invite links work for 7 days and can be used by several people."
                : "Invite links work for 7 days and can be used by several people. Swipe an invite to revoke it.")
        }
    }

    private var recipesSection: some View {
        Section {
            NavigationLink(value: SettingsPage.staples) {
                LabeledContent {
                    Text("\(model.staples.count)")
                } label: {
                    Label("Staples", systemImage: "takeoutbag.and.cup.and.straw")
                }
            }
            if model.household?.llmAvailable == true {
                Toggle(isOn: llmCleanupBinding) {
                    Label("Clean Up Ingredients with AI", systemImage: "wand.and.stars")
                }
            }
        } header: {
            Text("Recipes")
        } footer: {
            if model.household?.llmAvailable == true {
                Text("Staples are skipped when a recipe is added to the list. AI cleanup tidies ingredient names when recipes are imported.")
            } else {
                Text("Staples are skipped when a recipe is added to the list.")
            }
        }
    }

    private var connectionsSection: some View {
        Section {
            NavigationLink(value: SettingsPage.tokens) {
                LabeledContent {
                    Text("\(model.tokens.count)")
                } label: {
                    Label("Personal Access Tokens", systemImage: "key")
                }
            }
            NavigationLink(value: SettingsPage.connections) {
                LabeledContent {
                    Text("\(model.connections.count)")
                } label: {
                    Label("Connected Apps", systemImage: "app.connected.to.app.below.fill")
                }
            }
            Button {
                openURL(model.connectURL)
            } label: {
                Label("Connect an Agent…", systemImage: "terminal")
            }
            CopyableValueRow(title: "MCP Server", value: model.mcpURL.absoluteString)
        } header: {
            Text("Connections")
        } footer: {
            Text("Add the MCP server URL to Claude or ChatGPT to let them edit the list; apps that sign in show up under Connected Apps. For an agent on a server, like OpenClaw, use Connect an Agent to get a token in the browser.")
        }
    }

    private var accountSection: some View {
        Section("Account") {
            if let account = session.account {
                LabeledContent("Name") {
                    TextField("Your Name", text: $userName)
                        .multilineTextAlignment(.trailing)
                        .focused($focus, equals: .userName)
                        .submitLabel(.done)
                        .onSubmit { Task { await saveUserName() } }
                        .accessibilityLabel("Your name")
                }
                LabeledContent("Email", value: account.user.email)
            }
        }
    }

    private var sessionSection: some View {
        Section {
            if model.household != nil {
                Button("Leave Household", role: .destructive) { confirmsLeave = true }
            }
            Button("Sign Out Other Devices", role: .destructive) { confirmsSignOutOthers = true }
                .disabled(model.isWorking)
            Button("Sign Out", role: .destructive) { confirmsSignOut = true }
        } footer: {
            if let message = model.otherDevicesMessage {
                Text(message)
            }
        }
    }

    @ViewBuilder
    private func destination(for page: SettingsPage) -> some View {
        switch page {
        case .staples: StaplesView(model: model)
        case .tokens: AccessTokensView(model: model)
        case .connections: ConnectedAppsView(model: model)
        #if DEBUG
        case .captures: CaptureListView()
        #endif
        }
    }

    // MARK: Helpers

    /// Saves, then shows what the server has (an empty, unchanged or rejected name goes back to the saved one).
    private func saveHouseholdName() async {
        await model.renameHousehold(to: householdName)
        syncFields()
    }

    private func saveUserName() async {
        await model.updateName(userName)
        syncFields()
    }

    private func syncFields() {
        if focus != .householdName { householdName = model.household?.name ?? "" }
        if focus != .userName { userName = session.account?.user.name ?? "" }
    }

    private var llmCleanupBinding: Binding<Bool> {
        Binding(
            get: { model.household?.settings.llmCleanup ?? false },
            set: { enabled in Task { await model.setLLMCleanup(enabled) } }
        )
    }

    private var tokenSheetBinding: Binding<AccessToken?> {
        Binding(get: { model.createdToken }, set: { if $0 == nil { model.dismissCreatedToken() } })
    }

    private var removeMemberTitle: String {
        guard let member = removingMember else { return "" }
        let name = member.name.isEmpty ? member.email : member.name
        return "Remove \(name) from \(model.household?.name ?? "the household")?"
    }

    private var leaveTitle: String {
        "Leave \(model.household?.name ?? "the household")?"
    }

    private func isPresent<T>(_ binding: Binding<T?>) -> Binding<Bool> {
        Binding(get: { binding.wrappedValue != nil }, set: { if !$0 { binding.wrappedValue = nil } })
    }
}

// MARK: - Rows

private struct MemberRow: View {
    let member: User
    let isSelf: Bool

    var body: some View {
        HStack {
            Image(systemName: "person.crop.circle.fill")
                .font(.title2)
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(member.name.isEmpty ? member.email : member.name)
                if !member.name.isEmpty {
                    Text(member.email)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
            }
            Spacer()
            if isSelf {
                Text("You")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

private struct InviteRow: View {
    let invite: Invite

    var body: some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text(invite.code)
                    .font(.body.monospaced())
                Text("Expires \(invite.expiresAt.formatted(date: .abbreviated, time: .omitted))")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            ShareLink(
                item: SettingsModel.shareText(for: invite),
                preview: SharePreview("Shopping list invite")
            ) {
                Image(systemName: "square.and.arrow.up")
            }
            .buttonStyle(.borderless)
            .accessibilityLabel("Share invite \(invite.code)")
        }
    }
}

/// A labelled value (URL, token) with a copy button that confirms briefly.
struct CopyableValueRow: View {
    let title: String
    let value: String
    @State private var copied = false

    var body: some View {
        HStack(alignment: .center) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                Text(value)
                    .font(.footnote.monospaced())
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                    .lineLimit(2)
            }
            Spacer()
            Button {
                UIPasteboard.general.string = value
                copied = true
                Task { @MainActor in
                    try? await Task.sleep(nanoseconds: 1_500_000_000)
                    copied = false
                }
            } label: {
                Image(systemName: copied ? "checkmark" : "doc.on.doc")
            }
            .buttonStyle(.borderless)
            .accessibilityLabel(copied ? "Copied" : "Copy \(title)")
        }
    }
}

/// Relative "last used" text shared by the token and connection rows.
enum SettingsFormat {
    static func lastUsed(_ date: Date?, now: Date = Date()) -> String {
        guard let date else { return "Never used" }
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .full
        return "Last used \(formatter.localizedString(for: date, relativeTo: now))"
    }

    static func created(_ date: Date) -> String {
        "Created \(date.formatted(date: .abbreviated, time: .omitted))"
    }
}
