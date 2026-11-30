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
        #expect(after.panelBodies == 0)
        #expect(after.rowProjections == 8)
        #expect(after.iconImageRequests == 1)
        #expect(before.iconImageRequests == 9)
    }

    private func replay(sessionCount: Int, baseline: Bool) async throws -> Counts {
        let sessions = (0..<sessionCount).map { PanelRowsMemoTests.session("fixture-\($0)") }
        let (core, store) = PanelRowsMemoTests.liveStore(sessions)
        let panel = PanelController(store: store)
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
        oldHost?.layoutSubtreeIfNeeded()
        _ = oldHost?.fittingSize
        counts.panelBodies = 0
        #expect(panel.hosting == nil)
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
                    oldHost?.needsLayout = true
                    oldHost?.layoutSubtreeIfNeeded()
                    _ = oldHost?.fittingSize
                    await drainMainQueue()
                } else if let newSlot = delivery.enqueue(update) {
                    #expect(slot == nil)
                    slot = newSlot
                }
            }
            if let update = slot?.take() { publish(update) }
            #expect(core.sessions.map(\.id) == order)
            #expect(core.health == .object(["fixture": .number(Double(7 + burst * 6))]))
        }
        _ = store.rows
        #expect(panel.hosting == nil)
        counts.rowProjections = store.rowProjections - initialProjections
        oldWindow?.contentView = nil
        oldWindow?.close()
        return counts
    }

    private enum ProbeError: Error { case expectedDelta }

    @Test func aDetachedPanelStaysInertAndReopensWithTheSameHost() async throws {
        let (core, store) = PanelRowsMemoTests.liveStore([PanelRowsMemoTests.session("first")])
        let panel = PanelController(store: store)
        var evaluations = 0
        #if DEBUG
        store.onPanelBody = { evaluations += 1 }
        #endif
        panel.open()
        let host = try #require(panel.hosting)
        _ = host.fittingSize
        let first = evaluations
        panel.trimClosedContent()
        #expect(panel.hosting === host)
        panel.close()
        await drainMainQueue()
        #expect(host.window == nil)
        let parked = evaluations
        for index in 1...48 {
            let row = PanelRowsMemoTests.session("fixture-\(index)")
            core.apply(.state(PanelRowsMemoTests.state(index + 1, [row])))
            await drainMainQueue()
        }
        #if DEBUG
        #expect(first > 0)
        #expect(evaluations == parked)
        #endif
        print("P2_PANEL_PARKED frames=48 bodies=\(evaluations - parked)")
        panel.open()
        defer { panel.close() }
        #expect(panel.hosting === host)
        #expect(host.window != nil)
        #expect(store.visibleRowIDs == ["fixture-48"])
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
