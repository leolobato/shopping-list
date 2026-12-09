import SwiftUI

/// Ingredients skipped when a recipe is added (salt, pepper, water…): add with the field, swipe to delete.
struct StaplesView: View {
    @ObservedObject var model: SettingsModel
    @State private var newStaple = ""
    @FocusState private var isAdding: Bool

    var body: some View {
        Form {
            Section {
                HStack {
                    Image(systemName: "plus.circle.fill")
                        .foregroundStyle(Color.accentColor)
                        .accessibilityHidden(true)
                    TextField("Add Staple", text: $newStaple)
                        .focused($isAdding)
                        .submitLabel(.done)
                        .autocorrectionDisabled()
                        .onSubmit(add)
                }
                ForEach(model.staples, id: \.self) { staple in
                    Text(staple)
                }
                .onDelete { offsets in
                    Task { await model.removeStaples(at: offsets) }
                }
            } footer: {
                Text("These ingredients are left unchecked in a recipe preview and skipped when a recipe is added directly.")
            }
        }
        .navigationTitle("Staples")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if !model.staples.isEmpty {
                EditButton()
            }
        }
        .refreshable { await model.load() }
    }

    private func add() {
        let staple = newStaple
        newStaple = ""
        guard !staple.trimmingCharacters(in: .whitespaces).isEmpty else { return }
        isAdding = true // keep the keyboard up for the next one
        Task { await model.addStaple(staple) }
    }
}

/// Personal access tokens for MCP clients that take a header (OpenClaw, Claude Code): create, see once, revoke.
struct AccessTokensView: View {
    @ObservedObject var model: SettingsModel
    @State private var isNaming = false
    @State private var tokenName = ""
    @State private var revoking: AccessToken?

    var body: some View {
        Form {
            Section {
                if model.tokens.isEmpty {
                    Text("No tokens yet.")
                        .foregroundStyle(.secondary)
                }
                ForEach(model.tokens) { token in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(token.name)
                        Text("\(SettingsFormat.created(token.createdAt)) · \(SettingsFormat.lastUsed(token.lastUsedAt))")
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                    .accessibilityElement(children: .combine)
                    .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                        Button {
                            revoking = token
                        } label: {
                            Label("Revoke", systemImage: "xmark.circle")
                        }
                        .tint(.red)
                    }
                }
            } footer: {
                Text("Tokens let tools like OpenClaw or Claude Code edit the list on your behalf. Swipe a token to revoke it.")
            }
            Section {
                Button {
                    tokenName = ""
                    isNaming = true
                } label: {
                    Label("New Token", systemImage: "plus")
                }
                .disabled(model.isWorking)
            }
        }
        .navigationTitle("Access Tokens")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await model.load() }
        .alert("New Token", isPresented: $isNaming) {
            TextField("Name", text: $tokenName)
            Button("Cancel", role: .cancel) {}
            Button("Create") {
                let name = tokenName
                Task { await model.createToken(name: name) }
            }
        } message: {
            Text("Name it after the tool that will use it, like “OpenClaw”.")
        }
        .confirmationDialog(
            "Revoke “\(revoking?.name ?? "")”?",
            isPresented: Binding(get: { revoking != nil }, set: { if !$0 { revoking = nil } }),
            titleVisibility: .visible,
            presenting: revoking
        ) { token in
            Button("Revoke Token", role: .destructive) {
                Task { await model.revokeToken(token) }
            }
        } message: { _ in
            Text("Tools using this token lose access to the list.")
        }
    }
}

/// OAuth grants made by MCP clients (Claude, ChatGPT…): client name, last used, revoke.
struct ConnectedAppsView: View {
    @ObservedObject var model: SettingsModel
    @State private var revoking: Connection?

    var body: some View {
        Form {
            Section {
                if model.connections.isEmpty {
                    Text("No connected apps.")
                        .foregroundStyle(.secondary)
                }
                ForEach(model.connections) { connection in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(connection.clientName)
                        Text(SettingsFormat.lastUsed(connection.lastUsedAt))
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                    .accessibilityElement(children: .combine)
                    .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                        Button {
                            revoking = connection
                        } label: {
                            Label("Revoke", systemImage: "xmark.circle")
                        }
                        .tint(.red)
                    }
                }
            } footer: {
                Text("Apps appear here after you sign in to them with your email. Swipe an app to disconnect it.")
            }
            Section {
                CopyableValueRow(title: "MCP Server", value: model.mcpURL.absoluteString)
            }
        }
        .navigationTitle("Connected Apps")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await model.load() }
        .confirmationDialog(
            "Disconnect “\(revoking?.clientName ?? "")”?",
            isPresented: Binding(get: { revoking != nil }, set: { if !$0 { revoking = nil } }),
            titleVisibility: .visible,
            presenting: revoking
        ) { connection in
            Button("Disconnect", role: .destructive) {
                Task { await model.revokeConnection(connection) }
            }
        } message: { _ in
            Text("The app loses access to the list until you connect it again.")
        }
    }
}

// MARK: - Sheets

/// Shown right after "Invite Member": the code, and a share button for the link + code.
struct InviteSheet: View {
    let invite: Invite
    let householdName: String
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            VStack(spacing: 20) {
                Image(systemName: "person.badge.plus")
                    .font(.system(size: 44))
                    .foregroundStyle(Color.accentColor)
                    .accessibilityHidden(true)
                Text(householdName.isEmpty ? "Invite to the household" : "Invite to \(householdName)")
                    .font(.title2.bold())
                    .multilineTextAlignment(.center)
                Text(invite.code)
                    .font(.system(.largeTitle, design: .monospaced).weight(.semibold))
                    .textSelection(.enabled)
                    .accessibilityLabel("Invite code \(invite.code.map(String.init).joined(separator: " "))")
                Text("Share the link, or have them enter this code after signing in. It works for 7 days, until \(invite.expiresAt.formatted(date: .abbreviated, time: .omitted)).")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
                ShareLink(
                    item: SettingsModel.shareText(for: invite),
                    preview: SharePreview("Shopping list invite")
                ) {
                    Label("Share Invite", systemImage: "square.and.arrow.up")
                        .font(.headline)
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                Spacer()
            }
            .padding(24)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

/// Shows a just-created personal access token once, with a copy button.
struct NewTokenSheet: View {
    let token: AccessToken
    @Environment(\.dismiss) private var dismiss
    @State private var copied = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    // One line, scaled down: tokens contain `-` and `_`, so wrapping (with automatic hyphens) would be
                    // ambiguous to anyone reading it off the screen.
                    Text(token.token ?? "")
                        .font(.body.monospaced())
                        .lineLimit(1)
                        .minimumScaleFactor(0.4)
                        .textSelection(.enabled)
                        .accessibilityLabel("Token")
                    Button {
                        UIPasteboard.general.string = token.token
                        copied = true
                    } label: {
                        Label(copied ? "Copied" : "Copy Token", systemImage: copied ? "checkmark" : "doc.on.doc")
                    }
                } header: {
                    Text(token.name)
                } footer: {
                    Text("Use as `Authorization: Bearer <token>` for OpenClaw or Claude Code. Copy it now: it won't be shown again.")
                }
            }
            .navigationTitle("Token Created")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
        .interactiveDismissDisabled(!copied)
    }
}
