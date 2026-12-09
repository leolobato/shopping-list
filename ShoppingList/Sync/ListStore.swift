import Foundation
import os

/// What observers of the store see: the visible list (server snapshot with pending ops replayed) and the queue size.
struct ListStoreState: Sendable, Equatable {
    var list: ListSnapshot
    var pendingCount: Int
}

/// An op the server rejected (`status: error`) or that could not be sent at all; it was dropped from the queue.
struct OpFailure: Sendable, Equatable {
    var opID: String
    var type: String
    var message: String
}

struct FlushResult: Sendable, Equatable {
    /// Ops removed from the queue after an ack (applied / duplicate / noop / error).
    var ackedCount = 0
    var failures: [OpFailure] = []
    /// Set when ops were kept for a later retry (network error, 5xx, 401…).
    var retryError: APIError?
    /// Highest `seq` returned by `POST /api/ops` during this flush.
    var serverSeq: Int?
}

/// Owns the list state on device (D7): the last server snapshot and the queue of pending ops, both persisted atomically as
/// JSON in `directory`. Visible state = snapshot with the pending ops replayed on top; an op leaves the queue only when the
/// server acks it.
actor ListStore {
    static let batchSize = 50

    private let api: any ListSyncAPI
    private let snapshotURL: URL
    private let pendingURL: URL
    private let encoder = JSONCoding.makeEncoder()
    private let logger = Logger(subsystem: Bundle.main.bundleIdentifier ?? "ShoppingList", category: "ListStore")

    /// Last server snapshot, with acked (applied/duplicate) ops folded in so they don't flicker out before the next refresh.
    private(set) var snapshot: ListSnapshot
    private(set) var pending: [PendingOp]
    private(set) var visible: ListSnapshot
    /// Highest `seq` an ops response reported; fetched snapshots older than this are stale and discarded.
    private var minimumSeq: Int
    private var flushTask: Task<FlushResult, Never>?
    /// Bumped by `reset()`; a refresh that started before a reset discards its (old account's) result.
    private var generation = 0
    private var observers: [UUID: AsyncStream<ListStoreState>.Continuation] = [:]

    init(directory: URL, api: any ListSyncAPI) {
        self.api = api
        snapshotURL = directory.appendingPathComponent("snapshot.json")
        pendingURL = directory.appendingPathComponent("pending-ops.json")
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)

        let decoder = JSONCoding.makeDecoder()
        let snapshot = (try? Data(contentsOf: snapshotURL)).flatMap { try? decoder.decode(ListSnapshot.self, from: $0) } ?? .empty
        let pending = (try? Data(contentsOf: pendingURL)).flatMap { try? decoder.decode([PendingOp].self, from: $0) } ?? []
        self.snapshot = snapshot
        self.pending = pending
        self.minimumSeq = snapshot.seq
        self.visible = ListReplay.replay(pending, on: snapshot)
    }

    var state: ListStoreState { ListStoreState(list: visible, pendingCount: pending.count) }

    /// True when the server's `seq` is ahead of the last fetched snapshot. Folded acks don't count: another client may
    /// have written between our snapshot and our own write.
    func needsRefresh(remoteSeq: Int) -> Bool { remoteSeq > snapshot.seq }

    // MARK: Local changes

    @discardableResult
    func apply(_ kind: OpKind) -> PendingOp {
        let op = PendingOp(kind: kind)
        enqueue(op)
        return op
    }

    /// Queues an op built elsewhere (the view model applies it optimistically first, with the same `createdAt`).
    func enqueue(_ op: PendingOp) {
        guard !pending.contains(where: { $0.opID == op.opID }) else { return }
        pending.append(op)
        ListReplay.apply(op, to: &visible)
        persistPending()
        publish()
    }

    // MARK: Server sync

    /// Sends queued ops in order (batches of `batchSize`) until the queue is empty or a retryable error stops it.
    /// Concurrent calls share the flush in flight; ops queued meanwhile are picked up by its loop.
    func flush() async -> FlushResult {
        if let flushTask { return await flushTask.value }
        let task = Task { await self.performFlush() }
        flushTask = task
        return await task.value
    }

    private func performFlush() async -> FlushResult {
        var result = FlushResult()
        while !pending.isEmpty {
            let batch = Array(pending.prefix(Self.batchSize))
            do {
                let response = try await api.sendOps(batch)
                let progressed = handle(response, for: batch, into: &result)
                if !progressed { break }
            } catch let error as APIError where Self.isPoison(error) {
                // The server refuses the request itself: retrying can never succeed, so drop the batch.
                logger.error("Dropping \(batch.count) ops rejected by the server: \(String(describing: error))")
                let message = Self.message(for: error)
                result.failures += batch.map { OpFailure(opID: $0.opIDString, type: $0.kind.type, message: message) }
                remove(Set(batch.map(\.opID)))
            } catch let error as APIError {
                result.retryError = error
                break
            } catch is CancellationError {
                break
            } catch {
                result.retryError = .network(code: URLError.unknown.rawValue, message: error.localizedDescription)
                break
            }
        }
        flushTask = nil
        return result
    }

    /// Applies one ops response. Returns false when the response acked nothing (so the loop must not spin).
    private func handle(_ response: OpsResponse, for batch: [PendingOp], into result: inout FlushResult) -> Bool {
        minimumSeq = max(minimumSeq, response.seq)
        result.serverSeq = max(result.serverSeq ?? response.seq, response.seq)

        var statusByID: [String: OpResult] = [:]
        for item in response.results { statusByID[item.opID.lowercased()] = item }

        var acked = Set<UUID>()
        for op in batch {
            guard let opResult = statusByID[op.opIDString] else { continue }
            switch opResult.status {
            case .applied, .duplicate:
                ListReplay.apply(op, to: &snapshot)
            case .noop:
                break
            case .error, .unknown:
                result.failures.append(OpFailure(opID: op.opIDString, type: op.kind.type, message: opResult.error ?? "Rejected by the server"))
            }
            acked.insert(op.opID)
        }
        result.ackedCount += acked.count
        if acked.isEmpty {
            result.retryError = .decoding("The server did not acknowledge any op")
            return false
        }
        remove(acked)
        persistSnapshot()
        return true
    }

    /// Fetches `GET /api/list` and replaces the snapshot (unless it is older than what an ops response reported), then
    /// replays the pending ops. Returns whether the snapshot was replaced.
    @discardableResult
    func refresh() async throws -> Bool {
        let startedGeneration = generation
        let fetched = try await api.fetchList()
        guard generation == startedGeneration, fetched.seq >= minimumSeq else { return false }
        snapshot = fetched
        minimumSeq = fetched.seq
        visible = ListReplay.replay(pending, on: snapshot)
        persistSnapshot()
        publish()
        return true
    }

    /// Forgets everything on device (sign-out, or the account lost its household): stops any flush in flight, then
    /// clears the snapshot, the pending ops and the stale-seq guard, deletes both files and publishes the empty state.
    func reset() async {
        if let flushTask {
            flushTask.cancel()
            _ = await flushTask.value
        }
        snapshot = .empty
        pending = []
        visible = .empty
        minimumSeq = 0
        generation += 1
        try? FileManager.default.removeItem(at: snapshotURL)
        try? FileManager.default.removeItem(at: pendingURL)
        publish()
    }

    // MARK: Observation

    /// Emits the current state immediately, then after every change.
    func updates() -> AsyncStream<ListStoreState> {
        let id = UUID()
        var continuation: AsyncStream<ListStoreState>.Continuation?
        let stream = AsyncStream<ListStoreState>(bufferingPolicy: .bufferingNewest(1)) { continuation = $0 }
        guard let continuation else { return stream }
        continuation.onTermination = { [weak self] _ in
            Task { await self?.removeObserver(id) }
        }
        observers[id] = continuation
        continuation.yield(state)
        return stream
    }

    private func removeObserver(_ id: UUID) { observers[id] = nil }

    private func publish() {
        let state = state
        for continuation in observers.values { continuation.yield(state) }
    }

    // MARK: Helpers

    private func remove(_ ids: Set<UUID>) {
        pending.removeAll { ids.contains($0.opID) }
        visible = ListReplay.replay(pending, on: snapshot)
        persistPending()
        publish()
    }

    private func persistSnapshot() { write(snapshot, to: snapshotURL) }
    private func persistPending() { write(pending, to: pendingURL) }

    private func write(_ value: some Encodable, to url: URL) {
        do {
            try encoder.encode(value).write(to: url, options: .atomic)
        } catch {
            logger.error("Failed to write \(url.lastPathComponent): \(error.localizedDescription)")
        }
    }

    /// Request-level rejections that no retry will fix.
    static func isPoison(_ error: APIError) -> Bool {
        switch error {
        case .server(let status, _): [400, 413, 422].contains(status)
        case .decoding: false
        default: false
        }
    }

    static func message(for error: APIError) -> String {
        switch error {
        case .server(_, let message), .rateLimited(_, let message): message
        case .network(_, let message): message
        case .decoding(let message): message
        case .unauthorized: "Signed out"
        case .notSignedIn: "Not signed in"
        }
    }
}
