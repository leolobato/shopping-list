import Foundation
import Testing
import UIKit
import UniformTypeIdentifiers
@testable import ShoppingList

struct DecodingTests {
    static let listFixture = """
    {
      "seq": 42,
      "groups": [
        {"id": "g1", "name": "Pancakes", "position": 2.0, "source": "recipe",
         "source_url": "https://example.com/pancakes", "created_at": "2026-12-09T10:15:30.123456Z"},
        {"id": "g2", "name": "Hardware", "position": 1, "source": "manual", "source_url": null,
         "created_at": "2026-12-09T10:15:30+00:00"}
      ],
      "items": [
        {"id": "i1", "group_id": null, "text": "Milk", "note": null, "position": 1.5, "checked_at": null,
         "created_by": "u1", "updated_at": "2026-12-09T10:15:30.123456"},
        {"id": "i2", "group_id": "g1", "text": "Flour", "note": "2 cups, sifted", "position": 3, "checked_at": "2026-12-09T11:00:00Z",
         "created_by": "u2", "updated_at": "2026-12-09T11:00:00.5Z"}
      ]
    }
    """

    @Test func decodesListSnapshot() throws {
        let list = try decode(ListSnapshot.self, Self.listFixture)
        #expect(list.seq == 42)
        #expect(list.groups.count == 2)
        #expect(list.groups[0] == ListGroup(
            id: "g1", name: "Pancakes", position: 2, source: "recipe", sourceURL: "https://example.com/pancakes",
            createdAt: utc(2026, 12, 9, 10, 15, 30).addingTimeInterval(0.123456)
        ))
        #expect(list.groups[1].sourceURL == nil)
        #expect(list.groups[1].position == 1)

        let milk = list.items[0]
        #expect(milk.groupID == nil)
        #expect(milk.note == nil)
        #expect(milk.checkedAt == nil)
        #expect(!milk.isChecked)
        #expect(milk.createdBy == "u1")

        let flour = list.items[1]
        #expect(flour.groupID == "g1")
        #expect(flour.note == "2 cups, sifted")
        #expect(flour.checkedAt == utc(2026, 12, 9, 11, 0, 0))
        #expect(flour.isChecked)
    }

    @Test func snapshotRoundTripsThroughLocalPersistence() throws {
        let list = try decode(ListSnapshot.self, Self.listFixture)
        let data = try JSONCoding.makeEncoder().encode(list)
        let decoded = try JSONCoding.makeDecoder().decode(ListSnapshot.self, from: data)
        #expect(decoded.seq == list.seq)
        #expect(decoded.items.map(\.id) == list.items.map(\.id))
        let original = try #require(list.groups[0].createdAt)
        let roundTripped = try #require(decoded.groups[0].createdAt)
        #expect(abs(original.timeIntervalSince(roundTripped)) < 0.001)
    }

    @Test(arguments: [
        ("2026-12-09T10:15:30Z", 0.0),
        ("2026-12-09T10:15:30+00:00", 0.0),
        ("2026-12-09T10:15:30", 0.0),
        ("2026-12-09 10:15:30", 0.0),
        ("2026-12-09T12:15:30+02:00", 0.0),
        ("2026-12-09T05:15:30-0500", 0.0),
        ("2026-12-09T10:15:30.5Z", 0.5),
        ("2026-12-09T10:15:30.123Z", 0.123),
        ("2026-12-09T10:15:30.123456Z", 0.123456),
        ("2026-12-09T10:15:30.123456+00:00", 0.123456),
        ("2026-12-09T10:15:30.123456", 0.123456),
    ])
    func parsesISO8601Variants(input: String, fraction: Double) throws {
        let date = try #require(ISO8601.parse(input))
        let expected = utc(2026, 12, 9, 10, 15, 30).addingTimeInterval(fraction)
        #expect(abs(date.timeIntervalSince(expected)) < 0.000_01)
    }

    @Test func rejectsInvalidDates() {
        #expect(ISO8601.parse("yesterday") == nil)
        #expect(ISO8601.parse("2026-12-09T10:15:30.abcZ") == nil)
        #expect(throws: DecodingError.self) {
            _ = try decode(ListItem.self, #"{"id":"i","text":"x","position":1,"updated_at":"nope"}"#)
        }
    }

    @Test func decodesOpsResponse() throws {
        let json = """
        {"seq": 7, "results": [
          {"op_id": "a", "status": "applied"},
          {"op_id": "b", "status": "duplicate", "error": null},
          {"op_id": "c", "status": "noop"},
          {"op_id": "d", "status": "error", "error": "unknown group"},
          {"op_id": "e", "status": "weird"}
        ]}
        """
        let response = try decode(OpsResponse.self, json)
        #expect(response.seq == 7)
        #expect(response.results.map(\.status) == [.applied, .duplicate, .noop, .error, .unknown("weird")])
        #expect(response.results[3].error == "unknown group")
    }

    // Account / auth fixtures below are verbatim server output (FastAPI app driven through httpx, see server/tests/auth).

    @Test func decodesAuthStart() throws {
        // POST /api/auth/start → 202
        let start = try decode(AuthStartResponse.self, #"{"login_id":"h5LLHqscu2Blri0JD5JDwy3i9y6uKRhNID_Nr37G4Aw"}"#)
        #expect(start.loginID == "h5LLHqscu2Blri0JD5JDwy3i9y6uKRhNID_Nr37G4Aw")
    }

    @Test func decodesVerifyResponses() throws {
        // POST /api/auth/verify {email, code} for a new account (no household yet)
        let session = try decode(AuthSession.self, """
        {"token":"_tBB_pBhYRYJh3cd7tM9zWxJlC3xUW6Mo0U2fEzm1lg","user":{"id":"0315cfd0-ed9a-4c2c-ac8d-0cd338ab3556",\
        "email":"admin@example.com","name":"admin"},"household":null}
        """)
        #expect(session.token == "_tBB_pBhYRYJh3cd7tM9zWxJlC3xUW6Mo0U2fEzm1lg")
        #expect(session.user == User(id: "0315cfd0-ed9a-4c2c-ac8d-0cd338ab3556", email: "admin@example.com", name: "admin"))
        #expect(session.household == nil)

        // POST /api/auth/verify {link_token} after auth/start with a valid invite_code
        let invited = try decode(AuthSession.self, """
        {"token":"DMDp90rQ3Zu9VncCo7pLRFUoMMdAzjL_uT2CSmtLcjI","user":{"id":"4a199a6a-152e-4b6b-bc29-01268fd4b2c6",\
        "email":"cy@example.com","name":"cy"},"household":{"id":"cde4af44-5728-4848-b877-13af23464199","name":"Home"}}
        """)
        #expect(invited.household == HouseholdSummary(id: "cde4af44-5728-4848-b877-13af23464199", name: "Home"))
    }

    @Test func decodesMe() throws {
        // GET /api/me before and after creating a household
        let fresh = try decode(Account.self, """
        {"id":"0315cfd0-ed9a-4c2c-ac8d-0cd338ab3556","email":"admin@example.com","name":"admin","household":null,\
        "can_create_household":true}
        """)
        #expect(fresh.user == User(id: "0315cfd0-ed9a-4c2c-ac8d-0cd338ab3556", email: "admin@example.com", name: "admin"))
        #expect(fresh.household == nil)
        #expect(fresh.canCreateHousehold)

        let member = try decode(Account.self, """
        {"id":"0315cfd0-ed9a-4c2c-ac8d-0cd338ab3556","email":"admin@example.com","name":"Ana",\
        "household":{"id":"cde4af44-5728-4848-b877-13af23464199","name":"Home"},"can_create_household":false}
        """)
        #expect(member.user.name == "Ana")
        #expect(member.household?.name == "Home")
        #expect(!member.canCreateHousehold)

        // The cached copy round-trips through the same wire shape.
        let data = try JSONCoding.makeEncoder().encode(member)
        #expect(try JSONCoding.makeDecoder().decode(Account.self, from: data) == member)
        let json = try jsonObject(member)
        #expect(json["can_create_household"] as? Bool == false)
        #expect(json["email"] as? String == "admin@example.com")
    }

    @Test func decodesHouseholdSummaries() throws {
        // POST /api/households → 201, POST /api/households/join → 200
        let created = try decode(HouseholdSummary.self, #"{"id":"cde4af44-5728-4848-b877-13af23464199","name":"Home"}"#)
        #expect(created == HouseholdSummary(id: "cde4af44-5728-4848-b877-13af23464199", name: "Home"))
    }

    @Test func decodesHousehold() throws {
        // GET /api/household
        let household = try decode(Household.self, """
        {"id":"cde4af44-5728-4848-b877-13af23464199","name":"Home","members":[{"id":"0315cfd0-ed9a-4c2c-ac8d-0cd338ab3556",\
        "email":"admin@example.com","name":"Ana"}],"settings":{"staples":["salt","pepper","black pepper","kosher salt",\
        "sea salt","water","ice"],"llm_cleanup":true},"llm_available":false}
        """)
        #expect(household.name == "Home")
        #expect(household.members == [User(id: "0315cfd0-ed9a-4c2c-ac8d-0cd338ab3556", email: "admin@example.com", name: "Ana")])
        #expect(household.settings.staples.first == "salt")
        #expect(household.settings.staples.count == 7)
        #expect(household.settings.llmCleanup)
        #expect(!household.llmAvailable)
        #expect(household.summary == HouseholdSummary(id: "cde4af44-5728-4848-b877-13af23464199", name: "Home"))

        let available = try decode(Household.self, """
        {"id":"h","name":"H","members":[],"settings":{"staples":[],"llm_cleanup":false},"llm_available":true}
        """)
        #expect(available.llmAvailable)

        // PATCH /api/household body
        let patch = try jsonObject(HouseholdSettings(staples: ["salt"], llmCleanup: true))
        #expect(patch["llm_cleanup"] as? Bool == true)
    }

    @Test func decodesInvites() throws {
        // POST /api/household/invites → 201
        let invite = try decode(Invite.self, """
        {"code":"2VXAH8LC","url":"https://list.example.com/invite/2VXAH8LC","expires_at":"2026-01-08T12:00:00Z"}
        """)
        #expect(invite.code == "2VXAH8LC")
        #expect(invite.url == "https://list.example.com/invite/2VXAH8LC")
        #expect(invite.expiresAt == utc(2026, 1, 8, 12, 0, 0))

        // GET /api/household/invites
        let invites = try decode([Invite].self, """
        [{"code":"2VXAH8LC","url":"https://list.example.com/invite/2VXAH8LC","expires_at":"2026-01-08T12:00:00Z"}]
        """)
        #expect(invites.map(\.code) == ["2VXAH8LC"])
    }

    @Test func decodesTokensAndConnections() throws {
        // POST /api/tokens → 201 (plaintext shown once)
        let created = try decode(AccessToken.self, """
        {"id":"f89fede6-f5ee-4b21-b567-ce695ede0d11","name":"Claude Code","created_at":"2026-01-01T12:00:00Z",\
        "last_used_at":null,"token":"pat_EXAMPLE0example0EXAMPLE0example0EXAMPLE0"}
        """)
        #expect(created.token == "pat_EXAMPLE0example0EXAMPLE0example0EXAMPLE0")
        #expect(created.createdAt == utc(2026, 1, 1, 12, 0, 0))
        #expect(created.lastUsedAt == nil)

        // GET /api/tokens
        let tokens = try decode([AccessToken].self, """
        [{"id":"f89fede6-f5ee-4b21-b567-ce695ede0d11","name":"Claude Code","created_at":"2026-01-01T12:00:00Z","last_used_at":null}]
        """)
        #expect(tokens.map(\.name) == ["Claude Code"])
        #expect(tokens.first?.token == nil)

        // GET /api/connections (shape of the server's `ConnectionOut`; the capture had no OAuth grant)
        let connections = try decode([Connection].self, """
        [{"id":"c1","client_id":"client-abc","client_name":"claude.ai","created_at":"2026-01-01T12:00:00Z",\
        "last_used_at":"2026-01-02T08:30:00.123456Z"},
         {"id":"c2","client_id":null,"client_name":"ChatGPT","created_at":"2026-01-01T12:00:00Z","last_used_at":null}]
        """)
        #expect(connections.map(\.clientName) == ["claude.ai", "ChatGPT"])
        #expect(connections[0].clientID == "client-abc")
        #expect(connections[1].clientID == nil)
        #expect(connections[1].lastUsedAt == nil)
    }

    @Test func extractsAuthErrorMessages() {
        // Real error bodies: wrong code (400), rate limit (429), no household (403), bad invite (400).
        #expect(APIClient.errorMessage(from: Data(#"{"detail":"Invalid or expired code"}"#.utf8), status: 400) == "Invalid or expired code")
        #expect(APIClient.errorMessage(from: Data(#"{"detail":"Too many sign-in attempts. Try again later."}"#.utf8), status: 429)
            == "Too many sign-in attempts. Try again later.")
        #expect(APIClient.errorMessage(from: Data(#"{"detail":"Ask a household member for an invite"}"#.utf8), status: 403)
            == "Ask a household member for an invite")
        #expect(APIClient.errorMessage(from: Data(#"{"detail":"Invalid or expired invite code"}"#.utf8), status: 400)
            == "Invalid or expired invite code")
    }

    @Test func decodesRecipeResponses() throws {
        let preview = try decode(RecipePreview.self, """
        {"name": "Pancakes", "source_url": null, "ingredients": [
          {"name": "All-purpose flour", "note": "2 cups, sifted", "raw": "2 cups all-purpose flour, sifted", "is_staple": false, "include": true},
          {"name": "Salt", "note": null, "raw": "1 pinch salt", "is_staple": true, "include": false}
        ]}
        """)
        #expect(preview.name == "Pancakes")
        #expect(preview.sourceURL == nil)
        #expect(preview.ingredients.map(\.include) == [true, false])
        #expect(preview.ingredients[1].isStaple)

        let imported = try decode(RecipeImportResponse.self, #"{"group_id": "g1", "item_count": 5, "seq": 9}"#)
        #expect(imported == RecipeImportResponse(groupID: "g1", itemCount: 5, seq: 9))
    }

    @Test func decodesPreviewKind() throws {
        let body = #"{"name": "L", "source_url": null, "ingredients": [{"name": "Milk", "note": null, "raw": "Milk", "is_staple": false, "include": true}]"#
        #expect(try decode(RecipePreview.self, body + "}").kind == .recipe) // older servers
        #expect(try decode(RecipePreview.self, body + #", "kind": "list"}"#).kind == .list)
        #expect(try decode(RecipePreview.self, body + #", "kind": "menu"}"#).kind == .recipe)
    }

    @MainActor @Test func convertsRichTextToPlainText() throws {
        let html = Data("<p>Groceries:</p><ul><li>Milk</li><li>Eggs &amp; ham</li></ul>".utf8)
        let fromHTML = try #require(RichTextConverter.plainText(from: html, type: .html))
        let htmlLines = fromHTML.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }
        #expect(htmlLines.first == "Groceries:")
        #expect(htmlLines.contains { $0.hasSuffix("Milk") })
        #expect(htmlLines.contains { $0.hasSuffix("Eggs & ham") })

        let attributed = NSAttributedString(string: "Milk\nBread\n")
        let rtf = try attributed.data(
            from: NSRange(location: 0, length: attributed.length),
            documentAttributes: [.documentType: NSAttributedString.DocumentType.rtf]
        )
        #expect(RichTextConverter.plainText(from: rtf, type: .rtf) == "Milk\nBread")
        #expect(RichTextConverter.plainText(from: Data(), type: .rtf) == nil)
        #expect(RichTextConverter.plainText(from: rtf, type: .png) == nil)
    }

    @Test func encodesRecipeImportRequest() throws {
        let request = RecipeImportRequest(
            opID: "op", groupID: "g", name: "Soup", sourceURL: nil,
            ingredients: [.init(name: "Leeks", note: "2"), .init(name: "Stock", note: nil)]
        )
        let json = try jsonObject(request)
        #expect(json["op_id"] as? String == "op")
        #expect(json["group_id"] as? String == "g")
        #expect(json["source_url"] == nil)
        let ingredients = try #require(json["ingredients"] as? [[String: Any]])
        #expect(ingredients[0]["note"] as? String == "2")
        #expect(ingredients[1]["note"] == nil)

        let input = try jsonObject(RecipeInput(text: "Soup", fileData: Data([1, 2, 3]), fileName: "a.paprikarecipe"))
        #expect(input["file_b64"] as? String == "AQID")
        #expect(input["file_name"] as? String == "a.paprikarecipe")
    }

    @Test func extractsServerErrorMessages() {
        #expect(APIClient.errorMessage(from: Data(#"{"detail": "Not allowed"}"#.utf8), status: 403) == "Not allowed")
        #expect(APIClient.errorMessage(from: Data(#"{"detail": [{"msg": "a"}, {"msg": "b"}]}"#.utf8), status: 422) == "a; b")
        #expect(APIClient.errorMessage(from: Data(#"{"error": "boom"}"#.utf8), status: 500) == "boom")
        #expect(!APIClient.errorMessage(from: Data(), status: 404).isEmpty)
    }

    @Test func extractsRetryAfterFrom429() {
        let body = Data(#"{"detail": "Wait 25 seconds before sending another email.", "retry_after": 25}"#.utf8)
        #expect(APIClient.retryAfter(from: body, header: "30") == 25)
        #expect(APIClient.retryAfter(from: Data(#"{"detail": "x"}"#.utf8), header: " 3600 ") == 3600)
        #expect(APIClient.retryAfter(from: Data(), header: "Wed, 21 Oct 2026 07:28:00 GMT") == nil)
        #expect(APIClient.retryAfter(from: Data(), header: nil) == nil)
        #expect(APIError.rateLimited(retryAfter: 25, message: "").isTransient)
    }

    @Test func buildsMultipartBody() {
        let body = APIClient.multipartBody([.text("Soup"), .file(Data("x".utf8), fileName: "r.paprikarecipe")], boundary: "B")
        let string = String(decoding: body, as: UTF8.self)
        #expect(string.contains("--B\r\nContent-Disposition: form-data; name=\"text\"\r\n\r\nSoup\r\n"))
        #expect(string.contains("name=\"file\"; filename=\"r.paprikarecipe\"\r\nContent-Type: application/octet-stream\r\n\r\nx\r\n"))
        #expect(string.hasSuffix("--B--\r\n"))
    }

    @Test func keychainAccessGroupIgnoresUnresolvedValues() {
        // The test host is the app, so this reads the generated Info.plist; it must never be the raw build-setting text.
        let group = TokenStore.configuredAccessGroup()
        #expect(group.map { !$0.hasPrefix(".") && !$0.contains("$(") } ?? true)
    }
}
