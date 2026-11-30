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

    @Test func closedPanelReleasesItsHostAndShowsTheLatestRowsOnReopen() async throws {
        let (core, store) = PanelRowsMemoTests.liveStore([PanelRowsMemoTests.session("first")])
        let panel = PanelController(store: store)
        #expect(panel.hosting == nil)
        weak var oldHost: NSView?
        autoreleasepool {
            panel.open()
            oldHost = panel.hosting
            #expect(oldHost != nil)
            panel.close()
        }
        await drainMainQueue()
        #expect(panel.hosting == nil)
        #expect(oldHost == nil)
        #expect(store.retainedRowProjections == 0)
        core.apply(.state(PanelRowsMemoTests.state(2, [PanelRowsMemoTests.session("second")])))
        panel.open()
        defer { panel.close() }
        #expect(panel.hosting != nil)
        #expect(store.visibleRowIDs == ["second"])
    }
}
