import Foundation
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// The panel's usage helpers use staged daemon data and no socket.
@Suite("Panel usage")
@MainActor
struct PanelUsageTests {

    @Test func unreadableFocusMarksRetainedQuietStale() throws {
        let core = CoreModel()
        core.handle(.connected)
        let store = PanelStore(core: core, screenBarShown: false)
        core.apply(try CoreCodec.decode(line: #"{"t":"state","v":1,"generation":1,"focus":{"mode":"dim"}}"#))
        #expect(store.quietLabel == "Lights dimmed")
        core.apply(try CoreCodec.decode(line: #"{"t":"state","v":1,"generation":2,"focus":false}"#))
        #expect(core.isLive)
        #expect(store.quietLabel == "Lights dimmed · stale")
        core.apply(try CoreCodec.decode(line: #"{"t":"state","v":1,"generation":3,"focus":{"mode":"mute"}}"#))
        #expect(store.quietLabel == "Quiet, lights on")
    }
    // MARK: What each row says

    private let now = BrokenUsageSources.now

    private func provider(_ id: String, _ pct: Double?, state: String? = nil, fidelity: String? = nil,
                          resetsIn: Double? = 3 * 3600, forecast: CoreUsageForecast? = nil,
                          incident: String? = nil, action: String? = nil) -> CoreProviderUsage {
        BrokenUsageSources.provider(id, pct, state: state, fidelity: fidelity, resetsIn: resetsIn,
                                    forecast: forecast, incident: incident, action: action)
    }

    @Test("past its reset a window says it is waiting for a new reading")
    func resetWords() {
        #expect(PanelStore.countdown(to: now.timeIntervalSince1970 - 5, now: now) == "reset — waiting for a new reading")
        #expect(PanelStore.countdown(to: now.timeIntervalSince1970 + 90 * 60, now: now) == "resets in 1h 30m")
    }

    @Test("a reset or a pause far out of range still reads as words, and the last seconds say 1m")
    func countdownsNeverTrap() {
        #expect(PanelStore.countdown(to: 1e300, now: now) != nil)
        #expect(PanelStore.countdown(to: .infinity, now: now) != nil)
        #expect(PanelStore.elapsed(since: Date(timeIntervalSince1970: -1e300), now: now) != nil)
        #expect(PanelStore.quietLabel(word: "Paused", secondsLeft: 20) == "Paused 1m")
        #expect(PanelStore.quietLabel(word: "Paused", secondsLeft: 52 * 60) == "Paused 52m")
        #expect(PanelStore.quietLabel(word: "Paused", secondsLeft: 0) == "Paused")
        #expect(PanelStore.quietLabel(word: "Paused", secondsLeft: 1e300).hasPrefix("Paused"))
    }

    @Test("0 %, windowless, not-found and disabled providers fold into one quiet row")
    func quietProvidersFold() {
        #expect(!PanelStore.foldsIntoQuietRow(provider("claude", 40)))
        #expect(!PanelStore.foldsIntoQuietRow(provider("claude", nil)), "no reading is not a zero")
        #expect(PanelStore.foldsIntoQuietRow(provider("pi", 0)))
        #expect(PanelStore.foldsIntoQuietRow(provider("pi", 0.3)), "rounds to 0 %")
        #expect(PanelStore.foldsIntoQuietRow(CoreProviderUsage(id: "grok", state: "needs_sign_in")))
        #expect(PanelStore.foldsIntoQuietRow(provider("copilot", 12, state: "disabled")))
        #expect(PanelStore.foldsIntoQuietRow(provider("cursor", 12, state: "source_not_found")))
    }

    @Test("a stale or troubled provider at 0 % keeps its own row, and a no-quota source says so")
    func quietRowNeverBuriesNews() {
        #expect(!PanelStore.foldsIntoQuietRow(provider("claude", 0, state: "stale", action: "Reconnect Claude")),
                "an old reading must wear its Stale tag")
        #expect(!PanelStore.foldsIntoQuietRow(provider("pi", 0, fidelity: "stale")))
        #expect(!PanelStore.foldsIntoQuietRow(provider("codex", 0.2, incident: "Elevated errors")),
                "an outage is not 'at 0%'")
        #expect(PanelStore.foldsIntoQuietRow(provider("pi", 0)))

        let noQuota = CoreProviderUsage(id: "opencode", windows: [], quotaSource: false)
        #expect(PanelStore.foldsIntoQuietRow(noQuota))
    }

    @Test("the panel gives zero readings and unavailable sources their own rows")
    func allProviderStatesCountInTheLayout() {
        let core = CoreModel()
        core.handle(.connected)
        core.apply(.state(CoreState(usage: CoreUsage(providers: [
            CoreProviderUsage(id: "claude", windows: [CoreUsageWindow(name: "5h", usedPct: 40)]),
            CoreProviderUsage(id: "pi", windows: [CoreUsageWindow(name: "Daily", usedPct: 0)]),
            CoreProviderUsage(id: "grok", state: "needs_sign_in"),
            CoreProviderUsage(id: "cursor", state: "source_not_found"),
        ]))))
        let store = PanelStore(core: core, draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.usage"))!, screenBarShown: false)
        #expect(store.usage.map(\.id) == ["claude"])
        #expect(store.layoutContent.usageProviders == 4)
    }
}
