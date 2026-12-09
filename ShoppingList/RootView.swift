import SwiftUI

/// Shows the sign-in flow, household onboarding or the list by session state; routes Universal Links; runs
/// `SyncCoordinator` from the scene phase only while the session is ready.
struct RootView: View {
    /// Handed to the settings screen.
    let settingsAPI: any SettingsAPI

    @EnvironmentObject private var session: SessionModel
    @EnvironmentObject private var sync: SyncCoordinator
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        content
            .onOpenURL { url in
                Task { await session.handle(url: url) }
            }
            .onContinueUserActivity(NSUserActivityTypeBrowsingWeb) { activity in
                guard let url = activity.webpageURL else { return }
                Task { await session.handle(url: url) }
            }
            .task { await session.refreshAccount() }
            .onAppear { updateSync(phase: scenePhase) }
            .onChange(of: session.state.isReady) { _ in updateSync(phase: scenePhase) }
            // Switching household while ready clears the local list and stops sync; start it again for the new one.
            .onChange(of: session.account?.household?.id) { _ in updateSync(phase: scenePhase) }
            .onChange(of: scenePhase) { phase in
                updateSync(phase: phase)
                if phase == .active, session.state != .signedOut {
                    Task { await session.refreshAccount() }
                }
            }
            .alert("Already in a Household", isPresented: alertIsPresented) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(session.alertMessage ?? "")
            }
    }

    @ViewBuilder
    private var content: some View {
        switch session.state {
        case .restoring:
            RestoringView()
        case .signedOut:
            SignInView()
        case .needsHousehold(let account):
            NeedsHouseholdView(account: account)
        case .ready:
            SignedInRoot(settingsAPI: settingsAPI)
        }
    }

    private var alertIsPresented: Binding<Bool> {
        Binding(
            get: { session.alertMessage != nil },
            set: { if !$0 { session.alertMessage = nil } }
        )
    }

    /// Sync runs only when signed in with a household; `onChange(of: scenePhase)` skips the initial value, so becoming
    /// ready while active starts it here too.
    private func updateSync(phase: ScenePhase) {
        if session.state.isReady {
            sync.scenePhaseChanged(phase)
        } else {
            sync.enteredBackground()
        }
    }
}

/// The list, with the settings sheet and sync problems shown as a small banner.
private struct SignedInRoot: View {
    let settingsAPI: any SettingsAPI

    @EnvironmentObject private var session: SessionModel
    @EnvironmentObject private var sync: SyncCoordinator
    @State private var showsSettings = false

    var body: some View {
        ListScreen(
            householdName: session.account?.household?.name ?? "Shopping List",
            isLive: sync.isLive,
            onOpenSettings: { showsSettings = true }
        )
        .overlay(alignment: .top) {
            SyncErrorBanner(message: $sync.lastError)
        }
        .sheet(isPresented: $showsSettings) {
            SettingsView(api: settingsAPI, session: session)
        }
    }
}

/// Non-blocking message for a sync problem (`SyncCoordinator.lastError`): slides in at the top, goes away after a few
/// seconds or when tapped.
struct SyncErrorBanner: View {
    @Binding var message: String?

    var body: some View {
        ZStack {
            if let message {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .foregroundStyle(.orange)
                    Text(message)
                        .font(.subheadline)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .shadow(color: .black.opacity(0.12), radius: 8, y: 2)
                .padding(.horizontal, 16)
                .padding(.top, 4)
                .onTapGesture { dismiss() }
                .transition(.move(edge: .top).combined(with: .opacity))
                .accessibilityElement(children: .combine)
                .accessibilityAddTraits(.isButton)
                .accessibilityHint("Dismisses the message")
                .task(id: message) {
                    UIAccessibility.post(notification: .announcement, argument: message)
                    try? await Task.sleep(nanoseconds: 5_000_000_000)
                    guard !Task.isCancelled else { return }
                    dismiss()
                }
            }
        }
        .animation(.spring(response: 0.35, dampingFraction: 0.85), value: message)
    }

    private func dismiss() {
        message = nil
    }
}

/// A token is stored but the account isn't known yet.
private struct RestoringView: View {
    @EnvironmentObject private var session: SessionModel

    var body: some View {
        VStack(spacing: 16) {
            if session.restoreFailed {
                Image(systemName: "wifi.exclamationmark")
                    .font(.system(size: 44))
                    .foregroundStyle(.secondary)
                Text("Can't Reach the Server")
                    .font(.title2.bold())
                Text("Check your connection and try again.")
                    .foregroundStyle(.secondary)
                Button("Try Again") { Task { await session.refreshAccount() } }
                    .buttonStyle(.borderedProminent)
                Button("Sign Out", role: .destructive) { Task { await session.signOut() } }
            } else {
                ProgressView()
                Text("Signing in…")
                    .foregroundStyle(.secondary)
            }
        }
        .multilineTextAlignment(.center)
        .padding()
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(.systemGroupedBackground))
    }
}
