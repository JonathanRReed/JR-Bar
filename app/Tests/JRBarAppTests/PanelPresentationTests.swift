import JRBarTestSupport
import Foundation
import Testing
@testable import JRBarApp
@testable import JRBarCore

@MainActor
@Suite("Panel presentation", .serialized, .renderProofAppearance)
struct PanelPresentationTests {
    @Test("open panel Quiet countdown follows its manually advanced clock")
    func openQuietCountdown() {
        let reference = Date()
        let state = CoreState(focus: CoreFocus(mode: "dim", source: "schedule",
                                               until: reference.addingTimeInterval(1800).timeIntervalSince1970))
        withPanel(state) { store in
            store.isOpen = true
            store.now = reference.addingTimeInterval(300)
            #expect(store.quietLabel == "Lights dimmed 25m")
            #expect(!store.quietIsOurs)
        }
    }

    @Test("an elapsed countdown keeps the daemon's Quiet state")
    func elapsedQuietCountdown() {
        let reference = Date()
        let state = CoreState(focus: CoreFocus(mode: "pause", source: "override",
                                               until: reference.addingTimeInterval(-60).timeIntervalSince1970))
        withPanel(state) { store in
            store.isOpen = false
            store.now = reference.addingTimeInterval(-7200)
            #expect(store.quietLabel == "Quiet")
            #expect(store.quiet?.mode == "pause")
            #expect(store.core.state?.focus == state.focus)
        }
    }

    private func withPanel(_ state: CoreState, _ body: (PanelStore) throws -> Void) rethrows {
        let suite = ScratchDefaults.suiteName("panel-presentation")
        defer { ScratchDefaults.remove(suite) }
        let core = WindowsRenderProofTests.liveCore(state)
        let store = PanelStore(core: core, draftsDefaults: ScratchDefaults.open(suite), screenBarShown: false)
        store.animationsArmed = false
        store.screenHeight = 1200
        try body(store)
    }
}
