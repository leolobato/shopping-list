import Foundation

/// JSON coders matching the server contract: snake_case keys (declared explicitly in each type's `CodingKeys`) and
/// ISO-8601 dates. Decoding accepts any number of fractional-second digits, `Z`, `±hh:mm` / `±hhmm` offsets, and
/// timestamps without an offset (treated as UTC).
enum JSONCoding {
    static func makeDecoder() -> JSONDecoder {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .custom { decoder in
            let container = try decoder.singleValueContainer()
            let string = try container.decode(String.self)
            guard let date = ISO8601.parse(string) else {
                throw DecodingError.dataCorruptedError(in: container, debugDescription: "Invalid ISO-8601 date: \(string)")
            }
            return date
        }
        return decoder
    }

    static func makeEncoder() -> JSONEncoder {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .custom { date, encoder in
            var container = encoder.singleValueContainer()
            try container.encode(ISO8601.format(date))
        }
        return encoder
    }
}

enum ISO8601 {
    // ISO8601DateFormatter is documented as thread-safe; it is only read after initialisation.
    nonisolated(unsafe) private static let wholeSeconds: ISO8601DateFormatter = {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter
    }()

    nonisolated(unsafe) private static let fractional: ISO8601DateFormatter = {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter
    }()

    static func format(_ date: Date) -> String { fractional.string(from: date) }

    /// Splits the string into `<date>T<hh:mm:ss>`, an optional fraction and an optional zone, then parses the whole-second
    /// part with `ISO8601DateFormatter` and adds the fraction back.
    static func parse(_ raw: String) -> Date? {
        var string = raw.trimmingCharacters(in: .whitespaces)
        // Python's `str(datetime)` uses a space separator.
        if string.count > 10, string[string.index(string.startIndex, offsetBy: 10)] == " " {
            let index = string.index(string.startIndex, offsetBy: 10)
            string.replaceSubrange(index...index, with: "T")
        }
        guard let tIndex = string.firstIndex(of: "T") else { return nil }

        let timePart = string[string.index(after: tIndex)...]
        // The zone starts at the first Z/+/- after the time.
        let zoneStart = timePart.firstIndex { $0 == "Z" || $0 == "z" || $0 == "+" || $0 == "-" }
        var zone = zoneStart.map { String(timePart[$0...]) } ?? "Z"
        if zone == "z" { zone = "Z" }
        // `+0000` → `+00:00`.
        if zone.count == 5, zone.first == "+" || zone.first == "-", !zone.contains(":") {
            zone.insert(":", at: zone.index(zone.startIndex, offsetBy: 3))
        }
        let clock = zoneStart.map { timePart[..<$0] } ?? timePart

        var wholeClock = Substring(clock)
        var fraction: Double = 0
        if let dot = clock.firstIndex(where: { $0 == "." || $0 == "," }) {
            wholeClock = clock[..<dot]
            let digits = clock[clock.index(after: dot)...]
            guard digits.allSatisfy(\.isNumber) else { return nil }
            fraction = Double("0." + digits) ?? 0
        }
        let normalized = String(string[...tIndex]) + wholeClock + zone
        guard let base = wholeSeconds.date(from: normalized) else { return nil }
        return base.addingTimeInterval(fraction)
    }
}
