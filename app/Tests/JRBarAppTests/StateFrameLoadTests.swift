import AppKit
import Observation
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore
import JRBarUI

@MainActor
@Suite("State frames under load", .serialized)
struct StateFrameLoadTests {
    private final class Change: @unchecked Sendable {
        var fired = false

        init(_ read: () -> Void) {
            withObservationTracking(read) { [weak self] in self?.fired = true }
        }
    }

    private struct Counts {
        var deliveries = 0
        var publishes = 0
        var panelBodies = 0
        var rowProjections = 0
        var iconImageRequests = 0
    }

    @Test(arguments: [1, 8, 24])
    func rosterBursts(sessionCount: Int) async throws {
        let before = try await replay(sessionCount: sessionCount, baseline: true)
        let after = try await replay(sessionCount: sessionCount, baseline: false)
        for (mode, counts) in [("baseline", before), ("candidate", after)] {
            print("P2 \(mode) sessions=\(sessionCount) frames=48 deliveries=\(counts.deliveries) publishes=\(counts.publishes) panel_bodies=\(counts.panelBodies) row_projections=\(counts.rowProjections) icon_image_requests=\(counts.iconImageRequests)")
        }
        #expect(before.deliveries == 48)
        #expect(after.deliveries == 8)
        #expect(after.publishes < before.publishes)
        #if DEBUG
        #expect(after.panelBodies > 0)
        #expect(after.panelBodies < before.panelBodies)
        #endif
        #expect(after.rowProjections == 8)
        #expect(after.iconImageRequests == 1)
        #expect(before.iconImageRequests == 9)
    }

    private func replay(sessionCount: Int, baseline: Bool) async throws -> Counts {
        let sessions = (0..<sessionCount).map { PanelRowsMemoTests.session("fixture-\($0)") }
        let (core, store) = PanelRowsMemoTests.liveStore(sessions)
        let panel = baseline ? nil : PanelController(store: store)
        let renderer = StatusIconRenderer()
        var counts = Counts()
        #if DEBUG
        store.onPanelBody = { counts.panelBodies += 1 }
        #endif
        // The previous controller kept a host attached while ordered out.
        let oldWindow = baseline ? WindowContentLifecycleTests.window() : nil
        oldWindow?.isReleasedWhenClosed = false
        let oldHost = oldWindow.map { _ in NSHostingView(rootView: PanelView(store: store)) }
        oldWindow?.contentView = oldHost
        let host = oldHost ?? panel?.hosting
        host?.layoutSubtreeIfNeeded()
        _ = host?.fittingSize
        counts.panelBodies = 0
        _ = store.rows
        let initialProjections = store.rowProjections
        var currentSpec: StatusIconSpec?
        var accumulator = CoreStateAccumulator()
        accumulator.replace(PanelRowsMemoTests.state(1, sessions))
        var delivery = CoreStateDelivery()
        var order = sessions.map(\.id)

        func updateIcon() {
            let dots = store.rows.map { SessionDot(id: $0.id, state: .working) }
            let spec = StatusIconSpec(style: .agents, sessions: dots)
            let key = baseline ? spec : spec.cacheKey
            guard key != currentSpec else { return }
            currentSpec = key
            _ = renderer.image(for: spec)
            counts.iconImageRequests += 1
        }

        func publish(_ update: CoreStateAccumulator.Update) {
            let observed = [
                Change { _ = core.state }, Change { _ = core.lastStateAt },
                Change { _ = core.sessions }, Change { _ = core.allSessions },
                Change { _ = core.health }, Change { _ = core.asks }
            ]
            core.publish(update)
            counts.deliveries += 1
            counts.publishes += observed.filter(\.fired).count
            updateIcon()
            if baseline {
                _ = store.screenBarWings
                _ = store.screenBarEarMarks
            }
        }

        func layOutHost() async {
            host?.needsLayout = true
            host?.layoutSubtreeIfNeeded()
            _ = host?.fittingSize
            await drainMainQueue()
        }

        updateIcon()
        for burst in 0..<8 {
            var slot: CoreStateDelivery.Slot?
            for offset in 0..<6 {
                let generation = 2 + burst * 6 + offset
                let slice: String
                if offset == 0 {
                    let removed = order.removeLast()
                    let added = "burst-\(burst)"
                    order.append(added)
                    let ids = order.map { "\"\($0)\"" }.joined(separator: ",")
                    slice = """
                    "sessions":{"generation":\(generation),"changes":{"\(added)":{"provider":"claude","kind":"main","mode":"working","since":1790000000}},"removed":["\(removed)"],"order":[\(ids)]}
                    """
                } else if offset.isMultiple(of: 2) {
                    let id = order[order.count - 1]
                    slice = """
                    "sessions":{"generation":\(generation),"changes":{"\(id)":{"updated_at":\(1790000000 + generation)}},"removed":[],"order":[\(order.map { "\"\($0)\"" }.joined(separator: ","))]}
                    """
                } else {
                    slice = """
                    "health":{"generation":\(generation),"value":{"fixture":\(generation)}}
                    """
                }
                let frame = try CoreCodec.decode(line: """
                {"t":"state_delta","v":1,"generation":\(generation),"base_generation":\(generation - 1),"now":\(1790000000 + generation),"slices":{\(slice)}}
                """)
                guard case .stateDelta(let delta) = frame else { throw ProbeError.expectedDelta }
                let decoded = try accumulator.apply(delta)
                let update = try #require(decoded)
                if baseline {
                    publish(update)
                    await layOutHost()
                } else if let newSlot = delivery.enqueue(update) {
                    #expect(slot == nil)
                    slot = newSlot
                }
            }
            if let update = slot?.take() {
                publish(update)
                await layOutHost()
            }
            #expect(core.sessions.map(\.id) == order)
            #expect(core.health == .object(["fixture": .number(Double(7 + burst * 6))]))
        }
        _ = store.rows
        counts.rowProjections = store.rowProjections - initialProjections
        oldWindow?.contentView = nil
        oldWindow?.close()
        return counts
    }

    private enum ProbeError: Error { case expectedDelta }

    @Test func theAttachedPanelKeepsItsHostAndReopensWithCurrentFacts() async throws {
        let one = PanelRowsMemoTests.session("one")
        let two = PanelRowsMemoTests.session("two")
        let three = PanelRowsMemoTests.session("three")
        let four = PanelRowsMemoTests.session("four")
        let (core, store) = PanelRowsMemoTests.liveStore([one, two, three])
        store.providerList.readRows = { [] }
        let panel = PanelController(store: store)
        var evaluations = 0
        #if DEBUG
        var renderedSessions: [String] = []
        var renderedUsage: [String] = []
        var renderedAsks: [String] = []
        store.onPanelBody = { [weak store] in
            guard let store else { return }
            evaluations += 1
            renderedSessions = store.core.allSessions.map(\.id)
            renderedUsage = store.panelUsage.map(\.id)
            renderedAsks = store.askRows.map(\.id)
        }
        #endif
        panel.open()
        let host = try #require(panel.hosting)
        _ = host.fittingSize
        #expect(store.readoutClockIsRunning)
        panel.trimClosedContent()
        #expect(panel.hosting === host)
        panel.close()
        await drainMainQueue()
        #expect(host.window != nil)
        #expect(!store.readoutClockIsRunning)
        let parkedClock = store.readoutClock.now
        let parked = evaluations
        let ask = CoreAsk(session: "four", kind: "permission", summary: "Example")
        let window = CoreUsageWindow(name: "5h", usedPct: 21)
        let usage = CoreUsage(providers: [CoreProviderUsage(id: "codex", windows: [window])])
        for index in 1...48 {
            let changingRow = PanelRowsMemoTests.session("two", since: Double(index))
            var state = PanelRowsMemoTests.state(index + 1, index < 24 ? [changingRow, one, four] : [four, changingRow])
            if index == 48 {
                state.asks = [ask]
                state.usage = usage
            }
            core.apply(.state(state))
            await drainMainQueue()
        }
        #expect(store.readoutClock.now == parkedClock)
        print("P3_PANEL_ATTACHED frames=48 bodies=\(evaluations - parked) clock_running=\(store.readoutClockIsRunning)")
        panel.open()
        defer { panel.close() }
        #expect(panel.hosting === host)
        #expect(store.visibleRowIDs == ["four", "two"])
        #expect(store.panelUsage.map(\.id) == ["codex"])
        #expect(store.askRows.map(\.id) == ["four"])
        #if DEBUG
        #expect(renderedSessions == ["four", "two"])
        #expect(renderedUsage == ["codex"])
        #expect(renderedAsks == ["four"])
        #endif
    }

    @Test func closingDismissesPanelPopoversAndKeepsTheirDraftsAfterPressure() async throws {
        let (_, store) = PanelRowsMemoTests.liveStore([PanelRowsMemoTests.session("first")])
        let panel = PanelController(store: store)
        weak var originalHost: NSView?
        autoreleasepool {
            panel.open()
            originalHost = panel.hosting
            store.devicesShown = true
            store.accountToName = CoreProviderUsage(id: "claude")
            store.accountName = "Half typed"
            let devices = store.popoverBinding(get: { store.devicesShown }, set: { store.devicesShown = $0 })
            let account = store.popoverBinding(get: { store.accountToName != nil }, set: {
                if !$0 { store.accountToName = nil }
            })
            #expect(devices.wrappedValue && account.wrappedValue)
            panel.close()
            #expect(!devices.wrappedValue && !account.wrappedValue)
            devices.wrappedValue = false
            account.wrappedValue = false
            panel.trimClosedContent()
        }
        await drainMainQueue()
        #expect(panel.hosting == nil)
        #expect(originalHost == nil)
        panel.open()
        defer { panel.close() }
        #expect(panel.hosting != nil)
        #expect(store.accountName == "Half typed")
        #expect(store.accountToName?.id == "claude")
        #expect(store.devicesShown)
        let devices = store.popoverBinding(get: { store.devicesShown }, set: { store.devicesShown = $0 })
        #expect(devices.wrappedValue)
        devices.wrappedValue = false
        #expect(!store.devicesShown)
    }
}
