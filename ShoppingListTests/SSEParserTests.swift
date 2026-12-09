import Foundation
import Testing
@testable import ShoppingList

struct SSEParserTests {
    private func parse(_ text: String) -> [SSEEvent] {
        var parser = SSEParser()
        return parser.feed(Array(text.utf8))
    }

    @Test func parsesChangedEvent() {
        let events = parse("event: changed\ndata: {\"seq\": 12}\n\n")
        #expect(events == [SSEEvent(event: "changed", data: "{\"seq\": 12}", id: nil)])
        #expect(events.first?.changedSeq == 12)
    }

    @Test func ignoresCommentsAndPings() {
        let events = parse(": ping\n\n: ping\n\nevent: changed\n: interleaved comment\ndata: {\"seq\":1}\n\n")
        #expect(events.map(\.data) == ["{\"seq\":1}"])
    }

    @Test func joinsMultiLineData() {
        let events = parse("data: first\ndata: second\ndata:\ndata:third\n\n")
        #expect(events == [SSEEvent(event: "message", data: "first\nsecond\n\nthird", id: nil)])
    }

    @Test func handlesCRLFAndCR() {
        #expect(parse("event: changed\r\ndata: {\"seq\": 3}\r\n\r\n").first?.changedSeq == 3)
        #expect(parse("event: changed\rdata: {\"seq\": 4}\r\r").first?.changedSeq == 4)
        // Mixed terminators, CRLF split across feeds.
        var parser = SSEParser()
        #expect(parser.feed(Array("event: changed\r".utf8)).isEmpty)
        #expect(parser.feed(Array("\ndata: {\"seq\": 5}\r".utf8)).isEmpty)
        let events = parser.feed(Array("\n\n".utf8))
        #expect(events.first?.changedSeq == 5)
    }

    @Test func eventWithoutDataIsNotDispatched() {
        #expect(parse("event: changed\n\n").isEmpty)
        #expect(parse("\n\n\n").isEmpty)
    }

    @Test func incompleteEventWaitsForBlankLine() {
        var parser = SSEParser()
        #expect(parser.feed(Array("event: changed\ndata: {\"seq\": 1}\n".utf8)).isEmpty)
        #expect(parser.feed(Array("\n".utf8)).count == 1)
    }

    @Test func eventTypeResetsBetweenEvents() {
        let events = parse("event: changed\ndata: a\n\ndata: b\n\n")
        #expect(events.map(\.event) == ["changed", "message"])
    }

    @Test func fieldParsingRules() {
        // Only one leading space is stripped; a line without a colon is a field with an empty value; id persists.
        let events = parse("id: 7\ndata:  two spaces\nretry: 1000\nunknown: x\n\ndata\n\n")
        #expect(events == [
            SSEEvent(event: "message", data: " two spaces", id: "7"),
            SSEEvent(event: "message", data: "", id: "7"),
        ])
    }

    @Test func handlesUTF8() {
        #expect(parse("data: Crème brûlée 🍮\n\n").first?.data == "Crème brûlée 🍮")
    }

    @Test func feedLineAPI() {
        var parser = SSEParser()
        #expect(parser.feed(line: "event: changed") == nil)
        #expect(parser.feed(line: "data: {\"seq\": 9}") == nil)
        #expect(parser.feed(line: "")?.changedSeq == 9)
    }

    @Test func changedSeqOnlyForChangedEvents() {
        #expect(SSEEvent(event: "message", data: "{\"seq\": 1}").changedSeq == nil)
        #expect(SSEEvent(event: "changed", data: "not json").changedSeq == nil)
        #expect(SSEEvent(event: "changed", data: "{\"seq\": 2}").changedSeq == 2)
    }
}

struct BackoffTests {
    @Test func growsExponentiallyAndCaps() {
        let backoff = Backoff()
        #expect(backoff.delay(attempt: 0, jitter: 1) == 1)
        #expect(backoff.delay(attempt: 1, jitter: 1) == 2)
        #expect(backoff.delay(attempt: 3, jitter: 1) == 8)
        #expect(backoff.delay(attempt: 5, jitter: 1) == 30)
        #expect(backoff.delay(attempt: 100, jitter: 1) == 30)
    }

    @Test func jitterStaysWithinBounds() {
        let backoff = Backoff()
        #expect(backoff.delay(attempt: 0, jitter: 0.5) == 1) // never below base
        #expect(backoff.delay(attempt: 4, jitter: 0.5) == 8)
        for attempt in 0..<10 {
            let delay = backoff.delay(attempt: attempt)
            #expect(delay >= 1 && delay <= 30)
        }
    }
}
