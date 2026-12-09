import SwiftUI

/// Signed in without a household: join with an invite code, or create one (only when the server allows it).
struct NeedsHouseholdView: View {
    @EnvironmentObject private var session: SessionModel
    let account: Account

    private enum Action { case join, create }

    @State private var inviteCode = ""
    @State private var householdName = ""
    @State private var lastAction: Action?
    @FocusState private var focusedField: Action?

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    AuthHeader(
                        systemImage: "house.fill",
                        title: "Set Up Your Household",
                        message: "Your list is shared with everyone in your household."
                    )
                }
                .listRowBackground(Color.clear)

                Section {
                    TextField("Invite code", text: $inviteCode)
                        .font(.system(.body, design: .monospaced))
                        .textInputAutocapitalization(.characters)
                        .autocorrectionDisabled()
                        .submitLabel(.join)
                        .focused($focusedField, equals: .join)
                        .onSubmit(join)
                        .onChange(of: inviteCode) { newValue in
                            let normalized = InviteCode.normalize(newValue)
                            if normalized != newValue { inviteCode = normalized }
                        }
                    Button(action: join) {
                        ProgressButtonLabel(title: "Join Household", isWorking: session.isWorking && lastAction == .join)
                    }
                    .disabled(!InviteCode.isComplete(inviteCode) || session.isWorking)
                } header: {
                    Text("Join with an Invite Code")
                } footer: {
                    footer(for: .join, hint: "Ask someone in the household to send you an invite from Settings. Opening the invite link fills this in.")
                }

                if account.canCreateHousehold {
                    Section {
                        TextField("Household name", text: $householdName)
                            .textInputAutocapitalization(.words)
                            .submitLabel(.done)
                            .focused($focusedField, equals: .create)
                            .onSubmit(create)
                        Button(action: create) {
                            ProgressButtonLabel(title: "Create Household", isWorking: session.isWorking && lastAction == .create)
                        }
                        .disabled(trimmedName.isEmpty || session.isWorking)
                    } header: {
                        Text("Create a Household")
                    } footer: {
                        footer(for: .create, hint: "You can invite others once it's set up.")
                    }
                }

                Section {
                    Button("Sign Out", role: .destructive) {
                        Task { await session.signOut() }
                    }
                } footer: {
                    Text("Signed in as \(account.user.email).")
                }
            }
            .scrollDismissesKeyboard(.interactively)
            .navigationTitle("Welcome")
            .onAppear(perform: prefillInvite)
            .onChange(of: session.suggestedInviteCode) { _ in prefillInvite() }
        }
    }

    private var trimmedName: String { householdName.trimmingCharacters(in: .whitespacesAndNewlines) }

    @ViewBuilder
    private func footer(for action: Action, hint: String) -> some View {
        if let error = session.errorMessage, lastAction == action || (lastAction == nil && action == .join) {
            Text(error).foregroundColor(.red)
        } else {
            Text(hint)
        }
    }

    private func prefillInvite() {
        if let code = session.suggestedInviteCode, inviteCode != code {
            inviteCode = code
            lastAction = .join
        }
    }

    private func join() {
        guard InviteCode.isComplete(inviteCode), !session.isWorking else { return }
        lastAction = .join
        focusedField = nil
        Task { await session.join(inviteCode: inviteCode) }
    }

    private func create() {
        guard !trimmedName.isEmpty, !session.isWorking else { return }
        lastAction = .create
        focusedField = nil
        Task { await session.createHousehold(name: trimmedName) }
    }
}
