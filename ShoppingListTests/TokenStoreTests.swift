import Foundation
import Testing
@testable import ShoppingList

/// Runs against the real Keychain of the test host (shared access group, or the default group when unentitled).
@Suite(.serialized)
struct TokenStoreTests {
    @Test func savesReadsOverwritesAndClears() throws {
        let store = TokenStore(service: "tests.\(UUID().uuidString)")
        defer { store.clear() }
        #expect(store.token() == nil)

        try store.save("first")
        #expect(store.token() == "first")

        try store.save("second")
        #expect(store.token() == "second")

        store.clear()
        #expect(store.token() == nil)
    }

    @Test func worksWithoutAccessGroup() throws {
        let store = TokenStore(service: "tests.\(UUID().uuidString)", accessGroup: nil)
        defer { store.clear() }
        try store.save("token")
        #expect(store.token() == "token")
    }
}
