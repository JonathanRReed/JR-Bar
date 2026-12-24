import Foundation
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// The effects page: it opens on the light playing now, says why, gives an
/// effect to an agent in one click and can put the last one back.
@MainActor
@Suite("Studio agent light", .serialized, .hangGuard)
struct StudioAgentLightTests {
    static func light(_ id: String, _ label: String, energy: EffectEnergy = .medium) -> EffectDefinition {
        let cycle = EffectParameter(name: "duration_seconds", type: .number, defaultValue: 2.2, minimum: 0.5, maximum: 10)
        return EffectDefinition(id: id, label: label, description: "A light. More about it.", meaning: "provider animation: \(id)",
                                parameters: [cycle], energy: energy, catalog: "provider_animation",
                                preview: EffectPreview(program: "#00E5FF"))
    }

    static let catalog = EffectCatalog(effects: [
        light("auto", "Automatic"), light("breathe", "Breathe", energy: .low), light("heartbeat", "Heartbeat"), light("comet", "Comet"),
        EffectDefinition(id: "none", label: "Plain Color", meaning: "steady color"),
    ])

    /// Claude chose Heartbeat at its own pace; nobody chose for Codex.
    static let settings: JSONValue = ["colors": [
        "agent_colors": ["claude": "#D97757", "codex": "#2E93FF"],
        "provider_animation": ["claude": "heartbeat"],
        "provider_animation_parameters": ["claude": ["duration_seconds": 3]],
    ]]

    static func plan(_ played: String, _ agents: [(String, String)], reason: String = "") -> StudioLightPlan {
        let device = StudioLightPlan.Device(device: "strip", ledCount: 8, requestedMix: "weave", played: played, reason: reason,
                                            warnings: [], program: "#D97757", cueReason: nil,
                                            providers: agents.map { .init(provider: $0.0, animation: $0.1) })
        return StudioLightPlan(mixes: [StudioMix(id: "weave", name: "Weave", parameters: [])], devices: [device])
    }

    @Test func itOpensOnTheEffectPlayingNow() async throws {
        try await withStore { _, store in
            #expect(store.mode == .effects)
            await play(Self.plan("heartbeat", [("claude", "heartbeat")]), store)
            #expect(store.selectedID == nil && store.selected?.id == "heartbeat")
            // The settled agent keeps the page when another one starts.
            await play(Self.plan("auto", [("codex", "auto")]), store)
            #expect(store.lightAgent == "claude" && store.selected?.id == "heartbeat")
            store.chooseAgent("codex")
            #expect(store.selected?.id == "auto")
            store.selectedID = "comet"
            store.mode = .devices
            store.windowDidClose()
            #expect(store.mode == .effects && store.agent == nil && store.selectedID == nil)
        }
    }

    @Test func oneLineSaysWhyTheLightPlays() async throws {
        try await withStore { _, store in
            let cases: [(StudioLightPlan, String)] = [
                (Self.plan("heartbeat", [("claude", "heartbeat")]), "Claude is working. You chose Heartbeat for Claude."),
                (Self.plan("breathe", [("claude", "heartbeat")]),
                 "Claude is working. You chose Heartbeat, which cannot play at this speed, so Breathe plays."),
                (Self.plan("auto", [("codex", "auto")]), "Codex is working. You have not chosen a light for Codex, so it plays Automatic."),
                (Self.plan("weave", [("claude", "heartbeat"), ("codex", "auto")], reason: "Weave plays because Claude and Codex are working."),
                 "Weave plays because Claude and Codex are working."),
                (Self.plan("color_blend", [("claude", "heartbeat"), ("codex", "auto")], reason: "Smooth holds still."),
                 "Claude and Codex are working. Smooth holds still."),
                (Self.plan("ask", [("claude", "heartbeat")]), "Claude needs you. An ask always plays its own light."),
                (Self.plan("done", [("claude", "heartbeat")]), "Claude has finished. No agent is working."),
                (Self.plan("idle", []), "Nothing is playing. No agent is working."),
            ]
            for (plan, line) in cases {
                await play(plan, store)
                #expect(store.playingLine == line)
            }
        }
    }

    @Test func oneClickGivesTheEffectAndUndoPutsTheOldOneBack() async throws {
        try await withStore { fixture, store in
            await play(Self.plan("heartbeat", [("claude", "heartbeat")]), store)
            let comet = try #require(store.catalog?.effect("comet"))
            let heartbeat = try #require(store.catalog?.effect("heartbeat"))
            #expect(!store.canUse(heartbeat), "Claude already has it")
            let eventEffect = try #require(store.catalog?.effect("none"))
            #expect(!store.canUse(eventEffect), "an event effect is no working light")

            let use = try #require(store.use(comet))
            #expect(store.motion(of: "claude") == "comet", "the page answers the click before the service does")
            #expect(store.undoableSwap.map(store.sentence) == "Claude now plays Comet instead of Heartbeat.")
            var request = try await fixture.request()
            #expect(request["name"] == "set_assignment")
            #expect(request["args"]?["scope"] == "provider" && request["args"]?["target_id"] == "claude")
            #expect(request["args"]?["effect_id"] == "comet")
            choose("comet", ["duration_seconds": 2.2], generation: 2, store)
            try await fixture.release(result: [:])
            await use.value

            let undo = try #require(store.undoSwap())
            request = try await fixture.request()
            #expect(request["args"]?["effect_id"] == "heartbeat")
            #expect(request["args"]?["parameters"]?["duration_seconds"] == 3, "at the pace it had")
            choose("heartbeat", ["duration_seconds": 3], generation: 3, store)
            try await fixture.release(result: [:])
            await undo.value
            #expect(store.undoableSwap == nil && store.selected?.id == "heartbeat")
        }
    }

    @Test func undoForAnAgentNobodyChoseForClearsTheChoice() async throws {
        try await withStore { fixture, store in
            store.chooseAgent("codex")
            let comet = try #require(store.catalog?.effect("comet"))
            let use = try #require(store.use(comet))
            _ = try await fixture.request()
            let undo = store.undoSwap()
            #expect(undo == nil, "the save under way carries the undo")
            try await fixture.release(result: [:])
            let request = try await fixture.request()
            #expect(request["name"] == "clear_assignment")
            #expect(request["args"]?["target_id"] == "codex")
            try await fixture.release(result: [:])
            await use.value
            #expect(store.motion(of: "codex") == "auto")
        }
    }

    @Test func aRefusedChangeLeavesNothingToUndo() async throws {
        try await withStore { fixture, store in
            store.chooseAgent("claude")
            let comet = try #require(store.catalog?.effect("comet"))
            let use = try #require(store.use(comet))
            _ = try await fixture.request()
            try await fixture.release(error: "refused")
            await use.value
            #expect(store.motion(of: "claude") == "heartbeat" && store.undoableSwap == nil)
            #expect(store.lastError != nil)
        }
    }

    @Test func aRowDrawsOnceInTheAgentsColourAtItsOwnPace() async throws {
        try await withStore { _, store in
            var asked: [(id: String, cycle: JSONValue?, color: String?)] = []
            store.renderer = { id, values, _, color in
                asked.append((id, values["duration_seconds"], color))
                return EffectPreview(program: color ?? "off")
            }
            store.agent = "claude"
            let heartbeat = try #require(store.catalog?.effect("heartbeat"))
            let comet = try #require(store.catalog?.effect("comet"))
            #expect(await store.rowProgram(for: heartbeat) == "#D97757")
            #expect(await store.rowProgram(for: heartbeat) == "#D97757")
            #expect(await store.rowProgram(for: comet) == "#D97757")
            #expect(asked.map(\.id) == ["heartbeat", "comet"], "a row scrolled back into view asks nothing")
            #expect(asked.map(\.cycle) == [3, 2.2])
            store.agent = "codex"
            #expect(await store.rowProgram(for: comet) == "#2E93FF")
            // The service cannot draw it: the catalog's own light stands in.
            store.renderer = { _, _, _, _ in throw CoreReplyError(code: "internal") }
            #expect(await store.rowProgram(for: heartbeat) == "#00E5FF")
        }
    }

    // MARK: Fixture

    private func play(_ plan: StudioLightPlan, _ store: EffectStudioStore) async {
        store.lightsStudio.requestPlan = { plan }
        await store.lightsStudio.refreshPlan()
        store.settleAgent()
    }

    private func choose(_ motion: String, _ values: [String: JSONValue], generation: Int, _ store: EffectStudioStore) {
        let document = SettingsDocument(Self.settings)
            .replacing("colors.provider_animation.claude", with: .string(motion))
            .replacing("colors.provider_animation_parameters.claude", with: .object(values))
        store.core.apply(.settings(CoreSettings(generation: generation, document: document.root)))
    }

    private func withStore(_ body: (CoreCommandReplyFixture, EffectStudioStore) async throws -> Void) async throws {
        let fixture = try CoreCommandReplyFixture()
        let suite = ScratchDefaults.suiteName("studio-agent-light")
        defer { ScratchDefaults.remove(suite) }
        let store = EffectStudioStore(core: fixture.core, defaults: ScratchDefaults.open(suite))
        store.scenePackLoader = { [] }
        store.renderer = { _, _, _, _ in EffectPreview(program: "#0088FF") }
        do {
            try await fixture.start()
            fixture.core.apply(.settings(CoreSettings(generation: 1, document: Self.settings)))
            let load = try #require(store.reload())
            try await fixture.pending(2)
            for name in ["list_effects", "list_assignments"] {
                let pending = try await fixture.core.send("fixture_pending")
                let requests = try #require(pending.result?["requests"]?.arrayValue)
                let index = try #require(requests.firstIndex { $0["name"]?.stringValue == name })
                try await fixture.release(index: index, result: name == "list_effects" ? object(Self.catalog) : object(EffectAssignmentDocument()))
            }
            await load.value
            try await body(fixture, store)
            store.windowDidClose()
            await fixture.stop()
        } catch { store.windowDidClose(); await fixture.stop(); throw error }
    }

    private func object<T: Encodable>(_ value: T) throws -> [String: JSONValue] {
        try #require(JSONDecoder().decode(JSONValue.self, from: JSONEncoder().encode(value)).objectValue)
    }
}
