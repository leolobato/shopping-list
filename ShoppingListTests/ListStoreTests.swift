import Foundation
import Testing
@testable import ShoppingList

struct ListStoreTests {
    let directory = makeTempDirectory()

    private func makeStore(_ api: FakeAPI) -> ListStore { ListStore(directory: directory, api: api) }

    @Test func applyUpdatesVisibleStateAndPersistsQueue() async throws {
        let api = FakeAPI()
        let store = makeStore(api)
        await store.apply(.itemCreate(id: "milk", text: "Milk", position: 1))
        await store.apply(.itemCheck(id: "milk", checked: true))

        let state = await store.state
        #expect(state.pendingCount == 2)
        #expect(state.list.items.map(\.id) == ["milk"])
        #expect(state.list.items.first?.isChecked == true)
        #expect(await store.snapshot == .empty)

        // A new store on the same directory sees the same queue.
        let reloaded = makeStore(api)
        #expect(await reloaded.pending.map(\.kind) == [
            .itemCreate(id: "milk", text: "Milk", position: 1),
            .itemCheck(id: "milk", checked: true),
        ])
        #expect(await reloaded.visible.items.first?.isChecked == true)
    }

    @Test func flushSendsInOrderAndFoldsAppliedOps() async throws {
        let api = FakeAPI()
        let store = makeStore(api)
        await store.apply(.groupCreate(id: "g", name: "BBQ", position: 1))
        await store.apply(.itemCreate(id: "coal", text: "Charcoal", groupID: "g", position: 1))

        let result = await store.flush()
        #expect(result.ackedCount == 2)
        #expect(result.failures.isEmpty)
        #expect(result.retryError == nil)
        #expect(result.serverSeq == 1)

        let batches = await api.sentBatches
        #expect(batches.count == 1)
        #expect(batches[0].map(\.kind.type) == ["group.create", "item.create"])

        // Acked ops leave the queue but stay visible (folded into the snapshot) until the next refresh.
        #expect(await store.pending.isEmpty)
        #expect(await store.visible.items.map(\.id) == ["coal"])
        #expect(await store.snapshot.groups.map(\.id) == ["g"])
        // Our own write moved the server's seq, and others may have written before it: a refresh is still due.
        #expect(await store.needsRefresh(remoteSeq: 1))
    }

    @Test func ackStatuses() async throws {
        let api = FakeAPI(list: .sample(seq: 3, items: [ListItem(id: "milk", text: "Milk", position: 1)]))
        let store = makeStore(api)
        try await store.refresh()

        let applied = await store.apply(.itemUpdate(id: "milk", text: "Oat milk"))
        let duplicate = await store.apply(.itemCreate(id: "eggs", text: "Eggs", position: 2))
        let noop = await store.apply(.itemDelete(id: "ghost"))
        let rejected = await store.apply(.itemCreate(id: "bad", text: "Bad", position: 3))
        await api.setStatus(.duplicate, for: duplicate.opIDString)
        await api.setStatus(.noop, for: noop.opIDString)
        await api.setStatus(.error, for: rejected.opIDString)

        let result = await store.flush()
        #expect(result.ackedCount == 4)
        #expect(result.failures == [OpFailure(opID: rejected.opIDString, type: "item.create", message: "bad op")])
        #expect(result.retryError == nil)
        #expect(await store.pending.isEmpty)

        let visible = await store.visible
        #expect(visible.items.first { $0.id == "milk" }?.text == "Oat milk") // applied → folded
        #expect(visible.items.contains { $0.id == "eggs" }) // duplicate → folded (server already has it)
        #expect(!visible.items.contains { $0.id == "bad" }) // error → dropped, not shown
        _ = applied
    }

    @Test func networkErrorKeepsOps() async throws {
        let api = FakeAPI()
        let store = makeStore(api)
        await store.apply(.itemCreate(id: "milk", text: "Milk", position: 1))
        await api.setOpsError(.network(code: URLError.notConnectedToInternet.rawValue, message: "Offline"))

        let result = await store.flush()
        #expect(result.retryError == .network(code: URLError.notConnectedToInternet.rawValue, message: "Offline"))
        #expect(result.ackedCount == 0)
        #expect(await store.pending.count == 1)
        #expect(await store.visible.items.map(\.id) == ["milk"])

        await api.setOpsError(nil)
        let retry = await store.flush()
        #expect(retry.ackedCount == 1)
        #expect(await store.pending.isEmpty)
        #expect(await api.sentBatches.count == 2)
    }

    @Test func serverErrorsAreKeptOrDroppedByKind() async throws {
        let api = FakeAPI()
        let store = makeStore(api)
        await store.apply(.itemCreate(id: "milk", text: "Milk", position: 1))

        await api.setOpsError(.server(status: 503, message: "Down"))
        #expect(await store.flush().retryError == .server(status: 503, message: "Down"))
        #expect(await store.pending.count == 1)

        await api.setOpsError(.unauthorized)
        #expect(await store.flush().retryError == .unauthorized)
        #expect(await store.pending.count == 1)

        // A request-level 422 can never succeed: drop and report instead of wedging the queue.
        await api.setOpsError(.server(status: 422, message: "Invalid"))
        let result = await store.flush()
        #expect(result.failures.map(\.message) == ["Invalid"])
        #expect(result.retryError == nil)
        #expect(await store.pending.isEmpty)
    }

    @Test func flushesInBatchesOfFifty() async throws {
        let api = FakeAPI()
        let store = makeStore(api)
        for index in 0..<120 {
            await store.apply(.itemCreate(id: "i\(index)", text: "Item \(index)", position: Double(index)))
        }
        let result = await store.flush()
        #expect(result.ackedCount == 120)
        let sizes = await api.sentBatches.map(\.count)
        #expect(sizes == [50, 50, 20])
        let sentIDs = await api.sentBatches.flatMap { $0 }.compactMap { op -> String? in
            if case let .itemCreate(id, _, _, _, _) = op.kind { return id }
            return nil
        }
        #expect(sentIDs == (0..<120).map { "i\($0)" })
    }

    @Test func concurrentFlushesShareOneRequest() async throws {
        let api = FakeAPI()
        let store = makeStore(api)
        await store.apply(.itemCreate(id: "a", text: "A", position: 1))
        await store.apply(.itemCreate(id: "b", text: "B", position: 2))
        async let first = store.flush()
        async let second = store.flush()
        _ = await (first, second)
        let sent = await api.sentBatches.flatMap { $0 }.count
        #expect(sent == 2)
    }

    @Test func refreshReplacesSnapshotAndReplaysPending() async throws {
        let api = FakeAPI(list: .sample(seq: 1, items: [ListItem(id: "milk", text: "Milk", position: 1)]))
        let store = makeStore(api)
        try await store.refresh()
        await store.apply(.itemCheck(id: "milk", checked: true))

        // Someone else renamed milk and added bread meanwhile.
        await api.setServerList(.sample(seq: 2, items: [
            ListItem(id: "milk", text: "Whole milk", position: 1),
            ListItem(id: "bread", text: "Bread", position: 2),
        ]))
        #expect(await store.needsRefresh(remoteSeq: 2))
        #expect(try await store.refresh())

        let visible = await store.visible
        #expect(visible.seq == 2)
        #expect(visible.items.map(\.text) == ["Whole milk", "Bread"])
        #expect(visible.items.first?.isChecked == true) // pending check replayed on top
        #expect(await store.pending.count == 1)

        // Persisted snapshot survives a relaunch.
        let reloaded = makeStore(api)
        #expect(await reloaded.snapshot.seq == 2)
        #expect(await reloaded.visible.items.first?.isChecked == true)
    }

    @Test func staleSnapshotIsDiscardedAfterAck() async throws {
        let api = FakeAPI(list: .sample(seq: 4))
        let store = makeStore(api)
        try await store.refresh()
        await store.apply(.itemCreate(id: "milk", text: "Milk", position: 1))
        _ = await store.flush() // server now at seq 5

        // A GET that raced with the POST returns the older seq-4 list: keep what we have.
        await api.setServerList(.sample(seq: 4))
        #expect(try await store.refresh() == false)
        #expect(await store.visible.items.map(\.id) == ["milk"])
    }

    @Test func updatesStreamEmitsCurrentThenChanges() async throws {
        let store = makeStore(FakeAPI())
        let stream = await store.updates()
        var iterator = stream.makeAsyncIterator()
        let first = await iterator.next()
        #expect(first?.pendingCount == 0)
        await store.apply(.itemCreate(id: "x", text: "X", position: 1))
        let second = await iterator.next()
        #expect(second?.pendingCount == 1)
        #expect(second?.list.items.map(\.id) == ["x"])
    }
}
