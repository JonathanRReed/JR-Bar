import Foundation
import Testing
import JRBarCore
@testable import JRBarApp

/// The card's content clock where the island uses it: the stage model the
/// window reports to, the switch that puts the old rule back, Reduce
/// Motion, and the window handing its tick length through. Every clock is
/// an argument; nothing here waits.
@Suite("Notch content clock on the stage")
@MainActor
struct NotchContentClockStageTests {
    private let idle = CGRect(x: 0, y: 0, width: 185, height: 32)
    private let card = CGRect(x: 0, y: 0, width: 320, height: 422)
    private var morph: NotchMorph {
        NotchMorph(rest: idle.height, open: card.height, restWidth: idle.width, openWidth: card.width)
    }

    /// The window's report for one move, played onto a stage model.
    private func drive(_ stage: NotchStageModel, opening: Bool, ticks: Int, dt: Double = 1.0 / 120) {
        var spring = NotchFrameSpring(at: opening ? idle : card)
        let to = opening ? card : idle
        spring.retarget(to, motion: NotchMotion.frameMotion(from: spring.frame, to: to))
        stage.noteFace(expanded: opening, settled: false)
        for _ in 1...ticks {
            spring.integrate(dt: dt)
            stage.setOpenness(morph.openness(size: spring.frame.size), expanded: opening, dt: dt)
        }
    }

    @Test("settled is settled: the end of a move puts the content whole or gone, never between")
    func settlingSnaps() {
        let stage = NotchStageModel(directional: true)
        drive(stage, opening: true, ticks: 4)
        #expect(stage.sheet.opacity > 0 && stage.sheet.opacity < 1)
        stage.noteFace(expanded: true, settled: true)
        #expect(stage.sheet == .settled && stage.openness == 1)
        stage.noteFace(expanded: false, settled: true)
        #expect(stage.sheet.opacity == 0 && stage.openness == 0)
        #expect(stage.content?.settled == true)
    }

    @Test("a toy builds its stage from the switch")
    func toyFollowsTheSwitch() {
        let key = "jrbar.notchStagedMotion"
        let defaults = UserDefaults.standard
        let saved = defaults.object(forKey: key)
        defer { saved.map { defaults.set($0, forKey: key) } ?? defaults.removeObject(forKey: key) }
        defaults.removeObject(forKey: key)
        #expect(NotchStageModel(directional: NotchIslandWindow.stagedMotion).content != nil, "on by default")
        defaults.set(false, forKey: key)
        #expect(NotchStageModel(directional: NotchIslandWindow.stagedMotion).content == nil)
    }

    @Test("Reduce Motion: the card is simply there and simply gone, no clock in between")
    func reduceMotionHasNoClock() {
        var state = ToysState()
        state.notch = NotchSettings(enabled: true, provider: .jrbar, islandEnabled: true)
        let core = CoreModel()
        let store = ToysStore(core: core, settings: SettingsStore(core: core), state: state,
                              cardModel: makeTestCardModel(), notchRuntimeEnabled: false)
        defer { withExtendedLifetime(store) {} }
        let toy: NotchToy = store.notch
        toy.islandVisible = true
        toy.reduceMotion = { true }
        toy.expand(held: true)
        #expect(toy.stage.sheet == .settled, "no blur, no scale, no lift")
        #expect(toy.stage.content?.settled == true)
        toy.collapseIsland()
        #expect(toy.stage.sheet.opacity == 0 && toy.stage.content?.settled == true)
    }
}
