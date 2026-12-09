import JRBarTestSupport
import AppKit
import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

/// A pinned Screen Bar peek folds on Esc, but its local monitor took every
/// Esc in the app, so Esc pressed in a Settings sheet or a text field folded
/// the peek and never reached the sheet. It reads the same rule as the notch
/// card (`CardEscapeWatch`): an Esc the peek's own window or no window owns
/// is taken, and any other JR-Bar window keeps its own. The keyboard is a
/// fake and nothing is shown.
@Suite("Screen Bar peek Esc", .renderProofAppearance)
@MainActor
struct ScreenBarPeekEscapeTests {
    @Test("Esc closes an attached menu before its expanded notch parent")
    func attachedMenuHasEscapePriority() {
        let keys = CardEscapeWatchTests.FakeKeys()
        var state = ToysState()
        state.notch = NotchSettings(enabled: true, provider: .jrbar, islandEnabled: true)
        let core = CoreModel()
        let store = ToysStore(core: core, settings: SettingsStore(core: core), state: state,
                              cardModel: makeTestCardModel(), notchRuntimeEnabled: false)
        let toy: NotchToy = store.notch
        toy.islandVisible = true
        toy.cardKeysLive = { true }
        toy.cardKeySource = keys.source
        toy.expand(held: true)
        #expect(toy.listensForEscape)
        toy.shelfKeyboardEngaged = true
        toy.syncCardKeyMonitors()
        let peek = ScreenBarPeek()
        peek.keySource = keys.source
        peek.onVisibilityChange = { [weak toy] in toy?.menuPopupShown = $0 }
        peek.anchor = {
            ScreenBarPeekAnchor(ear: CGRect(x: 5100, y: 5950, width: 32, height: 32),
                               band: CGRect(x: 5000, y: 5600, width: 200, height: 2),
                               screen: CGRect(x: 4000, y: 4000, width: 2000, height: 2000))
        }
        let panel = peek.makePanel()
        defer { peek.hide(); toy.collapseFromBand(); panel.orderOut(nil); withExtendedLifetime(store) {} }
        peek.show(pinned: true)
        #expect(!toy.shelfKeyboardEngaged)
        #expect(!toy.listensForEscape)
        #expect(keys.liveGlobal == 1)
        keys.pressElsewhere()
        #expect(!peek.isShown)
        #expect(toy.islandExpanded)
        #expect(toy.listensForEscape)
        #expect(keys.liveGlobal == 1)
        keys.pressElsewhere()
        #expect(!toy.islandExpanded)
        #expect(keys.liveGlobal == 0)
    }

    @Test("a pinned peek ignores an Esc meant for another window and folds on Esc in none")
    func peekTakesOnlyItsOwnEscape() {
        let keys = CardEscapeWatchTests.FakeKeys()
        let peek = ScreenBarPeek()
        peek.keySource = keys.source
        peek.installKeyMonitors()
        #expect(peek.listensForEscape)

        #expect(!keys.press(in: NSObject()), "a Settings sheet's Esc is the sheet's")
        #expect(peek.listensForEscape, "the peek is still pinned")

        #expect(keys.press(in: nil), "an Esc nobody else owns folds it")
        #expect(!peek.listensForEscape)
        #expect(keys.liveLocal == 0 && keys.liveGlobal == 0)
    }

    @Test("an Esc delivered to the peek's own window is taken")
    func peekTakesEscapeInItsOwnWindow() {
        let keys = CardEscapeWatchTests.FakeKeys()
        let peek = ScreenBarPeek()
        peek.keySource = keys.source
        // The panel exists but is never ordered in.
        let panel = peek.makePanel()
        defer { panel.close() }
        peek.installKeyMonitors()
        #expect(!keys.press(in: NSObject()))
        #expect(keys.press(in: panel))
        #expect(!peek.listensForEscape)
    }
}
