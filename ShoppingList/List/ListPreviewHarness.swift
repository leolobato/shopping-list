import SwiftUI

/// DEBUG-only way to look at `ListScreen` with sample data on a simulator, without signing in.
///
/// Launch with `-UIPreviewList` (add `-UIPreviewListEmpty` for the empty state, `-UIPreviewListOffline` for the offline
/// indicator with completed items shown). The app root calls `makeIfRequested()` and shows the returned view instead of
/// its normal content. Always nil in Release builds.
enum ListPreviewHarness {
    @MainActor
    static func makeIfRequested(arguments: [String] = ProcessInfo.processInfo.arguments) -> AnyView? {
        #if DEBUG
        guard arguments.contains("-UIPreviewList") else { return nil }
        let empty = arguments.contains("-UIPreviewListEmpty")
        let offline = arguments.contains("-UIPreviewListOffline")
        return AnyView(HarnessRoot(empty: empty, offline: offline))
        #else
        return nil
        #endif
    }
}

#if DEBUG
private struct HarnessRoot: View {
    @StateObject private var model: ListViewModel
    private let offline: Bool

    init(empty: Bool, offline: Bool) {
        self.offline = offline
        _model = StateObject(wrappedValue: ListPreviewData.makeModel(
            empty ? .empty : ListPreviewData.sample,
            showCompleted: offline,
            pendingEdit: offline,
            suiteName: "ListPreviewHarness"
        ))
    }

    var body: some View {
        ListScreen(householdName: "Home", isLive: !offline)
            .environmentObject(model)
    }
}
#endif
