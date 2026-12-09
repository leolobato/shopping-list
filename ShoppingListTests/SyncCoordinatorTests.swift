import Foundation
import Testing
@testable import ShoppingList

@MainActor
struct SyncCoordinatorTests {
    let api = FakeAPI(list: .sample(seq: 3, items: [ListItem(id: "milk", text: "Milk", position: 1)]))
    let events = FakeEventStream()
    let outbox = makeTempDirectory()
    let store: ListStore

    init() {
        store = ListStore(directory: makeTempDirectory(), api: api)
    }

    /// Sleep that never returns quickly, so scheduled retries don't fire during a test.
    private func makeCoordinator() -> SyncCoordinator {
        SyncCoordinator(store: store, api: api, events: events, outboxDirectory: outbox, sleep: { _ in
            try? await Task.sleep(nanoseconds: 60_000_000_000)
        })
    }

    private func writeOutboxFile(_ name: String, _ json: String) throws {
        try Data(json.utf8).write(to: outbox.appendingPathComponent(name))
    }

    @Test func becomingActiveConnectsFlushesRefreshesAndDrains() async throws {
        try writeOutboxFile("1.json", #"{"text": "Soup"}"#)
        await store.apply(.itemCheck(id: "milk", checked: true))
        let coordinator = makeCoordinator()

        await coordinator.becameActive()

        #expect(events.startCount == 1)
        #expect(await api.sentBatches.count == 1)
        #expect(await store.pending.isEmpty)
        #expect(await store.snapshot.seq == 4)
        #expect(await store.visible.items.first?.isChecked == true)
        #expect(await api.importedBodies == [Data(#"{"text": "Soup"}"#.utf8)])
        #expect(try FileManager.default.contentsOfDirectory(atPath: outbox.path).isEmpty)
    }

    @Test func backgroundStopsStream() {
        let coordinator = makeCoordinator()
        coordinator.enteredBackground()
        #expect(events.stopCount == 1)
    }

    @Test func remoteSeqRefreshesOnlyWhenAhead() async throws {
        let coordinator = makeCoordinator()
        try await store.refresh()
        let fetches = await api.fetchCount

        await coordinator.remoteSeqChanged(3) // same seq: nothing to do
        #expect(await api.fetchCount == fetches)

        await api.setServerList(.sample(seq: 9, items: [ListItem(id: "tea", text: "Tea", position: 1)]))
        await coordinator.remoteSeqChanged(9)
        #expect(await api.fetchCount == fetches + 1)
        #expect(await store.visible.items.map(\.id) == ["tea"])
    }

    @Test func eventStreamCallbacksAreWired() async throws {
        let coordinator = makeCoordinator()
        events.onConnectionChange?(true)
        #expect(coordinator.isLive)
        events.onConnectionChange?(false)
        #expect(!coordinator.isLive)
    }

    @Test func outboxKeepsFilesWhenOffline() async throws {
        try writeOutboxFile("a.json", #"{"text": "A"}"#)
        try writeOutboxFile("b.json", #"{"text": "B"}"#)
        await api.setImportError(.network(code: URLError.notConnectedToInternet.rawValue, message: "Offline"))
        let coordinator = makeCoordinator()

        #expect(await coordinator.drainOutbox() == 0)
        #expect(try FileManager.default.contentsOfDirectory(atPath: outbox.path).sorted() == ["a.json", "b.json"])
        #expect(coordinator.lastError == nil)

        await api.setImportError(nil)
        #expect(await coordinator.drainOutbox() == 2)
        #expect(try FileManager.default.contentsOfDirectory(atPath: outbox.path).isEmpty)
    }

    @Test func outboxDropsRejectedFilesAndReports() async throws {
        try writeOutboxFile("bad.json", #"{"nothing": true}"#)
        try writeOutboxFile("notes.txt", "ignored")
        await api.setImportError(.server(status: 422, message: "No recipe found"))
        let coordinator = makeCoordinator()

        #expect(await coordinator.drainOutbox() == 0)
        #expect(try FileManager.default.contentsOfDirectory(atPath: outbox.path) == ["notes.txt"])
        #expect(coordinator.lastError?.contains("No recipe found") == true)
    }

    @Test func rejectedOpsSurfaceAnError() async throws {
        let op = await store.apply(.itemCreate(id: "bad", text: "Bad", position: 2))
        await api.setStatus(.error, for: op.opIDString)
        let coordinator = makeCoordinator()

        await coordinator.flushNow()
        #expect(coordinator.lastError?.contains("bad op") == true)
        #expect(await store.pending.isEmpty)
    }

    @Test func failedFlushKeepsOpsForRetry() async throws {
        await store.apply(.itemCreate(id: "x", text: "X", position: 2))
        await api.setOpsError(.network(code: URLError.timedOut.rawValue, message: "Timeout"))
        let coordinator = makeCoordinator()

        await coordinator.flushNow()
        #expect(await store.pending.count == 1)
        #expect(coordinator.lastError == nil)

        await api.setOpsError(nil)
        coordinator.requestFlush() // a local change skips the backoff and flushes now
        for _ in 0..<500 {
            if await store.pending.isEmpty { break }
            await Task.yield()
        }
        #expect(await store.pending.isEmpty)
    }

    @Test func ownFlushStillPicksUpEarlierRemoteChanges() async throws {
        let coordinator = makeCoordinator()
        try await store.refresh() // seq 3
        await api.externalWrite(.itemCreate(id: "tea", text: "Tea", position: 2)) // someone else: seq 4
        await store.apply(.itemCreate(id: "jam", text: "Jam", position: 3)) // us: seq 5

        await coordinator.flushNow()
        #expect(await store.visible.items.map(\.id).sorted() == ["jam", "milk", "tea"])
        #expect(await store.snapshot.seq == 5)

        // The SSE ping for our own write is then a no-op.
        let fetches = await api.fetchCount
        await coordinator.remoteSeqChanged(5)
        #expect(await api.fetchCount == fetches)
    }

    @Test func flushRequestedDuringRefreshIsNotLost() async throws {
        let coordinator = makeCoordinator()
        await store.apply(.itemCreate(id: "a", text: "A", position: 2))
        await api.setHoldFetches(true)

        coordinator.requestFlush() // sends A, then blocks in the follow-up refresh
        for _ in 0..<2000 {
            if await api.waitingFetches == 1 { break }
            try await Task.sleep(nanoseconds: 1_000_000)
        }
        #expect(await api.waitingFetches == 1)

        await store.apply(.itemCreate(id: "b", text: "B", position: 3))
        coordinator.requestFlush()
        await api.setHoldFetches(false)

        for _ in 0..<2000 {
            if await store.pending.isEmpty { break }
            try await Task.sleep(nanoseconds: 1_000_000)
        }
        #expect(await store.pending.isEmpty)
        #expect(await api.sentBatches.flatMap { $0 }.count == 2)
    }
}
