import Foundation
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// Regression tests for panel focus shortcuts, fuzzy approval promotion,
/// and palette reply draft retargeting.
@Suite("Approval remediation", .hangGuard)
@MainActor
struct ApprovalRemediationTests {
    @MainActor
    private final class CallLog {
        var entries: [String] = []
    }

    private let now = Date(timeIntervalSince1970: 1_800_000_000)

    private func makeVerbs(_ log: CallLog) -> AgentPaletteVerbs {
        var verbs = AgentPaletteVerbs(
            open: { log.entries.append("open:\($0.id)") },
            approve: { log.entries.append("approve:\($0.request ?? "")") },
            deny: { log.entries.append("deny:\($0.request ?? "")") },
            snooze: { log.entries.append("snooze:\($0.id):\($1)") },
            copyPath: { log.entries.append("copy:\($0.id)") },
            reveal: { log.entries.append("reveal:\($0.id)") },
            dismiss: { log.entries.append("dismiss:\($0.id)") },
            clear: { log.entries.append("clear:\($0.id)") })
        verbs.reply = { log.entries.append("reply:\($0.request ?? ""):\($1)") }
        verbs.replyDraft = { _ in "" }
        verbs.setReplyDraft = { log.entries.append("draft:\($0.request ?? ""):\($1)") }
        return verbs
    }

    private func makeSessionRow(_ id: String, label: String, ask: CoreAsk) -> SessionRow {
        let session = CoreSession(
            id: id, provider: "claude", label: label, cwd: "/synthetic/\(label)",
            mode: "waiting", lifecycle: "active",
            since: now.timeIntervalSince1970 - 60, stale: false, ask: ask, remote: false)
        return SessionRow(session: session, pinnedAsk: nil)
    }

    // MARK: Row 3 — Tab focus cannot leave approval shortcuts targeting another ask

    @Test("control navigation disables selection-based approval chords until arrow selection resumes")
    func controlNavigationDisablesSelectionChords() {
        let askA = CoreAsk(session: "claude:session:a", kind: "permission", summary: "Run step A",
                           answerable: true, request: "req-a")
        let askB = CoreAsk(session: "claude:session:b", kind: "permission", summary: "Run step B",
                           answerable: true, request: "req-b")
        let sessions = [
            CoreSession(id: "claude:session:a", provider: "claude", mode: "waiting", lifecycle: "active", ask: askA),
            CoreSession(id: "claude:session:b", provider: "claude", mode: "waiting", lifecycle: "active", ask: askB),
        ]
        let (_, store) = PanelRowsMemoTests.liveStore(sessions)
        store.moveSelection(by: 1)
        let picked = store.selectedID
        #expect(picked == "claude:session:a")
        #expect(store.chordOwner(.approve) == "claude:session:a")

        // Tab enters control navigation: selection-based chords and chord badges turn off.
        store.navigatingControls = true
        #expect(store.chordOwner(.approve) == nil)
        #expect(store.chordOwner(.deny) == nil)
        let targetWhileTabbing = PanelStore.chordTarget(
            .approve, typingInField: false, selectedAsk: store.selectedAskID,
            askRows: store.visibleAskRows, navigatingControls: true)
        #expect(targetWhileTabbing == .none)
        let approveHandled = store.approveSelectedAsk()
        let denyHandled = store.denySelectedAsk()
        #expect(!approveHandled)
        #expect(!denyHandled)
        #expect(!store.isAnswerPending(askA))
        #expect(!store.isAnswerPending(askB))

        // Valid control: arrow selection exits control navigation and restores chord ownership.
        store.moveSelection(by: 1)
        #expect(!store.navigatingControls)
        #expect(store.selectedID == "claude:session:b")
        #expect(store.chordOwner(.approve) == "claude:session:b")
    }

    // MARK: Row 25 — Fuzzy navigation searches cannot promote Approve to primary

    @Test("fuzzy navigation queries never promote Approve, while explicit approve query still does")
    func fuzzyQueryNeverPromotesApprove() {
        let log = CallLog()
        let ask = CoreAsk(session: "claude:perf", summary: "Run benchmark", answerable: true, request: "req-perf")
        let row = makeSessionRow("claude:perf", label: "performance", ask: ask)
        let item = AgentPaletteRows.askItem(row: row, ask: ask, now: now, verbs: makeVerbs(log))

        // Regression: "open" fuzzy-matches "Approve performance" but must keep Open session as primary.
        let openHits = PaletteRanking.rank([item], query: "open", usage: PaletteUsage(), now: now)
        #expect(openHits.first?.id == item.id)
        #expect(openHits.first?.primary?.id == "open")
        #expect(openHits.first?.primary?.title != "Approve")

        let appHits = PaletteRanking.rank([item], query: "app perf", usage: PaletteUsage(), now: now)
        #expect(appHits.first?.primary?.id == "open")

        // Valid control: explicit "approve performance" still promotes Approve.
        let explicitHits = PaletteRanking.rank([item], query: "approve perf", usage: PaletteUsage(), now: now)
        #expect(explicitHits.first?.primary?.id == "approve")
        #expect(log.entries.isEmpty)
    }

    @Test("one matching ask keeps Open as primary on bare approve or partial navigation")
    func singleMatchingAskRejectsBareApproveAndPartialNavigation() {
        let log = CallLog()
        let ask = CoreAsk(session: "claude:perf", summary: "Approve release", answerable: true, request: "req-perf")
        let row = makeSessionRow("claude:perf", label: "performance", ask: ask)
        let item = AgentPaletteRows.askItem(row: row, ask: ask, now: now, verbs: makeVerbs(log))

        let model = PaletteModel()
        model.load(items: [item], usage: PaletteUsage(), now: now)
        for query in ["approve", "approve ", "open", "app perf"] {
            model.query = query
            #expect(model.rows.count == 1, "\(query)")
            #expect(model.selected?.id == item.id, "\(query)")
            #expect(model.selected?.primary?.id == "open", "\(query)")
        }
        #expect(PaletteRanking.promoting("approve", in: item, query: "approve").primary?.id == "open")
        _ = model.selected?.primary?.run()
        #expect(log.entries == ["open:claude:perf"])
    }

    // MARK: Row 60 — Palette reply drafts close when the underlying ask request changes

    @Test("palette reply draft closes on replacement ask and stays open on same-request reload")
    func paletteReplyClosesOnReplacementRequest() throws {
        let log = CallLog()
        let verbs = makeVerbs(log)
        let ask1 = CoreAsk(session: "claude:s-reply", summary: "First prompt", answerable: true,
                           replyable: true, request: "req-1")
        let item1 = AgentPaletteRows.askItem(
            row: makeSessionRow("claude:s-reply", label: "workspace", ask: ask1),
            ask: ask1, now: now, verbs: verbs)
        let reply1 = try #require(item1.actions.first { $0.id == "reply" })

        let model = PaletteModel()
        model.load(items: [item1], usage: PaletteUsage(), now: now)
        let started = model.beginInput(reply1, of: item1)
        #expect(started)
        model.inputText = "yes to first"

        // Valid control: reloading the same request identity keeps the draft open.
        let sameAsk = CoreAsk(session: "claude:s-reply", summary: "First prompt", answerable: true,
                              replyable: true, request: "req-1")
        let sameItem = AgentPaletteRows.askItem(
            row: makeSessionRow("claude:s-reply", label: "workspace", ask: sameAsk),
            ask: sameAsk, now: now, verbs: verbs)
        model.reload(items: [sameItem])
        #expect(model.inputActive)
        #expect(model.inputText == "yes to first")
        #expect(model.inputAction != nil)

        // Regression: replacing req-1 with req-2 on the same session closes input and clears draft.
        let ask2 = CoreAsk(session: "claude:s-reply", summary: "Second prompt", answerable: true,
                           replyable: true, request: "req-2")
        let item2 = AgentPaletteRows.askItem(
            row: makeSessionRow("claude:s-reply", label: "workspace", ask: ask2),
            ask: ask2, now: now, verbs: verbs)
        model.reload(items: [item2])
        #expect(!model.inputActive)
        #expect(model.inputText.isEmpty)
        #expect(model.inputAction == nil)
        #expect(log.entries.isEmpty)
    }
}
