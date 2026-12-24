import AppKit
import CoreGraphics
import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

/// The Studio store's pure decisions: how the library groups,
/// filters and orders effects; the Reduce Motion substitution the
/// preview plays; and the math that keeps every LED of a wide device on
/// screen.
@MainActor
@Suite(.hangGuard) struct EffectStudioLibraryTests {
    static func makeEffect(_ id: String, label: String? = nil, meaning: String = "general", energy: EffectEnergy = .low,
                           pack: String? = nil, fallback: String? = nil,
                           parameters: [EffectParameter] = [],
                           program: String? = nil, ledCount: Int = 8, catalog: String = "provider_animation") -> EffectDefinition {
        EffectDefinition(id: id, label: label ?? id, meaning: meaning, parameters: parameters, energy: energy,
                         reduceMotionFallback: fallback, catalog: catalog, pack: pack,
                         preview: program.map { EffectPreview(program: $0, ledCount: ledCount) })
    }

    // MARK: Grouping and order

    @Test func effectsSortAlphabeticallyWithinAGroup() {
        let catalog = EffectCatalog(effects: [
            Self.makeEffect("b", label: "Beta", meaning: "steady color"),
            Self.makeEffect("a", label: "Alpha", meaning: "steady color"),
        ])
        let groups = EffectStudioStore.libraryGroups(from: catalog, matching: "", filter: .all) { _ in false }
        #expect(groups.count == 1)
        #expect(groups[0].effects.map(\.id) == ["a", "b"])
    }

    @Test func groupsRunCalmToBrightAndEmptyOnesDropOut() {
        let catalog = EffectCatalog(effects: [
            Self.makeEffect("x", energy: .high),
            Self.makeEffect("y"),
            Self.makeEffect("z", energy: .high),
        ])
        let none = EffectStudioStore.libraryGroups(from: catalog, matching: "", filter: .inUse) { _ in false }
        #expect(none.isEmpty)
        let used = EffectStudioStore.libraryGroups(from: catalog, matching: "", filter: .inUse) { $0.id == "z" }
        #expect(used.map(\.title) == ["Bright"])
        #expect(used[0].effects.map(\.id) == ["z"])
        let all = EffectStudioStore.libraryGroups(from: catalog, matching: "", filter: .all) { _ in false }
        #expect(all.map(\.title) == ["Calm", "Bright"])
    }

    @Test func lightsThatOnlyPlayOnAnEventComeLastUnderTheirOwnHeading() {
        let catalog = EffectCatalog(effects: [
            Self.makeEffect("flash", label: "A flash", energy: .high, catalog: "ambient"),
            Self.makeEffect("breathe", label: "Breathe"),
            Self.makeEffect("bell", label: "Bell", catalog: "ambient"),
        ])
        let groups = EffectStudioStore.libraryGroups(from: catalog, matching: "", filter: .all) { _ in false }
        #expect(groups.map(\.title) == ["Calm", "For finishes and notices"])
        #expect(groups.last?.effects.map(\.id) == ["flash", "bell"])
    }

    @Test func arrowKeysFollowTheCardsAsTheySit() {
        let rows = EffectGallery.rows([["a", "b", "c", "d"], ["e", "f"]], columns: 3)
        #expect(rows == [["a", "b", "c"], ["d"], ["e", "f"]])
        #expect(EffectGallery.step(.right, from: "c", in: rows) == "d")
        #expect(EffectGallery.step(.left, from: "e", in: rows) == "d")
        #expect(EffectGallery.step(.down, from: "c", in: rows) == "d", "a shorter row gives its last card")
        #expect(EffectGallery.step(.up, from: "f", in: rows) == "d")
        #expect(EffectGallery.step(.up, from: "a", in: rows) == nil)
        #expect(EffectGallery.step(.right, from: "f", in: rows) == nil)
        #expect(EffectGallery.step(.down, from: nil, in: rows) == "a")
        #expect(EffectGallery.step(.down, from: nil, in: []) == nil)
        #expect(EffectGallery.columns(width: 0) == 1)
    }

    @Test func anAgentsLightOffersNoControlThatDoesNothing() {
        let parameters = ["pass_mode", "repeat", "color", "glow"].map {
            EffectParameter(name: $0, type: .number, defaultValue: 1, minimum: 0, maximum: 2)
        }
        let light = Self.makeEffect("light", parameters: parameters)
        let event = Self.makeEffect("event", parameters: parameters, catalog: "ambient")
        #expect(EffectInspectorPane.adjustable(light).map(\.name) == ["glow"])
        #expect(EffectInspectorPane.adjustable(event).count == 4)
    }

    @Test func everyPageIsInTheSidebarOnce() {
        let listed = EffectStudioStore.Mode.sections.flatMap(\.pages)
        #expect(listed.count == EffectStudioStore.Mode.allCases.count)
        #expect(Set(listed) == Set(EffectStudioStore.Mode.allCases))
    }

    @Test func packFilterKeepsOnlyPackInstalledEffects() {
        let catalog = EffectCatalog(effects: [
            Self.makeEffect("builtin", meaning: "steady color"),
            Self.makeEffect("pack:p1:extra", meaning: "steady color", pack: "p1"),
        ])
        let groups = EffectStudioStore.libraryGroups(from: catalog, matching: "", filter: .packs) { _ in false }
        #expect(groups.flatMap(\.effects).map(\.id) == ["pack:p1:extra"])
    }

    @Test func searchNarrowsBeforeGrouping() {
        let catalog = EffectCatalog(effects: [
            Self.makeEffect("rain", label: "Rain", meaning: "weather"),
            Self.makeEffect("shine", label: "Shine", meaning: "weather"),
        ])
        let groups = EffectStudioStore.libraryGroups(from: catalog, matching: "rain", filter: .all) { _ in false }
        #expect(groups.flatMap(\.effects).map(\.id) == ["rain"])
    }

    @Test func orderFallsBackToTheIDForTies() {
        let a = Self.makeEffect("x.b", label: "Same")
        let b = Self.makeEffect("x.a", label: "Same")
        #expect(EffectStudioStore.libraryOrder(b, a))
        #expect(!EffectStudioStore.libraryOrder(a, b))
    }

    // MARK: Reduce Motion substitution

    @Test func displayedEffectSubstitutesTheFallbackOnlyUnderReduceMotion() {
        let target = Self.makeEffect("calm", program: "#112233")
        let effect = Self.makeEffect("busy", fallback: "calm", program: "#FF0000 100ms none\nrepeat")
        let catalog = EffectCatalog(effects: [target, effect])
        #expect(EffectStudioStore.displayedEffect(for: effect, catalog: catalog, reduceMotion: true).id == "calm")
        #expect(EffectStudioStore.displayedEffect(for: effect, catalog: catalog, reduceMotion: false).id == "busy")
    }

    @Test func displayedEffectKeepsTheEffectWhenTheFallbackIsMissingOrItself() {
        let lone = Self.makeEffect("busy", fallback: "gone")
        let catalog = EffectCatalog(effects: [lone])
        #expect(EffectStudioStore.displayedEffect(for: lone, catalog: catalog, reduceMotion: true).id == "busy")
        let selfFallback = Self.makeEffect("loop", fallback: "loop")
        let catalog2 = EffectCatalog(effects: [selfFallback])
        #expect(EffectStudioStore.displayedEffect(for: selfFallback, catalog: catalog2, reduceMotion: true).id == "loop")
    }

    // MARK: Strip fit math

    @Test func dotMetricsKeepsTheAskedSizesWhenTheRowFits() {
        let metrics = LEDStripPreview.dotMetrics(ledCount: 8, width: 336, dotSize: 20, spacing: 14, padded: true)
        #expect(metrics.dotSize == 20)
        #expect(metrics.spacing == 14)
    }

    @Test func dotMetricsShrinksInProportionWhenTheRowOverflows() {
        let metrics = LEDStripPreview.dotMetrics(ledCount: 8, width: 100, dotSize: 20, spacing: 14, padded: true)
        #expect(metrics.dotSize < 20)
        // The fitted row (dots + gaps + the card's padding) lands on the width.
        let n = CGFloat(8)
        let width = n * metrics.dotSize + (n - 1) * metrics.spacing + 1.8 * metrics.dotSize
        #expect(abs(width - 100) < 0.01)
    }

    @Test func dotMetricsNeverDropsBelowAReadableFloor() {
        let metrics = LEDStripPreview.dotMetrics(ledCount: 200, width: 54, dotSize: 5, spacing: 2, padded: false)
        #expect(metrics.dotSize >= 2)
        #expect(metrics.spacing >= 1)
    }
}

/// The store against a dead socket: parameter edits, the selection the
/// sheet writes, and the preview fallbacks never touch the wire.
@MainActor
@Suite(.hangGuard) struct EffectStudioStoreTests {
    static func makeStore() -> EffectStudioStore {
        EffectStudioStore(core: CoreModel(socketPath: "/nonexistent.sock"))
    }

    @Test func editsNormaliseIntoValuesAndResetClearsThem() {
        let store = Self.makeStore()
        let parameter = EffectParameter(name: "speed", type: .number, defaultValue: .number(1), minimum: 0, maximum: 2)
        let effect = EffectStudioLibraryTests.makeEffect("e", parameters: [parameter])
        #expect(!store.hasEdits(effect))
        store.setValue(.number(1.5), for: parameter, of: effect)
        #expect(store.values(for: effect)["speed"] == .number(1.5))
        #expect(store.hasEdits(effect))
        // Out-of-range writes clamp through the parameter's own rules.
        store.setValue(.number(9), for: parameter, of: effect)
        #expect(store.values(for: effect)["speed"] == .number(2))
        store.resetParameters(effect)
        #expect(!store.hasEdits(effect))
        #expect(store.values(for: effect)["speed"] == .number(1))
    }

    @Test func beginAssigningSelectsTheEffectAndHydratesDefaults() {
        let store = Self.makeStore()
        let parameter = EffectParameter(name: "speed", type: .number, defaultValue: .number(1), minimum: 0, maximum: 2)
        let effect = EffectStudioLibraryTests.makeEffect("e", parameters: [parameter])
        store.beginAssigning(effect, scope: .semantic, target: "completion")
        #expect(store.selectedID == "e")
        #expect(store.assigning)
        #expect(store.draftScope == .semantic)
        #expect(store.draftTarget == "completion")
        // No stored assignment: the draft is the catalog defaults.
        #expect(store.draftParameters["speed"] == .number(1))
        store.windowDidClose()
        #expect(!store.assigning)
    }

    @Test func previewFallsBackToTheCatalogProgramWithoutARender() {
        let store = Self.makeStore()
        let effect = EffectStudioLibraryTests.makeEffect("e", program: "#FF0000", ledCount: 8)
        #expect(store.previewProgram(for: effect) == "#FF0000")
        // No hardware: the count is the effect's authored preview count.
        #expect(store.previewLedCount(for: effect) == 8)
        let bare = EffectStudioLibraryTests.makeEffect("bare")
        #expect(store.previewProgram(for: bare) == "off")
        #expect(store.previewLedCount(for: bare) == 8)
    }

    @Test func theClockRunsOnlyWhileSomeOfTheOpenWindowShows() {
        let store = Self.makeStore()
        #expect(!store.clockRunning)
        store.windowDidOpen()
        #expect(store.clockRunning)
        store.covered = true
        #expect(!store.clockRunning, "a covered studio stops its clock")
        store.covered = false
        #expect(store.clockRunning)
        store.windowDidClose()
        #expect(!store.clockRunning)
        // Uncovered while closed: still nothing to tick for.
        store.covered = true
        store.covered = false
        #expect(!store.clockRunning)
    }

    @Test func anOffscreenWindowCountsAsCovered() {
        let store = Self.makeStore()
        let controller = EffectStudioWindowController(store: store)
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 400, height: 300),
                              styleMask: [.titled], backing: .buffered, defer: false)
        controller.noteOcclusion(of: window)
        #expect(store.covered, "a window that was never ordered in shows nothing")
    }
}

/// Knobs that re-render: a slider change asks the daemon for a new
/// program and the preview shows it, and a provider's draft previews in
/// that provider's own colour. The daemon is stood in for by a renderer
/// that draws the values it is given, so the store's plumbing is what is
/// under test (`tests/test_effect_parameters_live.py` holds the daemon to
/// the knobs themselves).
@MainActor
@Suite(.hangGuard) struct EffectStudioRenderTests {
    static func comet() -> EffectDefinition {
        let head = EffectParameter(name: "head_width", type: .integer, defaultValue: .number(1), minimum: 1, maximum: 4)
        return EffectStudioLibraryTests.makeEffect("comet", parameters: [head],
                                                   program: "roll-right 1320ms linear\nrepeat", ledCount: 8)
    }

    @Test func aSliderChangeRerendersToADifferentProgram() async {
        let store = EffectStudioStoreTests.makeStore()
        var asked: [(String, [String: JSONValue], String?)] = []
        store.renderer = { id, values, leds, color in
            asked.append((id, values, color))
            let width = values["head_width"]?.doubleValue ?? 0
            return EffectPreview(program: "head \(Int(width)) on \(leds)\nrepeat", ledCount: leds)
        }
        let effect = Self.comet()
        let head = effect.parameters[0]
        store.setValue(.number(3), for: head, of: effect)
        await store.renderTask?.value
        #expect(store.previewProgram(for: effect) == "head 3 on 8\nrepeat")
        #expect(asked.last?.0 == "comet")
        #expect(asked.last?.1["head_width"] == .number(3))
        #expect(asked.last?.2 == store.agentColor(store.lightAgent), "the inspector previews in the agent's colour")
        store.setValue(.number(1), for: head, of: effect)
        #expect(store.previewProgram(for: effect) == "head 3 on 8\nrepeat", "the last light holds until the next is drawn")
        await store.renderTask?.value
        #expect(store.previewProgram(for: effect) == "head 1 on 8\nrepeat")
        // A value already drawn is not asked for again.
        let count = asked.count
        store.setValue(.number(3), for: head, of: effect)
        await store.renderTask?.value
        #expect(store.previewProgram(for: effect) == "head 3 on 8\nrepeat")
        #expect(asked.count == count)
    }

    @Test func aProviderDraftPreviewsInTheProvidersColour() async {
        let store = EffectStudioStoreTests.makeStore()
        var colors: [String?] = []
        store.renderer = { _, _, leds, color in
            colors.append(color)
            return EffectPreview(program: "\(color ?? "cyan") 1s pulse\nrepeat", ledCount: leds)
        }
        let effect = Self.comet()
        store.beginAssigning(effect, scope: .provider, target: "opencode")
        await store.renderTask?.value
        #expect(store.draftPreviewProgram(for: effect).hasPrefix("#AF52DE"))
        #expect(store.draftColor == "#AF52DE")
        #expect(colors.contains("#AF52DE"))
        store.draftScope = .semantic
        #expect(store.draftColor == nil)
        store.windowDidClose()
    }
}

/// What the Assign sheet opens on for a provider: what that provider
/// already plays, and always as a loop.
@MainActor
@Suite(.hangGuard) struct EffectStudioProviderDraftTests {
    static func breathe() -> EffectDefinition {
        let duration = EffectParameter(name: "duration_seconds", type: .number, defaultValue: .number(2.2),
                                       minimum: 0.5, maximum: 10)
        return EffectStudioLibraryTests.makeEffect("breathe", parameters: [duration])
    }

    static func comet(passing pass: String = "continuous") -> EffectDefinition {
        let mode = EffectParameter(name: "pass_mode", type: .choice, defaultValue: .string(pass),
                                   choices: ["continuous", "once", "twice"])
        return EffectStudioLibraryTests.makeEffect("comet", parameters: [mode])
    }

    @Test func aProviderWithoutAnAssignmentOpensOnWhatItPlays() {
        let settings: JSONValue = .object(["colors": .object([
            "provider_animation": .object(["claude": .string("breathe")]),
            "provider_animation_parameters": .object(["claude": .object(["duration_seconds": .number(5.5)])]),
        ])])
        let live = EffectStudioStore.liveValues(for: Self.breathe(), provider: "claude", settings: settings)
        #expect(live?["duration_seconds"] == .number(5.5))
        // Another motion, another provider, or no document: nothing to seed.
        #expect(EffectStudioStore.liveValues(for: Self.comet(), provider: "claude", settings: settings) == nil)
        #expect(EffectStudioStore.liveValues(for: Self.breathe(), provider: "codex", settings: settings) == nil)
        #expect(EffectStudioStore.liveValues(for: Self.breathe(), provider: "claude", settings: nil) == nil)
    }

    @Test func assigningKeepsExplicitInspectorValuesAcrossProviderTargets() async throws {
        let (core, process) = try await WindowsRenderProofTests.mock(startAt: 0)
        defer { process.terminate(); core.stop() }
        try await core.setAssignment(EffectAssignment(effectID: "comet", scope: .provider, targetID: "claude",
                                                       parameters: ["duration_seconds": .number(5), "head_width": .number(2)]))
        let store = EffectStudioStore(core: core)
        store.windowDidOpen()
        defer { store.windowDidClose() }
        try await WindowsRenderProofTests.settle { store.catalog != nil && store.assignments != nil }
        store.renderer = { _, _, leds, _ in EffectPreview(program: "off", ledCount: leds) }
        let effect = try #require(store.catalog?.effect("comet"))
        let width = try #require(effect.parameter(named: "head_width"))
        store.core.apply(.settings(CoreSettings(generation: 1, document: .object(["colors": .object([
            "provider_animation": .object(["claude": .string("comet"), "codex": .string("comet")]),
            "provider_animation_parameters": .object([
                "claude": .object(["duration_seconds": .number(5), "head_width": .number(2)]),
                "codex": .object(["duration_seconds": .number(7), "head_width": .number(4)]),
            ]),
        ])]))))
        store.setValue(.number(3), for: width, of: effect)
        store.beginAssigning(effect, scope: .provider, target: "claude")
        #expect(store.draftParameters["head_width"] == .number(3))
        #expect(store.draftParameters["duration_seconds"] == .number(5))
        store.draftTarget = "codex"
        #expect(store.draftParameters["head_width"] == .number(3))
        #expect(store.draftParameters["duration_seconds"] == .number(7))
        store.draftTarget = "opencode"
        #expect(store.draftParameters["head_width"] == .number(3))
        #expect(store.draftParameters["duration_seconds"] == .number(2.2))
    }

    @Test func explicitlyChoosingTheDefaultOverridesTheProvidersValue() {
        let store = EffectStudioStoreTests.makeStore()
        store.renderer = { _, _, leds, _ in EffectPreview(program: "off", ledCount: leds) }
        let effect = Self.breathe()
        let duration = effect.parameters[0]
        store.core.apply(.settings(CoreSettings(generation: 1, document: .object(["colors": .object([
            "provider_animation": .object(["claude": .string("breathe")]),
            "provider_animation_parameters": .object(["claude": .object(["duration_seconds": .number(5.5)])]),
        ])]))))
        store.setValue(.number(2.2), for: duration, of: effect)
        #expect(!store.hasEdits(effect))
        store.beginAssigning(effect, scope: .provider, target: "claude")
        #expect(store.draftParameters["duration_seconds"] == .number(2.2))
        store.windowDidClose()
    }

    @Test func aProviderDraftIsAlwaysALoop() {
        let once = Self.comet(passing: "once")
        let looping = EffectStudioStore.loopingDraft(once.defaultParameters, for: once)
        #expect(looping["pass_mode"] == .string("continuous"))
        let plain = Self.breathe().defaultParameters
        #expect(EffectStudioStore.loopingDraft(plain, for: Self.breathe()) == plain)

        let store = EffectStudioStoreTests.makeStore()
        store.renderer = { _, _, leds, _ in EffectPreview(program: "off", ledCount: leds) }
        store.beginAssigning(once, scope: .provider, target: "claude")
        #expect(store.draftParameters["pass_mode"] == .string("continuous"))
        // A Moment or a cue may still play one pass.
        store.beginAssigning(once, scope: .semantic, target: "completion")
        #expect(store.draftParameters["pass_mode"] == .string("once"))
        store.windowDidClose()
    }
}
