import AppKit
import JRBarCore
import Observation
import Synchronization
import Testing
@testable import JRBarApp

@MainActor
struct NotchSummaryCostTests {
    #if DEBUG
    @Test("a prewarmed card releases its measurement host")
    func measurementHostIsTemporary() async {
        let core = CoreModel()
        let owner = ToysStore(core: core, settings: SettingsStore(core: core),
                              state: ToysState(), cardModel: makeTestCardModel(), notchRuntimeEnabled: false)
        let window = NotchIslandWindow(toy: owner.notch!)
        defer { window.contentView = nil; window.close() }
        var measurements = 0
        weak var probe: NSView?
        window.onHeightProbe = {
            measurements += 1
            probe = $0
        }
        window.prewarmExpandedCard(width: 320)
        await drainMainQueue()
        #expect(measurements == 1)
        #expect(probe == nil)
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
