import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

@Suite("Observed panel facts")
@MainActor
struct PanelObservedFactsTests {
    @Test func presentAndAbsentFieldsUseOneCaption() {
        for mask in 0..<16 {
            let activity = CoreClaudeActivity(
                model: mask & 1 == 0 ? nil : "claude-sonnet-4-6",
                tasks: mask & 2 == 0 ? nil : .init(completed: 4, observedTotal: 5),
                idleTeammates: mask & 4 == 0 ? nil : 2,
                quotaAutoResume: mask & 8 == 0 ? nil : "stale")
            let words = SessionFactWords.detail(activity)
            #expect((words == nil) == (mask == 0))
            #expect(words?.contains("Model claude-sonnet-4-6") == (mask & 1 != 0) || mask == 0)
            #expect(words?.contains("4 of 5 observed tasks complete") == (mask & 2 != 0) || mask == 0)
            #expect(words?.contains("2 teammates reported idle") == (mask & 4 != 0) || mask == 0)
            #expect(words?.contains("Press Enter to resume") == (mask & 8 != 0) || mask == 0)
            let session = CoreSession(id: "claude:sample", provider: "claude", mode: "working", claudeActivity: activity)
            let row = SessionRow(session: session, pinnedAsk: nil)
            #expect(row.observedFacts == words)
            if let words {
                #expect(row.caption(now: .distantPast)?.text == words)
                #expect(row.help(now: .distantPast)?.contains(words) == true)
            }
        }
    }

    @Test func resumeOutcomesNeverInventASchedule() {
        #expect(SessionFactWords.detail(.init(quotaAutoResume: "fired")) == "Resumed")
        #expect(SessionFactWords.detail(.init(quotaAutoResume: "disabled")) == "Automatic resume ended")
        #expect(SessionFactWords.detail(.init(quotaAutoResume: "scheduled")) == nil)
        #expect(SessionFactWords.detail(.init(tasks: .init(completed: 6, observedTotal: 5), idleTeammates: 0)) == nil)
    }

    @Test func additivePayloadDoesNotLoseAnOlderOrMalformedSession() throws {
        let decoder = JSONDecoder()
        let complete = try decoder.decode(CoreSession.self, from: Data(#"{"id":"claude:sample","provider":"claude","claude_activity":{"model":"opus","tasks":{"completed":4,"observed_total":5},"idle_teammates":1,"quota_auto_resume":"fired"}}"#.utf8))
        #expect(complete.claudeActivity?.tasks?.completed == 4)
        #expect(complete.claudeActivity?.idleTeammates == 1)
        let old = try decoder.decode(CoreSession.self, from: Data(#"{"id":"claude:sample","provider":"claude"}"#.utf8))
        #expect(old.claudeActivity == nil)
        let malformed = try decoder.decode(CoreSession.self, from: Data(#"{"id":"claude:sample","provider":"claude","claude_activity":false}"#.utf8))
        #expect(malformed.id == old.id && malformed.claudeActivity == nil)
    }

    @Test func healthNoticeHonoursProviderThresholdAndExpiry() {
        for provider in ["claude", "codex"] {
            for count in [2, 3] {
                for expires in [999.0, 1000.0, 1001.0] {
                    let health: JSONValue = .object(["provider_local": .object(["claude": .object([
                        "reason": .string("server_error"), "sessions": .number(Double(count)), "expires_at": .number(expires),
                    ])])])
                    let notice = SessionFactWords.providerHealth(health, provider: provider, now: 1000)
                    #expect((notice != nil) == (provider == "claude" && count == 3 && expires > 1000))
                }
            }
        }
        #expect(SessionFactWords.providerHealth(nil, provider: "claude", now: 1000) == nil)
    }
}
