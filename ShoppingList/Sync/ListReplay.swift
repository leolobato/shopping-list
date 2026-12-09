import Foundation

/// Applies ops to a snapshot locally, mirroring the server's semantics (D3/D6). Every op is idempotent and a missing target
/// is a no-op, so replaying an op the server already applied (ack lost, then refresh) changes nothing.
enum ListReplay {
    static func replay(_ ops: [PendingOp], on snapshot: ListSnapshot) -> ListSnapshot {
        var result = snapshot
        for op in ops { apply(op, to: &result) }
        return result
    }

    static func apply(_ op: PendingOp, to s: inout ListSnapshot) {
        switch op.kind {
        case let .itemCreate(id, text, note, groupID, position):
            guard !s.items.contains(where: { $0.id == id }) else { return }
            if let groupID, !s.groups.contains(where: { $0.id == groupID }) { return }
            let position = position ?? ListOrdering.appendPosition(s.items.filter { $0.groupID == groupID }.map(\.position))
            s.items.append(ListItem(id: id, groupID: groupID, text: text, note: note, position: position, updatedAt: op.createdAt))

        case let .itemUpdate(id, text, note):
            guard let index = s.items.firstIndex(where: { $0.id == id }) else { return }
            if let text { s.items[index].text = text }
            switch note {
            case .keep: break
            case .set(let value): s.items[index].note = value
            case .clear: s.items[index].note = nil
            }
            s.items[index].updatedAt = op.createdAt

        case let .itemCheck(id, checked):
            guard let index = s.items.firstIndex(where: { $0.id == id }) else { return }
            if checked {
                if s.items[index].checkedAt == nil { s.items[index].checkedAt = op.createdAt }
            } else {
                s.items[index].checkedAt = nil
            }
            s.items[index].updatedAt = op.createdAt

        case let .itemMove(id, groupID, position):
            guard let index = s.items.firstIndex(where: { $0.id == id }) else { return }
            if let groupID, !s.groups.contains(where: { $0.id == groupID }) { return }
            s.items[index].groupID = groupID
            s.items[index].position = position
            s.items[index].updatedAt = op.createdAt

        case let .itemDelete(id):
            s.items.removeAll { $0.id == id }

        case let .groupCreate(id, name, position):
            guard !s.groups.contains(where: { $0.id == id }) else { return }
            let position = position ?? ListOrdering.appendPosition(s.groups.map(\.position))
            s.groups.append(ListGroup(id: id, name: name, position: position, createdAt: op.createdAt))

        case let .groupUpdate(id, name, position):
            guard let index = s.groups.firstIndex(where: { $0.id == id }) else { return }
            if let name { s.groups[index].name = name }
            if let position { s.groups[index].position = position }

        case let .groupDelete(id):
            s.groups.removeAll { $0.id == id }
            s.items.removeAll { $0.groupID == id }

        case let .clearCompleted(ids):
            let ids = Set(ids)
            s.items.removeAll { ids.contains($0.id) && $0.isChecked }
        }
    }
}

/// Sorting and position maths (D6): `position` REAL with id tiebreak; append = max+1; insert between = midpoint.
enum ListOrdering {
    static func sortedGroups(_ groups: [ListGroup]) -> [ListGroup] {
        groups.sorted { ($0.position, $0.id) < ($1.position, $1.id) }
    }

    /// Unchecked items first (by position, then id), checked items after (same order).
    static func sortedItems(_ items: [ListItem]) -> [ListItem] {
        items.sorted { lhs, rhs in
            if lhs.isChecked != rhs.isChecked { return !lhs.isChecked }
            return (lhs.position, lhs.id) < (rhs.position, rhs.id)
        }
    }

    /// `max + 1`, or `1` for an empty section (same as the server).
    static func appendPosition(_ positions: [Double]) -> Double {
        (positions.max() ?? 0) + 1
    }

    /// Position for a row inserted at `index` of a list whose positions are `sorted` (ascending): before the first →
    /// `first - 1`, after the last → `last + 1`, otherwise the midpoint of its neighbours.
    static func position(insertingAt index: Int, in sorted: [Double]) -> Double {
        guard !sorted.isEmpty else { return 1 }
        if index <= 0 { return sorted[0] - 1 }
        if index >= sorted.count { return sorted[sorted.count - 1] + 1 }
        return (sorted[index - 1] + sorted[index]) / 2
    }

    /// New position for the row at `source` when moved so it lands before the row currently at `destination`
    /// (SwiftUI `onMove` semantics, where `destination` indexes the list before removal).
    static func position(moving source: Int, to destination: Int, in sorted: [Double]) -> Double? {
        guard sorted.indices.contains(source), destination != source, destination != source + 1 else { return nil }
        var remaining = sorted
        remaining.remove(at: source)
        let insertIndex = destination > source ? destination - 1 : destination
        return position(insertingAt: insertIndex, in: remaining)
    }
}
