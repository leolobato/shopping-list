import SwiftUI

@main
struct ShoppingListApp: App {
    @StateObject private var environment = AppEnvironment()

    var body: some Scene {
        WindowGroup {
            // DEBUG launch arguments (`-UIPreviewList`, `-UIPreviewSettings`) show sample data without signing in or syncing.
            if let harness = SettingsPreviewHarness.makeIfRequested() ?? ListPreviewHarness.makeIfRequested() {
                harness
                    .tint(.orange)
            } else {
                RootView(settingsAPI: environment.api)
                    .environmentObject(environment.session)
                    .environmentObject(environment.sync)
                    .environmentObject(environment.list)
                    .tint(.orange)
            }
        }
    }
}
