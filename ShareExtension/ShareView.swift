import SwiftUI

/// The share sheet: a compact, Reminders-like preview of the recipe's ingredients (or a plain list's lines) with
/// checkmarks (plan 9.2, D11).
struct ShareView: View {
    @ObservedObject var model: ShareFlowModel
    var onCancel: () -> Void
    var onClose: () -> Void

    var body: some View {
        NavigationStack {
            content
                .navigationTitle(model.navigationTitle)
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel", action: onCancel)
                            .disabled(model.phase == .importing)
                    }
                }
        }
        .tint(.orange)
    }

    @ViewBuilder
    private var content: some View {
        switch model.phase {
        case .loading:
            ProgressView("Reading…")
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        case .notSignedIn:
            MessageView(systemImage: "person.crop.circle.badge.exclamationmark", title: ShareFlowModel.signInMessage,
                        message: nil, onClose: onClose)
        case .preview, .importing:
            PreviewList(model: model)
        case .done(let count):
            MessageView(systemImage: "checkmark.circle.fill",
                        title: count == 1 ? "Added 1 item" : "Added \(count) items", message: nil, onClose: nil)
        case .savedForLater:
            MessageView(systemImage: "tray.and.arrow.down.fill", title: ShareFlowModel.savedMessage, message: nil, onClose: nil)
        case .failed(let title, let message):
            MessageView(systemImage: "exclamationmark.triangle.fill", title: title, message: message, onClose: onClose)
        }
    }
}

private struct PreviewList: View {
    @ObservedObject var model: ShareFlowModel

    var body: some View {
        List {
            Section {
                TextField(model.namePlaceholder, text: $model.recipeName)
                    .font(.headline)
                    .submitLabel(.done)
            } footer: {
                Text("Becomes the group name on your list.")
            }
            Section {
                ForEach(model.ingredients) { ingredient in
                    IngredientRow(ingredient: ingredient, showsStaple: !model.isList) { model.toggle(ingredient) }
                }
            } header: {
                Text(model.itemsHeader)
            }
        }
        .listStyle(.insetGrouped)
        .environment(\.defaultMinListRowHeight, 40)
        .disabled(model.phase == .importing)
        .safeAreaInset(edge: .bottom) {
            Button {
                Task { await model.add() }
            } label: {
                Group {
                    if model.phase == .importing {
                        ProgressView().tint(.white)
                    } else {
                        Text(model.addButtonTitle).fontWeight(.semibold)
                    }
                }
                .frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            .disabled(!model.canAdd)
            .padding(.horizontal)
            .padding(.vertical, 8)
            .background(.bar)
        }
    }
}

private struct IngredientRow: View {
    let ingredient: ParsedIngredient
    let showsStaple: Bool
    let toggle: () -> Void

    var body: some View {
        Button(action: toggle) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Image(systemName: ingredient.include ? "checkmark.circle.fill" : "circle")
                    .font(.title3)
                    .foregroundColor(ingredient.include ? .orange : Color(uiColor: .tertiaryLabel))
                VStack(alignment: .leading, spacing: 2) {
                    Text(ingredient.name)
                        .foregroundColor(ingredient.include ? .primary : .secondary)
                    if let note = ingredient.note, !note.isEmpty {
                        Text(note)
                            .font(.subheadline)
                            .foregroundColor(.secondary)
                    }
                    if showsStaple && ingredient.isStaple {
                        Text("staple")
                            .font(.caption2)
                            .foregroundColor(.secondary)
                    }
                }
                Spacer(minLength: 0)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(ingredient.include ? .isSelected : [])
        .accessibilityHint(ingredient.include ? "Will be added" : "Won't be added")
    }
}

private struct MessageView: View {
    let systemImage: String
    let title: String
    let message: String?
    let onClose: (() -> Void)?

    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: systemImage)
                .font(.system(size: 44))
                .foregroundColor(.orange)
            Text(title)
                .font(.headline)
                .multilineTextAlignment(.center)
            if let message, !message.isEmpty {
                Text(message)
                    .font(.subheadline)
                    .foregroundColor(.secondary)
                    .multilineTextAlignment(.center)
            }
            if let onClose {
                Button("Close", action: onClose)
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .padding(.top, 8)
            }
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}
