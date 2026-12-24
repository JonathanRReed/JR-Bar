import AppKit
import Foundation
@testable import JRBarCore
import Observation
import SwiftUI
import Testing
@testable import JRBarApp

/// The Agent Overview card reads a snapshot of the daemon — whether it
/// is live, and which providers report — written only when it changes,
/// so a `state` push redraws the card only when the card would change;
/// and the rules table builds one of its two layouts.
@Suite("Agent Overview snapshot")
@MainActor
struct AgentUtilitySnapshotTests {
    // MARK: Agent Overview

    private static func state(_ sessions: [CoreSession], hooks: [String: String]) -> CoreMessage {
        let health: JSONValue = .object(["hooks": .object(hooks.mapValues { .string($0) })])
        return .state(CoreState(sessions: sessions, health: health))
    }

    @Test("the snapshot names the providers with hooks or a session, and whether the monitor is live")
    func agentSnapshot() {
        let core = CoreModel()
        core.handle(.connected)
        core.apply(Self.state([CoreSession(id: "s1", provider: "codex")], hooks: ["claude": "ok", "pi": "missing"]))
        let snapshot = AgentUtility.snapshot(of: core)
        #expect(snapshot.live)
        #expect(snapshot.reporting == ["claude", "codex"])
    }

    @Test("a state push that changes neither the providers nor the connection fires no observation")
    func agentSnapshotQuiet() {
        let core = CoreModel()
        core.handle(.connected)
        core.apply(Self.state([CoreSession(id: "s1", provider: "codex")], hooks: ["claude": "ok"]))
        let utility = AgentUtility(core: core)
        var stored = AgentOverviewSettings()
        utility.settings = { stored }
        utility.onSettingsChange = { stored = $0 }
        utility.refreshSnapshot()
        #expect(utility.alertProviders == ["claude", "codex"])

        let fired = ObservationFlag()
        withObservationTracking {
            _ = utility.alertProviders
            _ = utility.status
        } onChange: {
            fired.set()
        }
        // A new generation, a session moved on: the same providers.
        core.apply(Self.state([CoreSession(id: "s1", provider: "codex", updatedAt: 5)], hooks: ["claude": "ok"]))
        utility.refreshSnapshot()
        #expect(!fired.value, "the card and its chip stay put")

        core.apply(Self.state([CoreSession(id: "s1", provider: "codex"), CoreSession(id: "s2", provider: "grok")],
                              hooks: ["claude": "ok"]))
        utility.refreshSnapshot()
        #expect(fired.value, "a new provider reaches the card")
        #expect(utility.alertProviders.contains("grok"))
    }

    @Test("the chip follows the connection through the snapshot")
    func agentStatus() {
        let core = CoreModel()
        let utility = AgentUtility(core: core)
        var stored = AgentOverviewSettings()
        stored.enabled = true
        utility.settings = { stored }
        #expect(utility.status == .paused("Background service unavailable"))
        core.handle(.connected)
        core.apply(.state(CoreState()))
        utility.refreshSnapshot()
        #expect(utility.status == .on)
    }
}

/// Set from an observation's change callback, which may run anywhere.
private final class ObservationFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var fired = false

    var value: Bool {
        lock.lock()
        defer { lock.unlock() }
        return fired
    }

    func set() {
        lock.lock()
        fired = true
        lock.unlock()
    }
}
