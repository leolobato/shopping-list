import Foundation
import Network
import os

/// Live `seq` notifications from the server. Abstracted so `SyncCoordinator` can be tested without a network.
@MainActor
protocol EventStreaming: AnyObject {
    var onSeq: ((Int) -> Void)? { get set }
    var onConnectionChange: ((Bool) -> Void)? { get set }
    func start()
    func stop()
}

/// SSE client for `GET /api/events` (D15): `URLSession.bytes(for:)` with the Bearer header and a huge timeout, a 45 s
/// watchdog (the server pings every 20 s), reconnect with exponential backoff + jitter (1 s → 30 s), and an immediate retry
/// when `NWPathMonitor` reports the network is back. Stops for good on 401 / not signed in.
@MainActor
final class EventStream: EventStreaming {
    var onSeq: ((Int) -> Void)?
    var onConnectionChange: ((Bool) -> Void)?

    private(set) var isConnected = false

    private let requestProvider: @Sendable () async throws -> URLRequest
    private let session: URLSession
    private let watchdogInterval: TimeInterval
    private let backoff: Backoff
    private let logger = Logger(subsystem: Bundle.main.bundleIdentifier ?? "ShoppingList", category: "EventStream")

    private var loopTask: Task<Void, Never>?
    private var retryWait: Task<Void, Never>?
    private var attempt = 0
    private var pathMonitor: NWPathMonitor?

    init(
        requestProvider: @escaping @Sendable () async throws -> URLRequest,
        session: URLSession = EventStream.makeSession(),
        watchdogInterval: TimeInterval = 45,
        backoff: Backoff = Backoff()
    ) {
        self.requestProvider = requestProvider
        self.session = session
        self.watchdogInterval = watchdogInterval
        self.backoff = backoff
    }

    convenience init(api: APIClient) {
        self.init(requestProvider: { try await api.eventsRequest() })
    }

    nonisolated static func makeSession() -> URLSession {
        let configuration = URLSessionConfiguration.default
        configuration.timeoutIntervalForRequest = 60 * 60 * 24
        configuration.timeoutIntervalForResource = 60 * 60 * 24 * 7
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: configuration)
    }

    func start() {
        guard loopTask == nil else { return }
        attempt = 0
        startPathMonitor()
        loopTask = Task { [weak self] in await self?.runLoop() }
    }

    func stop() {
        loopTask?.cancel()
        loopTask = nil
        retryWait?.cancel()
        retryWait = nil
        pathMonitor?.cancel()
        pathMonitor = nil
        setConnected(false)
    }

    // MARK: Loop

    private func runLoop() async {
        while !Task.isCancelled {
            do {
                let request = try await requestProvider()
                try await Self.read(
                    request: request, session: session, watchdog: watchdogInterval,
                    onEvent: { [weak self] event in self?.received(event) }
                )
            } catch APIError.unauthorized, APIError.notSignedIn {
                logger.info("Event stream stopped: not signed in")
                break
            } catch is CancellationError {
                break
            } catch {
                logger.debug("Event stream dropped: \(String(describing: error))")
            }
            setConnected(false)
            guard !Task.isCancelled else { break }

            let delay = backoff.delay(attempt: attempt)
            attempt += 1
            let wait = Task { _ = try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000)) }
            retryWait = wait
            await wait.value
            retryWait = nil
        }
        setConnected(false)
        if !Task.isCancelled { loopTask = nil }
    }

    private func received(_ event: SSEEvent) {
        attempt = 0
        setConnected(true)
        if let seq = event.changedSeq { onSeq?(seq) }
    }

    private func setConnected(_ connected: Bool) {
        guard connected != isConnected else { return }
        isConnected = connected
        onConnectionChange?(connected)
    }

    /// Network came back: skip the remaining backoff.
    private func networkAvailable() {
        guard let retryWait else { return }
        attempt = 0
        retryWait.cancel()
    }

    private func startPathMonitor() {
        let monitor = NWPathMonitor()
        monitor.pathUpdateHandler = { [weak self] path in
            guard path.status == .satisfied else { return }
            Task { @MainActor in self?.networkAvailable() }
        }
        monitor.start(queue: DispatchQueue(label: "ShoppingList.EventStream.path"))
        pathMonitor = monitor
    }

    // MARK: Reading

    private struct WatchdogTimeout: Error {}
    private struct StreamEnded: Error {}

    /// Opens the stream and feeds it to an `SSEParser` until it ends, fails, or stays silent longer than `watchdog`
    /// (any byte, including `: ping` comments, counts as activity). Always throws.
    nonisolated static func read(
        request: URLRequest,
        session: URLSession,
        watchdog: TimeInterval,
        onEvent: @escaping @MainActor @Sendable (SSEEvent) -> Void
    ) async throws {
        let clock = ActivityClock()
        try await withThrowingTaskGroup(of: Void.self) { group in
            group.addTask {
                let (bytes, response) = try await session.bytes(for: request)
                if let http = response as? HTTPURLResponse, !(200..<300).contains(http.statusCode) {
                    if http.statusCode == 401 {
                        NotificationCenter.default.post(name: .apiUnauthorized, object: nil)
                        throw APIError.unauthorized
                    }
                    throw APIError.server(status: http.statusCode, message: HTTPURLResponse.localizedString(forStatusCode: http.statusCode))
                }
                var parser = SSEParser()
                for try await byte in bytes {
                    clock.touch()
                    if let event = parser.feed(byte) { await onEvent(event) }
                }
                throw StreamEnded()
            }
            group.addTask {
                let checkInterval = min(5, watchdog / 3)
                while true {
                    try await Task.sleep(nanoseconds: UInt64(checkInterval * 1_000_000_000))
                    if clock.secondsSinceLastActivity() > watchdog { throw WatchdogTimeout() }
                }
            }
            defer { group.cancelAll() }
            try await group.next()
        }
    }
}

/// Last-activity timestamp shared between the reader and the watchdog.
private final class ActivityClock: @unchecked Sendable {
    private let lock = NSLock()
    private var last = Date()

    func touch() {
        lock.lock()
        last = Date()
        lock.unlock()
    }

    func secondsSinceLastActivity() -> TimeInterval {
        lock.lock()
        defer { lock.unlock() }
        return Date().timeIntervalSince(last)
    }
}
