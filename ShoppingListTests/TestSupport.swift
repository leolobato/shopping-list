import Foundation
@testable import ShoppingList

/// In-memory server double for `ListSyncAPI`.
actor FakeAPI: ListSyncAPI {
    var serverList: ListSnapshot
    private(set) var sentBatches: [[PendingOp]] = []
    private(set) var importedBodies: [Data] = []
    /// Multipart raw imports (`importRecipe(parts:)`), one array of parts per call.
    private(set) var importedParts: [[MultipartPart]] = []
    private(set) var fetchCount = 0

    /// Thrown by `sendOps` when set.
    var opsError: APIError?
    /// Per-op status by lowercase op id; default `applied`.
    var statusOverrides: [String: OpStatus] = [:]
    /// Thrown by `importRecipe` when set.
    var importError: APIError?
    var fetchError: APIError?
    /// While true, `fetchList` waits (lets tests hold a refresh in flight).
    private var holdFetches = false
    private(set) var waitingFetches = 0

    init(list: ListSnapshot = .empty) {
        serverList = list
    }

    func setOpsError(_ error: APIError?) { opsError = error }
    func setStatus(_ status: OpStatus, for opID: String) { statusOverrides[opID] = status }
    func setImportError(_ error: APIError?) { importError = error }
    func setServerList(_ list: ListSnapshot) { serverList = list }
    func setHoldFetches(_ hold: Bool) { holdFetches = hold }
    func setFetchError(_ error: APIError?) { fetchError = error }

    /// Simulates another client writing to the list.
    func externalWrite(_ kind: OpKind) {
        ListReplay.apply(PendingOp(kind: kind), to: &serverList)
        serverList.seq += 1
    }

    func fetchList() async throws -> ListSnapshot {
        fetchCount += 1
        if holdFetches {
            waitingFetches += 1
            while holdFetches { try? await Task.sleep(nanoseconds: 1_000_000) }
            waitingFetches -= 1
        }
        if let fetchError { throw fetchError }
        return serverList
    }

    func sendOps(_ ops: [PendingOp]) async throws -> OpsResponse {
        sentBatches.append(ops)
        if let opsError { throw opsError }
        var results: [OpResult] = []
        for op in ops {
            let status = statusOverrides[op.opIDString] ?? .applied
            if status == .applied { ListReplay.apply(op, to: &serverList) }
            results.append(OpResult(opID: op.opIDString, status: status, error: status == .error ? "bad op" : nil))
        }
        serverList.seq += 1
        return OpsResponse(seq: serverList.seq, results: results)
    }

    func importRecipe(rawJSON: Data) async throws -> RecipeImportResponse {
        if let importError { throw importError }
        importedBodies.append(rawJSON)
        return RecipeImportResponse(groupID: "g", itemCount: 1, seq: serverList.seq)
    }

    func importRecipe(parts: [MultipartPart]) async throws -> RecipeImportResponse {
        if let importError { throw importError }
        importedParts.append(parts)
        return RecipeImportResponse(groupID: "g", itemCount: 1, seq: serverList.seq)
    }
}

@MainActor
final class FakeEventStream: EventStreaming {
    var onSeq: ((Int) -> Void)?
    var onConnectionChange: ((Bool) -> Void)?
    private(set) var startCount = 0
    private(set) var stopCount = 0

    func start() { startCount += 1 }
    func stop() { stopCount += 1 }
}

func makeTempDirectory() -> URL {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent("ShoppingListTests-\(UUID().uuidString)", isDirectory: true)
    try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
    try JSONCoding.makeDecoder().decode(type, from: Data(json.utf8))
}

/// Encodes a value and returns it as a JSON object for shape assertions.
func jsonObject(_ value: some Encodable) throws -> [String: Any] {
    let data = try JSONCoding.makeEncoder().encode(value)
    return try JSONSerialization.jsonObject(with: data) as? [String: Any] ?? [:]
}

func utc(_ year: Int, _ month: Int, _ day: Int, _ hour: Int, _ minute: Int, _ second: Int) -> Date {
    var components = DateComponents(year: year, month: month, day: day, hour: hour, minute: minute, second: second)
    components.timeZone = TimeZone(identifier: "UTC")
    return Calendar(identifier: .gregorian).date(from: components)!
}

extension ListSnapshot {
    static func sample(seq: Int = 1, groups: [ListGroup] = [], items: [ListItem] = []) -> ListSnapshot {
        ListSnapshot(seq: seq, groups: groups, items: items)
    }
}
