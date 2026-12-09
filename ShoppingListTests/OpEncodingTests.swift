import Foundation
import Testing
@testable import ShoppingList

struct OpEncodingTests {
    /// Encodes one op as it goes on the wire and returns `(op object, payload)`.
    private func wire(_ kind: OpKind, opID: UUID = UUID()) throws -> (op: [String: Any], payload: [String: Any]) {
        let json = try jsonObject(OpsRequest(ops: [PendingOp(opID: opID, kind: kind)]))
        let ops = try #require(json["ops"] as? [[String: Any]])
        let op = try #require(ops.first)
        let payload = try #require(op["payload"] as? [String: Any])
        return (op, payload)
    }

    @Test func wireOpHasLowercaseIDTypeAndPayloadOnly() throws {
        let opID = UUID()
        let (op, _) = try wire(.itemDelete(id: "i1"), opID: opID)
        #expect(Set(op.keys) == ["op_id", "type", "payload"])
        #expect(op["op_id"] as? String == opID.uuidString.lowercased())
        #expect(op["type"] as? String == "item.delete")
    }

    @Test func itemCreate() throws {
        let full = try wire(.itemCreate(id: "i1", text: "Milk", note: "2 l", groupID: "g1", position: 3.5))
        #expect(full.op["type"] as? String == "item.create")
        #expect(full.payload["id"] as? String == "i1")
        #expect(full.payload["text"] as? String == "Milk")
        #expect(full.payload["note"] as? String == "2 l")
        #expect(full.payload["group_id"] as? String == "g1")
        #expect(full.payload["position"] as? Double == 3.5)

        let minimal = try wire(.itemCreate(id: "i1", text: "Milk"))
        #expect(Set(minimal.payload.keys) == ["id", "text"])
    }

    @Test func itemUpdateNoteIsTriState() throws {
        let keep = try wire(.itemUpdate(id: "i1", text: "Oat milk"))
        #expect(keep.op["type"] as? String == "item.update")
        #expect(Set(keep.payload.keys) == ["id", "text"])

        let set = try wire(.itemUpdate(id: "i1", note: .set("organic")))
        #expect(Set(set.payload.keys) == ["id", "note"])
        #expect(set.payload["note"] as? String == "organic")

        let clear = try wire(.itemUpdate(id: "i1", note: .clear))
        #expect(Set(clear.payload.keys) == ["id", "note"])
        #expect(clear.payload["note"] is NSNull)
    }

    @Test func itemCheck() throws {
        let (op, payload) = try wire(.itemCheck(id: "i1", checked: true))
        #expect(op["type"] as? String == "item.check")
        #expect(payload["checked"] as? Bool == true)
        #expect(Set(payload.keys) == ["id", "checked"])
    }

    @Test func itemMoveAlwaysSendsGroupID() throws {
        let toGroup = try wire(.itemMove(id: "i1", groupID: "g1", position: 2))
        #expect(toGroup.op["type"] as? String == "item.move")
        #expect(toGroup.payload["group_id"] as? String == "g1")
        #expect(toGroup.payload["position"] as? Double == 2)

        let toRoot = try wire(.itemMove(id: "i1", groupID: nil, position: 1))
        #expect(Set(toRoot.payload.keys) == ["id", "group_id", "position"])
        #expect(toRoot.payload["group_id"] is NSNull)
    }

    @Test func groupOps() throws {
        let create = try wire(.groupCreate(id: "g1", name: "Party", position: 4))
        #expect(create.op["type"] as? String == "group.create")
        #expect(create.payload["name"] as? String == "Party")
        #expect(create.payload["position"] as? Double == 4)

        let rename = try wire(.groupUpdate(id: "g1", name: "BBQ"))
        #expect(rename.op["type"] as? String == "group.update")
        #expect(Set(rename.payload.keys) == ["id", "name"])

        let delete = try wire(.groupDelete(id: "g1"))
        #expect(delete.op["type"] as? String == "group.delete")
        #expect(Set(delete.payload.keys) == ["id"])
    }

    @Test func clearCompleted() throws {
        let (op, payload) = try wire(.clearCompleted(ids: ["a", "b"]))
        #expect(op["type"] as? String == "items.clear_completed")
        #expect(payload["ids"] as? [String] == ["a", "b"])
    }

    @Test(arguments: [
        OpKind.itemCreate(id: "i", text: "Milk", note: "x", groupID: "g", position: 1.25),
        .itemCreate(id: "i", text: "Milk"),
        .itemUpdate(id: "i", text: "T", note: .keep),
        .itemUpdate(id: "i", note: .set("n")),
        .itemUpdate(id: "i", note: .clear),
        .itemCheck(id: "i", checked: false),
        .itemMove(id: "i", groupID: nil, position: 0.5),
        .itemMove(id: "i", groupID: "g", position: 9),
        .itemDelete(id: "i"),
        .groupCreate(id: "g", name: "G", position: nil),
        .groupUpdate(id: "g", name: nil, position: 2),
        .groupDelete(id: "g"),
        .clearCompleted(ids: ["a", "b"]),
    ])
    func pendingOpRoundTripsThroughPersistence(kind: OpKind) throws {
        let op = PendingOp(kind: kind, createdAt: utc(2026, 12, 9, 10, 0, 0))
        let data = try JSONCoding.makeEncoder().encode([op])
        let decoded = try JSONCoding.makeDecoder().decode([PendingOp].self, from: data)
        #expect(decoded == [op])
    }

    @Test func persistedFormIncludesCreatedAt() throws {
        let json = try jsonObject(PendingOp(kind: .itemDelete(id: "i")))
        #expect(json["created_at"] is String)
    }
}
