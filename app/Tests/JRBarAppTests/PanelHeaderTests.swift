import Foundation
import Testing
@testable import JRBarCore
@testable import JRBarApp

/// The panel header's count line.
@Suite("Panel header")
struct PanelHeaderTests {
    @Test("two working sessions and an idle one: the header counts two of three")
    @MainActor
    func idleSessionIsNotCountedAsWorking() {
        let t = Date().timeIntervalSince1970
        let sessions = [
            CoreSession(id: "claude:a", provider: "claude", label: "a", cwd: "/tmp/a", mode: "working", since: t - 60),
            CoreSession(id: "codex:b", provider: "codex", label: "b", cwd: "/tmp/b", mode: "working", since: t - 60),
            CoreSession(id: "pi:c", provider: "pi", label: "c", cwd: "/tmp/c", mode: "idle", since: t - 600),
        ]
        let core = CoreModel()
        core.handle(.connected)
        core.apply(.state(CoreState(now: t, aggregate: CoreAggregate(mode: "working", active: 2), sessions: sessions)))
        let store = PanelStore(core: core, draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.tests"))!,
                               screenBarShown: false)
        store.now = Date(timeIntervalSince1970: t)
        #expect(store.aggregate.label == "Working")
        #expect(store.headerCounts == "2 working")
        #expect(store.rows.count == 3)
    }
}
