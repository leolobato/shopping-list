import Foundation

/// Tri-state field update: omitted from the payload (`keep`), set, or sent as JSON `null` (`clear`).
enum FieldUpdate<Value: Sendable & Hashable>: Sendable, Hashable {
    case keep
    case set(Value)
    case clear
}

/// One list operation, mirroring the server's op types (`POST /api/ops`).
enum OpKind: Sendable, Hashable {
    case itemCreate(id: String, text: String, note: String? = nil, groupID: String? = nil, position: Double? = nil)
    case itemUpdate(id: String, text: String? = nil, note: FieldUpdate<String> = .keep)
    case itemCheck(id: String, checked: Bool)
    case itemMove(id: String, groupID: String?, position: Double)
    case itemDelete(id: String)
    case groupCreate(id: String, name: String, position: Double? = nil)
    case groupUpdate(id: String, name: String? = nil, position: Double? = nil)
    case groupDelete(id: String)
    case clearCompleted(ids: [String])

    var type: String {
        switch self {
        case .itemCreate: "item.create"
        case .itemUpdate: "item.update"
        case .itemCheck: "item.check"
        case .itemMove: "item.move"
        case .itemDelete: "item.delete"
        case .groupCreate: "group.create"
        case .groupUpdate: "group.update"
        case .groupDelete: "group.delete"
        case .clearCompleted: "items.clear_completed"
        }
    }
}

/// Payload keys shared by every op type.
private enum PayloadKey: String, CodingKey {
    case id, text, note, position, checked, name, ids
    case groupID = "group_id"
}

extension OpKind {
    func encodePayload(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: PayloadKey.self)
        switch self {
        case let .itemCreate(id, text, note, groupID, position):
            try c.encode(id, forKey: .id)
            try c.encode(text, forKey: .text)
            try c.encodeIfPresent(note, forKey: .note)
            try c.encodeIfPresent(groupID, forKey: .groupID)
            try c.encodeIfPresent(position, forKey: .position)
        case let .itemUpdate(id, text, note):
            try c.encode(id, forKey: .id)
            try c.encodeIfPresent(text, forKey: .text)
            switch note {
            case .keep: break
            case .set(let value): try c.encode(value, forKey: .note)
            case .clear: try c.encodeNil(forKey: .note)
            }
        case let .itemCheck(id, checked):
            try c.encode(id, forKey: .id)
            try c.encode(checked, forKey: .checked)
        case let .itemMove(id, groupID, position):
            try c.encode(id, forKey: .id)
            // Required by the server: explicit null moves the item to the root.
            if let groupID { try c.encode(groupID, forKey: .groupID) } else { try c.encodeNil(forKey: .groupID) }
            try c.encode(position, forKey: .position)
        case let .itemDelete(id), let .groupDelete(id):
            try c.encode(id, forKey: .id)
        case let .groupCreate(id, name, position):
            try c.encode(id, forKey: .id)
            try c.encode(name, forKey: .name)
            try c.encodeIfPresent(position, forKey: .position)
        case let .groupUpdate(id, name, position):
            try c.encode(id, forKey: .id)
            try c.encodeIfPresent(name, forKey: .name)
            try c.encodeIfPresent(position, forKey: .position)
        case let .clearCompleted(ids):
            try c.encode(ids, forKey: .ids)
        }
    }

    init(type: String, payloadDecoder decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: PayloadKey.self)
        switch type {
        case "item.create":
            self = .itemCreate(
                id: try c.decode(String.self, forKey: .id),
                text: try c.decode(String.self, forKey: .text),
                note: try c.decodeIfPresent(String.self, forKey: .note),
                groupID: try c.decodeIfPresent(String.self, forKey: .groupID),
                position: try c.decodeIfPresent(Double.self, forKey: .position)
            )
        case "item.update":
            let note: FieldUpdate<String>
            if !c.contains(.note) {
                note = .keep
            } else if try c.decodeNil(forKey: .note) {
                note = .clear
            } else {
                note = .set(try c.decode(String.self, forKey: .note))
            }
            self = .itemUpdate(id: try c.decode(String.self, forKey: .id), text: try c.decodeIfPresent(String.self, forKey: .text), note: note)
        case "item.check":
            self = .itemCheck(id: try c.decode(String.self, forKey: .id), checked: try c.decode(Bool.self, forKey: .checked))
        case "item.move":
            self = .itemMove(
                id: try c.decode(String.self, forKey: .id),
                groupID: try c.decodeIfPresent(String.self, forKey: .groupID),
                position: try c.decode(Double.self, forKey: .position)
            )
        case "item.delete":
            self = .itemDelete(id: try c.decode(String.self, forKey: .id))
        case "group.create":
            self = .groupCreate(
                id: try c.decode(String.self, forKey: .id),
                name: try c.decode(String.self, forKey: .name),
                position: try c.decodeIfPresent(Double.self, forKey: .position)
            )
        case "group.update":
            self = .groupUpdate(
                id: try c.decode(String.self, forKey: .id),
                name: try c.decodeIfPresent(String.self, forKey: .name),
                position: try c.decodeIfPresent(Double.self, forKey: .position)
            )
        case "group.delete":
            self = .groupDelete(id: try c.decode(String.self, forKey: .id))
        case "items.clear_completed":
            self = .clearCompleted(ids: try c.decode([String].self, forKey: .ids))
        default:
            throw DecodingError.dataCorrupted(.init(codingPath: decoder.codingPath, debugDescription: "Unknown op type \(type)"))
        }
    }
}

/// Encodes just the payload object of an op.
private struct PayloadBox: Encodable {
    let kind: OpKind
    func encode(to encoder: Encoder) throws { try kind.encodePayload(to: encoder) }
}

/// A queued local operation. Wire form: `{op_id, type, payload}`; persisted form adds `created_at`.
struct PendingOp: Codable, Sendable, Hashable, Identifiable {
    var opID: UUID
    var kind: OpKind
    var createdAt: Date

    var id: UUID { opID }
    /// Lowercase op id as sent to and echoed by the server.
    var opIDString: String { opID.lowercasedString }

    init(opID: UUID = UUID(), kind: OpKind, createdAt: Date = Date()) {
        self.opID = opID
        self.kind = kind
        self.createdAt = createdAt
    }

    enum CodingKeys: String, CodingKey {
        case opID = "op_id"
        case type, payload
        case createdAt = "created_at"
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(opIDString, forKey: .opID)
        try c.encode(kind.type, forKey: .type)
        try c.encode(PayloadBox(kind: kind), forKey: .payload)
        try c.encode(createdAt, forKey: .createdAt)
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let idString = try c.decode(String.self, forKey: .opID)
        guard let uuid = UUID(uuidString: idString) else {
            throw DecodingError.dataCorruptedError(forKey: .opID, in: c, debugDescription: "Invalid op_id \(idString)")
        }
        opID = uuid
        let type = try c.decode(String.self, forKey: .type)
        let payloadDecoder = try c.superDecoder(forKey: .payload)
        kind = try OpKind(type: type, payloadDecoder: payloadDecoder)
        createdAt = try c.decodeIfPresent(Date.self, forKey: .createdAt) ?? Date()
    }
}

/// `POST /api/ops` request body: `{ops: [{op_id, type, payload}]}` (no local `created_at`).
struct OpsRequest: Encodable, Sendable {
    var ops: [PendingOp]

    private struct WireOp: Encodable {
        let op: PendingOp
        func encode(to encoder: Encoder) throws {
            var c = encoder.container(keyedBy: PendingOp.CodingKeys.self)
            try c.encode(op.opIDString, forKey: .opID)
            try c.encode(op.kind.type, forKey: .type)
            try c.encode(PayloadBox(kind: op.kind), forKey: .payload)
        }
    }

    enum CodingKeys: String, CodingKey { case ops }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ops.map(WireOp.init), forKey: .ops)
    }
}
