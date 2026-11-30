import Testing
@testable import JRBarCore

struct NotchCompactSummaryTests {
    @Test("the resting face keeps the same facts and formats no card rows")
    func compactSummary() {
        let root = CoreSession(id: "lead", provider: "claude", label: "Example lead", mode: "working")
        let worker = CoreSession(id: "worker", provider: "codex", label: "Example worker", mode: "working")
        let unlinked = CoreSession(id: "unlinked", provider: "codex", mode: "working", unlinkedWorker: true)
        let waiting = CoreSession(id: "waiting", provider: "codex", mode: "waiting", since: 90)
        let failed = CoreSession(id: "failed", provider: "claude", mode: "failed", since: 100)
        let group = CoreAgentGroup(id: "example", rootWorkKey: root.id, rootProvider: root.provider,
                                   members: [root.id, worker.id], lineageEvidence: [])
        let sessions = [root, worker, unlinked, waiting, failed]

        for now in [102.0, 110.0] {
            var full = NotchIsland.summarize(sessions, groups: [group], now: now)
            let compact = NotchIsland.summarize(sessions, groups: [group], includeRows: false, now: now)
            #expect(compact.working == 1)
            #expect(compact.waiting == 1)
            #expect(compact.failed == (now < 105 ? 1 : 0))
            #expect(compact.oldestWaiting == waiting.id)
            #expect(full.rows.count + full.rows.flatMap(\.members).count == (now < 105 ? 6 : 5))
            #expect(compact.rows.isEmpty)
            full.rows.removeAll()
            #expect(compact == full)
        }
    }
}
