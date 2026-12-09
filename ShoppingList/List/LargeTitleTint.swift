import SwiftUI
import UIKit

/// Colors the large navigation title with the accent color (iOS 16 has no SwiftUI API for it). Applies to the navigation
/// bar of the stack this view sits in only, not app-wide like `UINavigationBar.appearance()`. Use as `.background(…)`.
struct LargeTitleTint: UIViewControllerRepresentable {
    var color: UIColor = UIColor(named: "AccentColor") ?? .systemOrange

    func makeUIViewController(context: Context) -> Controller {
        Controller(color: color)
    }

    func updateUIViewController(_ controller: Controller, context: Context) {
        controller.color = color
        controller.apply()
    }

    final class Controller: UIViewController {
        var color: UIColor

        init(color: UIColor) {
            self.color = color
            super.init(nibName: nil, bundle: nil)
            view.isUserInteractionEnabled = false
        }

        @available(*, unavailable)
        required init?(coder: NSCoder) { fatalError("init(coder:) is not supported") }

        override func didMove(toParent parent: UIViewController?) {
            super.didMove(toParent: parent)
            apply()
        }

        override func viewWillAppear(_ animated: Bool) {
            super.viewWillAppear(animated)
            apply()
        }

        func apply() {
            guard let bar = navigationController?.navigationBar else { return }
            bar.largeTitleTextAttributes = [.foregroundColor: color]
            // Appearances are copied on set: tint copies and assign them back (leaving nil ones nil keeps the defaults).
            bar.standardAppearance = tinted(bar.standardAppearance)
            if let edge = bar.scrollEdgeAppearance { bar.scrollEdgeAppearance = tinted(edge) }
            if let compact = bar.compactAppearance { bar.compactAppearance = tinted(compact) }
        }

        private func tinted(_ appearance: UINavigationBarAppearance) -> UINavigationBarAppearance {
            let copy = appearance.copy()
            copy.largeTitleTextAttributes[.foregroundColor] = color
            return copy
        }
    }
}
