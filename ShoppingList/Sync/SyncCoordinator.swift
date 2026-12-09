import Foundation
import os
import SwiftUI

/// Drives syncing from the app lifecycle (D15): on `.active` it connects the event stream, flushes pending ops, refreshes
/// the list and drains the Share Extension outbox; on `.background` it drops the stream. Live `changed {seq}` events
/// trigger a refresh when the server is ahead. Failed flushes are retried with backoff.
@MainActor
final class SyncCoordinator: ObservableObject {
    /// True while the SSE stream is connected.
    @Published private(set) var isLive = false
    /// Last sync problem worth showing to the user (a rejected op, a failed outbox import…). The UI clears it.
    @Published var lastError: String?

    private let store: ListStore
    private let api: any ListSyncAPI
    private let events: (any EventStreaming)?
    private let outboxDirectory: URL?
    private let backoff: Backoff
    private let sleep: @Sendable (TimeInterval) async -> Void
    private let logger = Logger(subsystem: Bundle.main.bundleIdentifier ?? "ShoppingList", category: "Sync")

    private var isActive = false
    private var flushAttempt = 0
    private var retryTask: Task<Void, Never>?
    private var flushTask: Task<Void, Never>?
    private var flushRequested = false

    init(
        store: ListStore,
        api: any ListSyncAPI,
        events: (any EventStreaming)?,
        outboxDirectory: URL? = AppGroup.outboxURL,
        backoff: Backoff = Backoff(),
        sleep: @escaping @Sendable (TimeInterval) async -> Void = { seconds in
            try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
        }
    ) {
        self.store = store
        self.api = api
        self.events = events
        self.outboxDirectory = outboxDirectory
        self.backoff = backoff
        self.sleep = sleep

        events?.onSeq = { [weak self] seq in
            guard let self else { return }
            Task { await self.remoteSeqChanged(seq) }
        }
        events?.onConnectionChange = { [weak self] connected in
            guard let self else { return }
            self.isLive = connected
            // A fresh connection is a good moment to push anything that piled up offline.
            if connected { self.requestFlush() }
        }
    }

    // MARK: Lifecycle

    func scenePhaseChanged(_ phase: ScenePhase) {
        switch phase {
        case .active:
            guard !isActive else { return }
            isActive = true
            Task { await becameActive() }
        case .background:
            enteredBackground()
        default:
            break
        }
    }

    func becameActive() async {
        isActive = true
        events?.start()
        await flushNow()
        do {
            try await store.refresh()
        } catch {
            logger.debug("Refresh on activation failed: \(String(describing: error))")
        }
        await drainOutbox()
    }

    func enteredBackground() {
        isActive = false
        events?.stop()
        retryTask?.cancel()
        retryTask = nil
    }

    // MARK: Flushing

    /// Called after every local change: flushes right away (skipping any pending backoff).
    func requestFlush() {
        retryTask?.cancel()
        retryTask = nil
        flushRequested = true
        guard flushTask == nil else { return } // the running loop picks the request up
        flushTask = Task {
            while flushRequested {
                flushRequested = false
                await flushNow()
            }
            flushTask = nil
        }
    }

    func flushNow() async {
        let result = await store.flush()
        if !result.failures.isEmpty {
            lastError = Self.describe(result.failures)
        }
        if let error = result.retryError {
            scheduleRetry(after: error)
        } else {
            flushAttempt = 0
        }
        if let seq = result.serverSeq, await store.needsRefresh(remoteSeq: seq) {
            _ = try? await store.refresh()
        }
    }

    private func scheduleRetry(after error: APIError) {
        switch error {
        case .unauthorized, .notSignedIn:
            return // the session layer handles sign-out; nothing to retry
        default:
            break
        }
        let delay = backoff.delay(attempt: flushAttempt)
        flushAttempt += 1
        retryTask?.cancel()
        retryTask = Task { [sleep] in
            await sleep(delay)
            guard !Task.isCancelled else { return }
            await self.flushNow()
        }
    }

    // MARK: Live updates

    func remoteSeqChanged(_ seq: Int) async {
        guard await store.needsRefresh(remoteSeq: seq) else { return }
        do {
            try await store.refresh()
        } catch {
            logger.debug("Refresh after seq \(seq) failed: \(String(describing: error))")
        }
    }

    // MARK: Share Extension outbox

    /// Sends each `outbox/*.json` file (`ShareOutboxEntry`) to `recipes/import` and deletes it on success: an edited preview
    /// is posted as-is (it is a JSON import body); a raw share goes as multipart (`text`, `url`, `file`…, `op_id`,
    /// `group_id`), since the server's JSON body takes one file only. Anything else is posted as-is. Stops at the first
    /// transient failure (offline); files the server rejects outright are deleted and reported. Returns how many were
    /// imported.
    @discardableResult
    func drainOutbox() async -> Int {
        guard let outboxDirectory else { return 0 }
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(at: outboxDirectory, includingPropertiesForKeys: [.creationDateKey]) else {
            return 0
        }
        let jsonFiles = files.filter { $0.pathExtension == "json" }.sorted { $0.lastPathComponent < $1.lastPathComponent }
        var imported = 0
        for file in jsonFiles {
            guard let data = try? Data(contentsOf: file) else { continue }
            do {
                if let entry = ShareOutboxEntry.decode(data), !entry.isEdited {
                    _ = try await api.importRecipe(parts: entry.multipartParts)
                } else {
                    _ = try await api.importRecipe(rawJSON: data)
                }
                try? fm.removeItem(at: file)
                imported += 1
            } catch let error as APIError where !error.isTransient && error != .unauthorized && error != .notSignedIn {
                logger.error("Outbox import rejected: \(String(describing: error))")
                lastError = "Couldn't import a shared recipe: \(ListStore.message(for: error))"
                try? fm.removeItem(at: file)
            } catch {
                logger.debug("Outbox drain paused: \(String(describing: error))")
                break
            }
        }
        if imported > 0 { _ = try? await store.refresh() }
        return imported
    }

    /// Deletes every pending Share Extension import (sign-out, leaving or switching household), so a recipe shared for
    /// one household never lands in another. Missing directory (no App Group) is fine.
    func discardOutbox() {
        Self.discardOutbox(at: outboxDirectory)
    }

    nonisolated static func discardOutbox(at directory: URL?) {
        guard let directory else { return }
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil) else { return }
        for file in files {
            try? fm.removeItem(at: file)
        }
    }

    private static func describe(_ failures: [OpFailure]) -> String {
        if failures.count == 1, let failure = failures.first {
            return "A change couldn't be saved: \(failure.message)"
        }
        return "\(failures.count) changes couldn't be saved."
    }
}
