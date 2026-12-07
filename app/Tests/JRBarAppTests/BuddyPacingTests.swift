import AppKit
import Foundation
import Testing
import JRBarCore
@testable import JRBarApp

/// The buddy's energy budget: the session list is reduced once per
/// document, not once per frame, and the timeline draws at 30 fps while
/// anything moves and a slow breath's worth while nothing does.
@Suite("Buddy pacing", .hangGuard)
@MainActor
struct BuddyPacingTests {
    private let t0 = Date(timeIntervalSince1970: 1_700_000_000)

    private func makeToy() -> (NotchBuddyToy, ToysStore, CoreModel) {
        let core = CoreModel()
        var state = ToysState()
        state.notchBuddy.enabled = true
        let store = ToysStore(core: core, settings: SettingsStore(core: core),
                              state: state, cardModel: makeTestCardModel(),
                              notchRuntimeEnabled: false)
        return (store.notchBuddy, store, core)
    }

    private func working(_ id: String, provider: String = "claude") -> CoreSession {
        CoreSession(id: id, provider: provider, mode: "tool_running", lifecycle: "active")
    }

    @Test("the digest follows a new document at once, not on the next frame")
    func digestFollowsDocuments() {
        let (toy, store, core) = makeToy()
        #expect(toy.summary(at: t0).working == 0)
        #expect(toy.frameInterval(scale: 1) == 0.25)
        core.apply(.state(CoreState(generation: 1, sessions: [working("a"), working("b", provider: "codex")])))
        let busy = toy.summary(at: t0)
        #expect(busy.working == 2)
        #expect(busy.mood == .pacing)
        #expect(busy.workingProvider == nil, "two providers split the work")
        #expect(toy.frameInterval(scale: 1) == NotchBuddyToy.activeInterval)
        core.apply(.state(CoreState(generation: 2, sessions: [])))
        #expect(toy.summary(at: t0).working == 0)
        #expect(toy.frameInterval(scale: 1) == 0.25)
        _ = store
    }

    @Test("a tap keeps the timeline lively for the beat, then lets it rest")
    func beatsAreLively() async throws {
        guard !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion else { return }
        let (toy, store, _) = makeToy()
        #expect(toy.livelyUntil == nil)
        let timers = ManualTimers()
        toy.livelyTimer = { timers.arm($0, $1) }
        toy.tapped(at: Date())
        #expect(toy.livelyUntil != nil)
        #expect(toy.frameInterval(scale: 1) == NotchBuddyToy.activeInterval)
        timers.advance(by: NotchBuddyToy.livelyWindow + 0.3)
        #expect(toy.livelyUntil == nil)
        #expect(toy.frameInterval(scale: 1) == 0.25)
        _ = store
    }

    @Test("the pure digest counts, tints and picks the focus")
    func digestOfSessions() {
        let asking = CoreSession(id: "ask", provider: "codex", mode: "waiting_for_user",
                                 lifecycle: "active", nextActor: "user")
        let digest = NotchBuddyToy.digest(of: [working("a"), working("b"), asking])
        #expect(digest.working == 2)
        #expect(digest.dominantProvider == "claude")
        #expect(digest.workingProvider == "claude")
        #expect(digest.isAwake)
        #expect(NotchBuddyToy.digest(of: []).isAwake == false)
    }
}
