import Foundation
import Observation
import Testing
@testable import JRBarCore
@testable import JRBarApp

/// The settings document observed path by path: an edit or a push wakes
/// the rows that read what changed, and nothing else — and the overlay's
/// rules (pending, echo, a clamped reply, the consent-gated write) still
/// hold on top of it.
@MainActor
@Suite("Settings store paths")
struct SettingsStorePathTests {
    /// Counts one observation's fires; the onChange closure is Sendable.
    final class Fired: @unchecked Sendable {
        var count = 0
    }

    static func document(brightness: Double = 0.8, dim: Bool = true, gap: JSONValue = .null) -> JSONValue {
        .object([
            "global_brightness_scale": .number(brightness),
            "idle_dim_enabled": .bool(dim),
            "screen_bar_gap_width": gap,
            "colors": .object([
                "blend_mode": .string("color_blend"),
                "agent_colors": .object(["claude": .string("#D97757")]),
            ]),
            "devices": .array([
                .object(["id": .string("sidepulse:pro:A1"), "name": .string("Desk strip"), "brightness": .number(200)]),
            ]),
        ])
    }

    static func store(_ document: JSONValue = document(), generation: Int = 1) -> (CoreModel, SettingsStore) {
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "jrbar-path-tests.sock")
        core.apply(.settings(CoreSettings(generation: generation, schema: CoreProtocol.knownSettingsSchema, document: document)))
        return (core, SettingsStore(core: core))
    }

    /// Runs `read` under observation and returns the counter its change bumps.
    static func watch(_ read: () -> Void) -> Fired {
        let fired = Fired()
        withObservationTracking(read) { fired.count += 1 }
        return fired
    }

    @Test("the settings revision moves with the monitor's document, not its generation or a local edit")
    func revisionFollowsContent() {
        let (core, store) = Self.store()
        let revision = store.settingsRevision
        core.apply(.settings(CoreSettings(generation: 5, schema: CoreProtocol.knownSettingsSchema, document: Self.document())))
        store.set("global_brightness_scale", .number(0.2), throttled: true)
        store.syncMirrors()
        #expect(store.settingsRevision == revision)
        let watched = Self.watch { _ = store.settingsRevision }
        core.apply(.settings(CoreSettings(generation: 6, schema: CoreProtocol.knownSettingsSchema,
                                          document: Self.document(dim: false))))
        store.syncMirrors()
        #expect(store.settingsRevision == revision + 1)
        #expect(watched.count == 1)
        withExtendedLifetime(core) {}
    }

    @Test("with the window closed a push leaves the facts alone until something reads them")
    func closedWindowSkipsFacts() {
        let (core, store) = Self.store()
        let live = Self.watch { _ = store.isLive }
        store.settingsWindowDidClose()
        core.handle(.connected)
        core.apply(.state(CoreState()))
        store.syncMirrors()
        #expect(live.count == 0, "no mirror is written for a closed window")
        #expect(store.isLive, "a read is current all the same")
        let again = Self.watch { _ = store.isLive }
        store.syncMirrors()
        #expect(again.count == 1, "once read, the facts follow the pushes again")
        withExtendedLifetime(core) {}
    }

    @Test("a read in the moment after a push does not observe the core through the store")
    func staleReadStaysNarrow() {
        let (core, store) = Self.store()
        // A push lands; before the store's sync, a row reads its path and
        // a couple of facts, as a body evaluated in that moment would.
        core.apply(.settings(CoreSettings(generation: 2, schema: CoreProtocol.knownSettingsSchema,
                                          document: Self.document(brightness: 0.6))))
        let fired = Self.watch {
            _ = store.values.double("global_brightness_scale")
            _ = store.isLive
            _ = store.hookStatus("claude")
        }
        #expect(store.values.double("global_brightness_scale") == 0.6, "the read was current")
        // Pushes that change nothing the row reads must not wake it.
        core.apply(.settings(CoreSettings(generation: 3, schema: CoreProtocol.knownSettingsSchema,
                                          document: Self.document(brightness: 0.6, dim: false))))
        core.handle(.connected)
        #expect(fired.count == 0, "the row observes its cell, not core.settings or the connection")
        withExtendedLifetime(core) {}
    }

    @Test("provided follows the monitor's document, never the overlay")
    func providedIgnoresOverlay() {
        let (core, store) = Self.store()
        #expect(store.isProvided("global_brightness_scale"))
        #expect(store.isProvided("screen_bar_gap_width"), "JSON null counts as provided")
        #expect(!store.isProvided("rainstick_idle_enabled"))
        store.set("rainstick_idle_enabled", .bool(true), throttled: true)
        #expect(!store.isProvided("rainstick_idle_enabled"))
        #expect(store.values.bool("rainstick_idle_enabled") == true, "the overlay still shows the edit")
        withExtendedLifetime(core) {}
    }

    @Test("cached state cannot make a new connection ready")
    func cachedStateDoesNotProveReadiness() {
        let (core, store) = Self.store()
        core.apply(.state(CoreState()))
        core.handle(.connected)
        #expect(core.state != nil)
        #expect(!core.isLive)
        #expect(!store.isLive)
        #expect(!CoreReading.now(core).live)

        core.apply(.state(CoreState()))
        #expect(core.isLive)
        #expect(store.isLive, "reads stay current before the observation is rearmed")
        store.syncMirrors()
        #expect(store.isLive)
        core.handle(.connected)
        #expect(!store.isLive)
        #expect(!CoreReading.now(core).live)
    }

    @Test("a rejected frame changes readiness without replacing the cached state")
    func rejectionInvalidatesReadiness() {
        let (core, store) = Self.store()
        core.handle(.connected)
        core.apply(.state(CoreState()))
        #expect(store.isLive)
        store.syncMirrors()
        let live = Self.watch { _ = store.isLive }

        core.handle(.stateRejected("missing generation"))
        #expect(core.state != nil)
        #expect(core.connection.isConnected)
        #expect(!store.isLive, "the read is current before the mirror sync")
        #expect(live.count == 0, "the row observes the store mirror")
        store.syncMirrors()
        #expect(live.count == 1)

        core.apply(.state(CoreState()))
        #expect(store.isLive)
        store.syncMirrors()
        let incompatible = Self.watch { _ = store.isLive }
        core.apply(.unknown(type: "state", version: CoreProtocol.version + 1))
        #expect(!store.isLive)
        store.syncMirrors()
        #expect(incompatible.count == 1)
    }

    @Test("pending shows the edit until the echo carries it, then drops without a change")
    func pendingThenEcho() {
        let (core, store) = Self.store()
        store.set("global_brightness_scale", .number(0.4), throttled: true)
        #expect(store.document.double("global_brightness_scale") == 0.4)
        core.apply(.settings(CoreSettings(generation: 2, schema: CoreProtocol.knownSettingsSchema,
                                          document: Self.document(brightness: 0.4))))
        store.syncMirrors()
        let brightness = Self.watch { _ = store.values.double("global_brightness_scale") }
        store.settlePending("global_brightness_scale", value: .number(0.4), echoed: .number(0.4))
        #expect(brightness.count == 0, "dropping an overlay the document already carries changes nothing")
        #expect(store.values.double("global_brightness_scale") == 0.4)
        withExtendedLifetime(core) {}
    }

    @Test("a clamped reply drops the overlay at once and says what the monitor kept")
    func clampedReplyDrops() {
        let (core, store) = Self.store()
        store.set("global_brightness_scale", .number(1.4), throttled: true)
        let brightness = Self.watch { _ = store.values.double("global_brightness_scale") }
        store.settlePending("global_brightness_scale", value: .number(1.4), echoed: .number(1.0))
        #expect(brightness.count == 1)
        #expect(store.values.double("global_brightness_scale") == 0.8, "back to the document until its push lands")
        #expect(store.lastError?.contains("kept 1") == true)
        withExtendedLifetime(core) {}
    }

    @Test("the consent-gated plan-limits switch shows on at once, on its own path")
    func planLimitsOverlay() {
        let (core, store) = Self.store()
        let limits = Self.watch { _ = store.values.bool("claude_plan_limits_enabled") }
        let brightness = Self.watch { _ = store.values.double("global_brightness_scale") }
        store.setClaudePlanLimits(true)
        #expect(store.values.bool("claude_plan_limits_enabled") == true)
        #expect(limits.count == 1)
        #expect(brightness.count == 0)
        withExtendedLifetime(core) {}
    }

    @Test("a binding reads its own cell")
    func bindingReadsItsCell() {
        let (core, store) = Self.store()
        let dimBinding = store.bool("idle_dim_enabled")
        let dim = Self.watch { _ = dimBinding.wrappedValue }
        store.set("global_brightness_scale", .number(0.3), throttled: true)
        #expect(dim.count == 0)
        dimBinding.wrappedValue = false
        #expect(dim.count == 1)
        #expect(store.values.bool("idle_dim_enabled") == false)
        withExtendedLifetime(core) {}
    }

    @Test("state pushes that move only a write time wake no device row")
    func stateFactsIgnoreWriteTimes() throws {
        let (core, store) = Self.store()
        core.handle(.connected)
        func state(_ generation: Int, lastWrite: Double, connected: Bool = true) throws -> CoreMessage {
            let doc: [String: Any] = [
                "t": "state", "v": 1, "generation": generation, "now": 1_790_000_000.0 + Double(generation),
                "devices": [["id": "sidepulse:pro:A1", "kind": "pro", "connected": connected, "last_write": lastWrite]],
            ]
            let data = try JSONSerialization.data(withJSONObject: doc)
            return try CoreCodec.decode(line: String(decoding: data, as: UTF8.self))
        }
        core.apply(try state(1, lastWrite: 1_790_000_000))
        // An open window reads the facts; the reads mark them in use and
        // the sync then carries what they returned to the mirrors.
        _ = store.deviceFacts("sidepulse:pro:A1")
        _ = store.isLive
        store.syncMirrors()
        let facts = Self.watch { _ = store.deviceFacts("sidepulse:pro:A1") }
        let live = Self.watch { _ = store.isLive }
        core.apply(try state(2, lastWrite: 1_790_000_005))
        store.syncMirrors()
        #expect(facts.count == 0)
        #expect(live.count == 0)
        #expect(store.deviceLastWrite("sidepulse:pro:A1") == 1_790_000_005, "the Right now line still reads the newest write")
        core.apply(try state(3, lastWrite: 1_790_000_006, connected: false))
        #expect(store.deviceFacts("sidepulse:pro:A1")?.isPresent == false, "a read right after the push is current")
        store.syncMirrors()
        #expect(facts.count == 1)
        withExtendedLifetime(core) {}
    }

    @Test("heavy runs start folded, and a search hit unfolds the one holding its row")
    func revealUnfoldsItsFold() {
        let (core, store) = Self.store()
        #expect(store.openFolds.isEmpty)
        store.reveal(SettingsSearchEntry(.devices, "Creator Micro", "Session keys"))
        #expect(store.isFoldOpen(SettingsFold.creatorMicro))
        store.reveal(SettingsSearchEntry(.devices, "Stream Deck", "Status link"))
        #expect(store.isFoldOpen(SettingsFold.streamDeck))
        let colours = SettingsSearch.search("provider colours", in: SettingsSearch.rows).first
        #expect(colours?.chapter == .lighting)
        if let colours { store.reveal(colours) }
        #expect(store.isFoldOpen(SettingsFold.providerColours))
        let action = SettingsSearch.shortcutRows.first { $0.group == "Actions" }
        if let action { store.reveal(action) }
        #expect(store.isFoldOpen(SettingsFold.shortcutActions))
        let chip = SettingsSearch.shortcutRows.first { $0.group == "Quick toggles" }
        if let chip { store.reveal(chip) }
        #expect(store.isFoldOpen(SettingsFold.quickToggles))
        let open = store.openFolds
        store.reveal(SettingsSearchEntry(.general, "Power", "Lid closed"))
        #expect(store.openFolds == open, "a row outside every fold opens none")
        store.setFold(SettingsFold.creatorMicro, open: false)
        #expect(!store.isFoldOpen(SettingsFold.creatorMicro), "folding by hand is the person's")
        withExtendedLifetime(core) {}
    }

    @Test("hardware search stays in Devices and animation search opens Studio")
    func screenBarSharedControlsHaveTheirOwnSearchDestination() throws {
        let (_, store) = Self.store(.object(["devices": .array([
            .object(["id": .string("sidepulse:pro:A1"), "name": .string("SidePulse Pro")]),
            .object(["id": .string("virtual:status-bar"), "name": .string("Screen Bar")]),
            .object(["id": .string("dot"), "name": .string("SidePulse Dot")]),
        ])]))
        var studioOpens = 0
        store.onOpenEffects = { studioOpens += 1 }
        for title in ["Adjust brightness", "Auto-brightness", "Colour calibration"] {
            let hit = try #require(SettingsSearch.rows.first { $0.group == "Screen Bar" && $0.title == title })
            store.openFolds.removeAll()
            store.reveal(hit)
            #expect(store.page == .devices)
            #expect(store.sheet == .advanced && store.advancedGroups == [.screenBar])
            #expect(store.searchHit?.group == "Screen Bar")
        }
        store.openFolds.removeAll()
        let hardware = try #require(SettingsSearch.rows.first { $0.group == "Devices" && $0.title == "Adjust brightness" })
        store.reveal(hardware)
        #expect(store.sheet == .advanced && store.advancedGroups == [.hardware])
        for title in ["Display", "Pin to", "Asks only", "Mix"] {
            let lighting = try #require(SettingsSearch.rows.first { $0.group == "Screen Bar" && $0.title == title })
            #expect(lighting.chapter == .lighting)
            store.reveal(lighting)
        }
        #expect(studioOpens == 4)
        for title in ["Mirror hardware strip", "Phase nudge", "Minimum glow", "Hold still on camera"] {
            let row = try #require(SettingsSearch.rows.first { $0.group == "Screen Bar" && $0.title == title })
            #expect(row.chapter == .lighting)
            store.reveal(row)
        }
        let dotLook = try #require(SettingsSearch.rows.first { $0.group == "Pro & Dot" && $0.title == "Look" })
        #expect(dotLook.chapter == .lighting)
        store.reveal(dotLook)
        #expect(studioOpens == 9)
        let advanced = try #require(SettingsSearch.rows.first { $0.group == "Screen Bar" && $0.title == "Gap width" })
        store.openFolds.removeAll()
        store.reveal(advanced)
        #expect(store.openFolds == [SettingsFold.screenBarAdvanced])
    }

    @Test("a hit on a row inside a nested Advanced or Clock disclosure unfolds it")
    func nestedDisclosuresOpenForTheirHits() {
        let (core, store) = Self.store()
        let cases: [(String, String)] = [
            ("Gap width", SettingsFold.screenBarAdvanced),
            ("Mark width", SettingsFold.screenBarAdvanced),
            ("Keep in step", SettingsFold.dotClock),
            ("Sync tolerance", SettingsFold.dotClock),
        ]
        for (title, fold) in cases {
            let row = SettingsSearch.rows.first { $0.title == title }
            #expect(row != nil, "\(title) is still listed")
            guard let row else { continue }
            store.setFold(fold, open: false)
            store.reveal(row)
            #expect(store.isFoldOpen(fold), "\(title) sits behind a disclosure the hit must open")
        }
        let update = SettingsSearch.rows.first { $0.title == "Update channel" }
        if let update { store.reveal(update) }
        #expect(store.page == .general && store.sheet == nil)
        withExtendedLifetime(core) {}
    }

    @Test("every row inside a nested disclosure is one the search list still has")
    func nestedRowsAreListed() {
        for nested in SettingsFold.nested {
            for title in nested.titles {
                #expect(SettingsSearch.rows.contains { $0.chapter == nested.chapter && $0.group == nested.group && $0.title == title },
                        "\(title) is mapped to a fold but not listed")
            }
        }
    }

    @Test("every listed row on a folded run names a fold to open")
    func everyFoldedGroupMapsToAFold() {
        let (core, store) = Self.store()
        let folded: Set<String> = ["Creator Micro", "Stream Deck"]
        for row in SettingsSearch.rows where row.chapter == .devices && folded.contains(row.group) {
            #expect(!store.folds(holding: row).isEmpty, "\(row.title) sits in a fold the search cannot open")
        }
        withExtendedLifetime(core) {}
    }

    @Test("search lists its hits when the typing pauses, the first letter at once")
    func searchSettlesOffTheBody() {
        let (core, store) = Self.store()
        store.searchQuery = "l"
        #expect(!store.searchHits.isEmpty, "the first letter lists at once")
        let first = store.searchHits
        store.searchQuery = "lid clo"
        #expect(store.searchHits == first, "later letters wait for the pause")
        store.settleSearch()
        #expect(store.searchHits.first?.title == "With the lid closed")
        store.searchQuery = ""
        #expect(store.searchHits.isEmpty, "clearing the field clears the list at once")
        withExtendedLifetime(core) {}
    }
}
