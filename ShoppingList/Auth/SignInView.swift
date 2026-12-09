import SwiftUI

/// Signed-out flow: email entry, then "Check your email" with the 6-digit code.
struct SignInView: View {
    @EnvironmentObject private var session: SessionModel

    var body: some View {
        NavigationStack {
            if let login = session.pendingLogin {
                CodeEntryView(login: login)
            } else {
                EmailEntryView()
            }
        }
    }
}

// MARK: - Email

struct EmailEntryView: View {
    @EnvironmentObject private var session: SessionModel
    @State private var email = ""
    @FocusState private var emailFocused: Bool

    var body: some View {
        Form {
            Section {
                AuthHeader(
                    systemImage: "cart.fill",
                    title: "Shopping List",
                    message: "Sign in with your email. We'll send you a link and a code — no password needed."
                )
            }
            .listRowBackground(Color.clear)

            Section {
                TextField("Email", text: $email)
                    .keyboardType(.emailAddress)
                    .textContentType(.emailAddress)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .submitLabel(.continue)
                    .focused($emailFocused)
                    .onSubmit(submit)
            } footer: {
                VStack(alignment: .leading, spacing: 6) {
                    if let invite = session.pendingInviteCode {
                        Text("You'll join a household with invite code \(invite).")
                    }
                    if let error = session.errorMessage {
                        Text(error).foregroundColor(.red)
                    }
                }
            }

            Section {
                Button(action: submit) {
                    ProgressButtonLabel(title: "Continue", isWorking: session.isWorking)
                }
                .disabled(!SessionModel.isPlausibleEmail(trimmedEmail) || session.isWorking)
            }
        }
        .scrollDismissesKeyboard(.interactively)
        .navigationTitle("Sign In")
        .navigationBarTitleDisplayMode(.inline)
        .onAppear { if email.isEmpty { emailFocused = true } }
    }

    private var trimmedEmail: String { email.trimmingCharacters(in: .whitespacesAndNewlines) }

    private func submit() {
        guard SessionModel.isPlausibleEmail(trimmedEmail), !session.isWorking else { return }
        Task { await session.startLogin(email: trimmedEmail) }
    }
}

// MARK: - Code

struct CodeEntryView: View {
    @EnvironmentObject private var session: SessionModel
    let login: PendingLogin
    @State private var code = ""
    @FocusState private var codeFocused: Bool

    var body: some View {
        Form {
            Section {
                AuthHeader(systemImage: "envelope.badge.fill", title: "Check your email") {
                    Text("We sent a sign-in link and a 6-digit code to \(Text(login.email).bold()). Open the link on this iPhone, or enter the code below.")
                }
            }
            .listRowBackground(Color.clear)

            Section {
                TextField("6-digit code", text: $code)
                    .keyboardType(.numberPad)
                    .textContentType(.oneTimeCode)
                    .font(.system(.title2, design: .monospaced))
                    .multilineTextAlignment(.center)
                    .focused($codeFocused)
                    .disabled(session.isWorking)
                    .onChange(of: code) { newValue in
                        let digits = String(newValue.filter(\.isNumber).prefix(6))
                        if digits != newValue {
                            code = digits
                            return
                        }
                        if digits.count == 6 { submit() }
                    }
                    .accessibilityLabel("Sign-in code")
            } header: {
                Text("Code")
            } footer: {
                VStack(alignment: .leading, spacing: 6) {
                    if let notice = session.noticeMessage {
                        Text(notice).foregroundColor(.primary)
                    }
                    if let error = session.errorMessage {
                        Text(error).foregroundColor(.red)
                    } else if session.noticeMessage == nil {
                        Text("Got the email on another device? Type the 6-digit code from it here.")
                    }
                }
            }

            Section {
                if session.isWorking {
                    HStack {
                        Spacer()
                        ProgressView()
                        Spacer()
                    }
                }
                TimelineView(.periodic(from: .now, by: 1)) { context in
                    let remaining = session.resendRemaining(at: context.date)
                    Button(remaining > 0 ? "Send again in \(SessionModel.countdown(remaining))" : "Send Again") {
                        code = ""
                        Task { await session.resendEmail() }
                    }
                    .disabled(remaining > 0 || session.isWorking)
                    .accessibilityIdentifier("sendAgain")
                }
                Button("Use a Different Email") { session.cancelLogin() }
                    .disabled(session.isWorking)
            } footer: {
                Text("Didn't get it? Check your spam folder, or send it again. Sending again replaces the code: only the newest email works.")
            }
        }
        .scrollDismissesKeyboard(.interactively)
        .navigationTitle("Sign In")
        .navigationBarTitleDisplayMode(.inline)
        .onAppear { codeFocused = true }
    }

    private func submit() {
        guard code.count == 6, !session.isWorking else { return }
        Task { await session.verify(code: code) }
    }
}

// MARK: - Shared pieces

/// Centered icon + title + message at the top of a grouped form.
struct AuthHeader<Message: View>: View {
    let systemImage: String
    let title: String
    let message: Message

    init(systemImage: String, title: String, message: String) where Message == Text {
        self.systemImage = systemImage
        self.title = title
        self.message = Text(message)
    }

    init(systemImage: String, title: String, @ViewBuilder message content: () -> Message) {
        self.systemImage = systemImage
        self.title = title
        self.message = content()
    }

    var body: some View {
        VStack(spacing: 10) {
            Image(systemName: systemImage)
                .font(.system(size: 44, weight: .semibold))
                .foregroundStyle(.tint)
                .accessibilityHidden(true)
            Text(title)
                .font(.title2.bold())
                .multilineTextAlignment(.center)
            message
                .font(.subheadline)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 8)
    }
}

/// A full-width, bold button title that turns into a spinner while working.
struct ProgressButtonLabel: View {
    let title: String
    let isWorking: Bool

    var body: some View {
        HStack {
            Spacer()
            if isWorking {
                ProgressView()
            } else {
                Text(title).bold()
            }
            Spacer()
        }
    }
}
