import JRBarCore
import Testing
@testable import JRBarApp

@MainActor
@Suite("Papercut words")
struct PapercutWordsTests {
    @Test("activity captions use shared states instead of hook event codes", arguments: ["working", "tool_running", "waiting_for_input", "idle_ready", "ended_unconfirmed", "new_mode"])
    func activityCaptions(mode: String) {
        let session = CoreSession(id: "fixture", provider: "codex", mode: mode, event: "PreToolUse")
        #expect(session.activityCaption == SessionActivity.reduce(session).word)
        #expect(!session.activityCaption.contains("_"))
    }

    @Test("unknown codes have neutral fallbacks")
    func unknownCodes() {
        #expect(AskKindWords.title("new_internal_kind") == "Ask")
        #expect(UsageStatus.sourceState("new_source_state") == .unavailable)
        #expect(PanelStore.paceHint("new_pace") == nil)
        #expect(PanelStore.deviceWord("new_device") == "Light device")
        #expect(UsageCenterStore.fidelityLabel("new_fidelity") == "Source not reported")
        #expect(AuditGapWords.text("new_gap") == "Some session details are unavailable.")
        #expect(AuditGapWords.text("The export has partial coverage.") == "The export has partial coverage.")
        #expect(CoreHistoryRow(at: 0, kind: "new_kind").kindWord == "Other event")
    }
}
