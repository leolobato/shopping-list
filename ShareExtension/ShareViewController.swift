import SwiftUI
import UIKit

/// Share Extension entry point (plan 9.1/9.2): hosts `ShareView`, collects the shared attachments and runs
/// `ShareFlowModel` (sign-in check → parse → preview → import, or the outbox when offline).
final class ShareViewController: UIViewController {
    private let model = ShareFlowModel(backend: LiveRecipeShareBackend())
    private var work: Task<Void, Never>?

    override func viewDidLoad() {
        super.viewDidLoad()
        model.onFinish = { [weak self] in self?.complete() }
        let root = ShareView(model: model, onCancel: { [weak self] in self?.cancel() }, onClose: { [weak self] in self?.complete() })
        let host = UIHostingController(rootView: root)
        addChild(host)
        host.view.frame = view.bounds
        host.view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(host.view)
        host.didMove(toParent: self)

        guard model.checkSignedIn() else { return }
        let items = (extensionContext?.inputItems as? [NSExtensionItem]) ?? []
        work = Task { @MainActor [model] in
            let input = await ShareInputLoader.load(items: items)
            await model.start(input: input)
        }
    }

    private func complete() {
        extensionContext?.completeRequest(returningItems: nil)
    }

    private func cancel() {
        model.cancel()
        work?.cancel()
        extensionContext?.cancelRequest(withError: NSError(domain: NSCocoaErrorDomain, code: NSUserCancelledError))
    }
}
