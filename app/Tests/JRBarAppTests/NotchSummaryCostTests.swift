import AppKit
import JRBarCore
import Observation
import Synchronization
import Testing
@testable import JRBarApp

@MainActor
struct NotchSummaryCostTests {
    #if DEBUG
    @Test("the grow uses the prewarmed host once and releases it")
    func measurementHostIsTemporary() async {
        let core = CoreModel()
        let owner = ToysStore(core: core, settings: SettingsStore(core: core),
                              state: ToysState(), cardModel: makeTestCardModel(), notchRuntimeEnabled: false)
        let window = NotchIslandWindow(toy: owner.notch!)
        defer { window.contentView = nil; window.close() }
        owner.notch?.cardModel.pinned = true
        let coldHeight = window.expandedCardHeight(width: 320)
        owner.notch?.cardModel.pinned = false
        var measurements = 0
        weak var prepared: NSView?
        window.onHeightProbe = {
            measurements += 1
            if measurements == 1 { prepared = $0 }
            else { #expect($0 === prepared) }
        }
        window.prewarmExpandedCard(width: 320)
        #expect(prepared != nil)
        window.prewarmExpandedCard(width: 320)
        #expect(measurements == 1)
        owner.notch?.cardModel.pinned = true
        let height = window.expandedCardHeight(width: 320)
        await drainMainQueue()
        #expect(height > 0)
        #expect(height == coldHeight)
        #expect(measurements == 2)
        #expect(prepared == nil)

        measurements = 0
        owner.notch?.cardModel.pinned = false
        window.prewarmExpandedCard(width: 320)
        #expect(prepared != nil)
        window.discardCardPrewarm()
        await drainMainQueue()
        #expect(prepared == nil)
        withExtendedLifetime(owner) {}
    }
    #endif

    @Test("a health-only frame wakes zero resting-face summaries")
    func summaryObservation() {
        let core = CoreModel()
        let owner = ToysStore(core: core, settings: SettingsStore(core: core),
                              state: ToysState(), cardModel: makeTestCardModel(), notchRuntimeEnabled: false)
        let toy = owner.notch!
        let main = CoreSession(id: "m", provider: "claude", label: "Synthetic job", mode: "working")
        let ask = CoreAsk(session: "w", summary: "Example decision", answerable: true, request: "fixture")
        let worker = CoreSession(id: "w", provider: "claude", kind: "worker", parent: main.id,
                                 label: "Synthetic worker", mode: "waiting", ask: ask)
        var state = CoreState(generation: 1, sessions: [main, worker], asks: [ask])
        core.apply(.state(state))

        let oldReads = Mutex(0)
        let faceReads = Mutex(0)
        withObservationTracking {
            _ = core.state?.askingWorkers
        } onChange: {
            oldReads.withLock { $0 += 1 }
        }
        withObservationTracking {
            let summary = toy.idleSummary
            var oldSummary = NotchIsland.summarize(state.mainSessions + state.askingWorkers, asks: state.asks,
                                                   groups: state.agentGroups, allSessions: state.sessions)
            #expect(oldSummary.rows.count == 2)
            #expect(summary.rows.isEmpty)
            oldSummary.rows.removeAll()
            #expect(summary == oldSummary)
            #expect(toy.idleLayout(for: summary) == toy.idleLayout)
        } onChange: {
            faceReads.withLock { $0 += 1 }
        }

        state.generation = 2
        state.health = .object(["heartbeat": .number(1)])
        core.apply(.state(state))
        #expect(oldReads.withLock { $0 } == 1)
        #expect(faceReads.withLock { $0 } == 0)

        state.generation = 3
        state.asks = []
        core.apply(.state(state))
        #expect(faceReads.withLock { $0 } == 1)
    }
}
