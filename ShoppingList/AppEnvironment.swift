import Foundation

/// The app's object graph, built once: one API client and token store, the list store, the sync coordinator, the list
/// view model and the session. Owned by `ShoppingListApp` as a `@StateObject`.
@MainActor
final class AppEnvironment: ObservableObject {
    let tokens: any TokenStoring
    let api: APIClient
    let store: ListStore
    let sync: SyncCoordinator
    let list: ListViewModel
    let session: SessionModel

    init(tokens: any TokenStoring = TokenStore.shared, dataDirectory: URL = AppGroup.dataDirectoryURL) {
        let api = APIClient(tokens: tokens)
        let store = ListStore(directory: dataDirectory, api: api)
        let sync = SyncCoordinator(store: store, api: api, events: EventStream(api: api))
        let list = ListViewModel(store: store, onLocalChange: { [weak sync] in sync?.requestFlush() })
        list.start()

        self.tokens = tokens
        self.api = api
        self.store = store
        self.sync = sync
        self.list = list
        // Sign-out (or losing the household) stops syncing, then forgets the snapshot, the pending ops and any Share
        // Extension imports still waiting in the outbox (they belong to the old household).
        session = SessionModel(api: api, tokens: tokens, clearLocalData: { [weak sync, store] in
            await Self.clearLocalData(sync: sync, store: store)
        })
    }

    /// What sign-out, a 401, leaving or switching household do to local data: stop syncing, drop the Share Extension
    /// outbox (so a recipe shared for one household never lands in another), forget the snapshot and the pending ops.
    static func clearLocalData(sync: SyncCoordinator?, store: ListStore) async {
        sync?.enteredBackground()
        sync?.discardOutbox()
        await store.reset()
    }
}
