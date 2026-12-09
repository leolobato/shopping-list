import Foundation

struct SSEEvent: Equatable, Sendable {
    var event: String
    var data: String
    var id: String?
}

/// Incremental Server-Sent Events parser (WHATWG rules), fed raw bytes because `URLSession.AsyncBytes.lines` drops the
/// empty lines that terminate events. Lines end with LF, CR or CRLF; `:` lines are comments; `data:` lines accumulate,
/// joined by `\n`; an empty line dispatches the event (none if no data was seen).
struct SSEParser {
    private var lineBuffer: [UInt8] = []
    private var lastWasCR = false
    private var eventType = ""
    private var dataLines: [String] = []
    private var hasData = false
    private var lastEventID: String?

    /// Feeds one byte; returns an event when this byte completes one.
    mutating func feed(_ byte: UInt8) -> SSEEvent? {
        switch byte {
        case UInt8(ascii: "\n"):
            if lastWasCR {
                lastWasCR = false
                return nil // second half of CRLF
            }
            return endLine()
        case UInt8(ascii: "\r"):
            lastWasCR = true
            return endLine()
        default:
            lastWasCR = false
            lineBuffer.append(byte)
            return nil
        }
    }

    /// Feeds a chunk; returns every event it completes.
    mutating func feed<S: Sequence>(_ bytes: S) -> [SSEEvent] where S.Element == UInt8 {
        bytes.compactMap { feed($0) }
    }

    /// Feeds a complete line (without its terminator), e.g. from a line-based source.
    mutating func feed(line: String) -> SSEEvent? {
        lineBuffer = Array(line.utf8)
        return endLine()
    }

    private mutating func endLine() -> SSEEvent? {
        let line = String(decoding: lineBuffer, as: UTF8.self)
        lineBuffer.removeAll(keepingCapacity: true)

        if line.isEmpty { return dispatch() }
        if line.hasPrefix(":") { return nil }

        let field: Substring
        var value: Substring
        if let colon = line.firstIndex(of: ":") {
            field = line[..<colon]
            value = line[line.index(after: colon)...]
            if value.hasPrefix(" ") { value = value.dropFirst() }
        } else {
            field = Substring(line)
            value = ""
        }

        switch field {
        case "event": eventType = String(value)
        case "data":
            dataLines.append(String(value))
            hasData = true
        case "id": if !value.contains("\0") { lastEventID = String(value) }
        default: break // `retry` and unknown fields are ignored
        }
        return nil
    }

    private mutating func dispatch() -> SSEEvent? {
        defer {
            eventType = ""
            dataLines.removeAll()
            hasData = false
        }
        guard hasData else { return nil }
        return SSEEvent(event: eventType.isEmpty ? "message" : eventType, data: dataLines.joined(separator: "\n"), id: lastEventID)
    }
}

extension SSEEvent {
    /// The `seq` of a `changed` event (`data: {"seq": N}`), nil for anything else.
    var changedSeq: Int? {
        guard event == "changed",
              let json = try? JSONSerialization.jsonObject(with: Data(data.utf8)) as? [String: Any] else { return nil }
        if let seq = json["seq"] as? Int { return seq }
        if let seq = json["seq"] as? Double { return Int(seq) }
        return nil
    }
}

/// Exponential backoff with jitter: `min(cap, base * 2^attempt)` scaled by a random factor in `0.5...1`, never below
/// `base` (so 1 s → 30 s by default).
struct Backoff: Sendable {
    var base: TimeInterval = 1
    var cap: TimeInterval = 30

    func delay(attempt: Int, jitter: Double = Double.random(in: 0.5...1)) -> TimeInterval {
        let exponential = base * pow(2, Double(min(max(attempt, 0), 16)))
        return max(base, min(cap, exponential) * jitter)
    }
}
