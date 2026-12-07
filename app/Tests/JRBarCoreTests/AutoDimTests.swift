import Foundation
import JRBarTestSupport
import Testing
@testable import JRBarCore

/// The `auto_dim` setting: the document mapping (paths, defaults, the
/// daemon's lenient reading), `lights.auto_dim` decoding, the readout line
/// under the Lighting controls, and the words the why popover uses.
@Suite("Auto-dim", .hangGuard)
struct AutoDimTests {
    @Test("the daemon's defaults read back from an empty document and round-trip through to_dict")
    func defaults() {
        let settings = AutoDimSettings(document: SettingsDocument())
        #expect(settings == AutoDimSettings.defaults)
        #expect(settings.mode == .off)
        #expect(settings.scheduleStartMinutes == 1320 && settings.scheduleEndMinutes == 420)
        #expect(settings.scheduleFraction == 0.3)
        #expect(settings.displayMinFraction == 0.15)
        #expect(settings.ambientMinFraction == 0.1 && settings.ambientLuxFloor == 5 && settings.ambientLuxCeiling == 400)

        let document = SettingsDocument(.object(["auto_dim": settings.document]))
        #expect(AutoDimSettings.isProvided(in: document))
        #expect(AutoDimSettings(document: document) == settings)
        #expect(document.string(AutoDimSettings.modePath) == "off")
        #expect(document.double(AutoDimSettings.scheduleStartPath) == 1320)
        #expect(document.double(AutoDimSettings.ambientLuxCeilingPath) == 400)
        for path in AutoDimSettings.allPaths {
            #expect(document.contains(path), "\(path) is written by to_dict")
        }
        #expect(!AutoDimSettings.isProvided(in: SettingsDocument()))
    }

    @Test("every catalogue path under auto_dim is one the daemon's document has")
    func catalogue() throws {
        guard case .settings(let settings) = try CoreFixtures.message("real_settings.json") else {
            Issue.record("not a settings message"); return
        }
        let document = SettingsDocument(settings.document)
        let keys = SettingsKey.keys(on: .lighting).filter { $0.path.hasPrefix("auto_dim.") }
        for key in keys {
            #expect(key.isProvided(in: document), "\(key.path) is in the daemon's document")
            #expect(AutoDimSettings.allPaths.map(\.description).contains(key.path))
        }
    }

    @Test("malformed fields fall back the way AutoDimSettings.from_dict does")
    func lenient() {
        let document = SettingsDocument(.object(["auto_dim": .object([
            "mode": .string("dusk"),
            "schedule": .object(["start_minutes": .number(-5), "end_minutes": .number(9999), "fraction": .number(0)]),
            "display": .object(["min_fraction": .string("x")]),
            "ambient": .object(["min_fraction": .number(4), "lux_floor": .number(900), "lux_ceiling": .number(10)]),
        ])]))
        let settings = AutoDimSettings(document: document)
        #expect(settings.mode == .off, "an unknown mode is off")
        #expect(settings.scheduleStartMinutes == 0 && settings.scheduleEndMinutes == 1439, "minutes clamp to the day")
        #expect(settings.scheduleFraction == AutoDimSettings.minFraction, "fractions clamp to the floor")
        #expect(settings.displayMinFraction == 0.15, "a non-number is the default")
        #expect(settings.ambientMinFraction == 1, "fractions clamp to one")
        #expect(settings.ambientLuxFloor == 5 && settings.ambientLuxCeiling == 400, "a ceiling under the floor resets both")

        let partial = SettingsDocument(.object(["auto_dim": .object(["mode": .string("schedule")])]))
        let scheduled = AutoDimSettings(document: partial)
        #expect(scheduled.mode == .schedule && scheduled.scheduleFraction == 0.3)
        #expect(scheduled.summary == "schedule \(UsageTime.clock(minutes: 1320))–\(UsageTime.clock(minutes: 420)) to 30%")
    }

    @Test("the schedule window may wrap midnight and an empty window never matches")
    func schedule() {
        var settings = AutoDimSettings.defaults
        #expect(settings.scheduleActive(nowMinutes: 23 * 60))
        #expect(settings.scheduleActive(nowMinutes: 3 * 60))
        #expect(!settings.scheduleActive(nowMinutes: 12 * 60))
        #expect(!settings.scheduleActive(nowMinutes: 7 * 60), "the end is exclusive")
        settings.scheduleStartMinutes = 9 * 60
        settings.scheduleEndMinutes = 17 * 60
        #expect(settings.scheduleActive(nowMinutes: 12 * 60) && !settings.scheduleActive(nowMinutes: 20 * 60))
        settings.scheduleEndMinutes = 9 * 60
        #expect(!settings.scheduleActive(nowMinutes: 9 * 60))
    }

    @Test("summaries for every mode")
    func summaries() {
        var settings = AutoDimSettings.defaults
        #expect(settings.summary == "off")
        settings.mode = .display
        #expect(settings.summary == "follows display, floor 15%")
        settings.mode = .ambient
        #expect(settings.summary == "ambient 5–400 lux, floor 10%")
        settings.ambientLuxFloor = 2.5
        #expect(settings.summary == "ambient 2.5–400 lux, floor 10%")
    }

    @Test("lights.auto_dim decodes from the daemon's frame and tolerates a missing or odd one")
    func decode() throws {
        guard case .lights(let lights) = try CoreFixtures.message("real_lights.json") else {
            Issue.record("not a lights message"); return
        }
        let autoDim = try #require(lights.autoDim)
        #expect(autoDim == CoreAutoDim(mode: "off", source: "off", factor: 1.0, available: true, reading: nil))
        #expect(!autoDim.isActive)
        #expect(lights.linked == true && lights.devicesLinked == true)
        #expect(lights.linkedSkewMs == 14.2)
        #expect(lights.screenBar?.whyDetail?.dimming == [])

        let bare = try CoreCodec.decode(frame: Data(#"{"t":"lights","v":1,"surfaces":{}}"#.utf8))
        guard case .lights(let plain) = bare else { Issue.record("not lights"); return }
        #expect(plain.autoDim == nil && plain.devicesLinked == nil)

        let odd = try CoreCodec.decode(frame: Data(#"{"t":"lights","v":1,"surfaces":{},"auto_dim":{"mode":"ambient","source":"display","factor":"x","available":false,"reading":0.62,"x":1}}"#.utf8))
        guard case .lights(let fallback) = odd else { Issue.record("not lights"); return }
        let result = try #require(fallback.autoDim)
        #expect(result.mode == "ambient" && result.source == "display" && !result.available)
        #expect(result.factor == nil, "a non-number factor is dropped, not fatal")
        #expect(result.reading == 0.62)

        let broken = try CoreCodec.decode(frame: Data(#"{"t":"lights","v":1,"surfaces":{},"auto_dim":"nope"}"#.utf8))
        guard case .lights(let dropped) = broken else { Issue.record("not lights"); return }
        #expect(dropped.autoDim == nil)
    }

    @Test("the readout line: what was read and the factor chosen, per mode and source")
    func readout() {
        #expect(AutoDimReadout.line(nil) == nil)
        #expect(AutoDimReadout.line(CoreAutoDim(mode: "ambient", source: "ambient", factor: 0.45, available: true, reading: 12)) == "Ambient: 12 lux → 45%")
        #expect(AutoDimReadout.line(CoreAutoDim(mode: "ambient", source: "ambient", factor: 0.1, available: true, reading: 2.5)) == "Ambient: 2.5 lux → 10%")
        #expect(AutoDimReadout.line(CoreAutoDim(mode: "ambient", source: "display", factor: 0.62, available: false, reading: 0.62)) == "Sensor unavailable, following display: 62% → 62%")
        #expect(AutoDimReadout.line(CoreAutoDim(mode: "ambient", source: "display", factor: 1.0, available: false, reading: nil)) == "Sensor unavailable, display unreadable → 100%")
        #expect(AutoDimReadout.line(CoreAutoDim(mode: "display", source: "display", factor: 1.0, available: false, reading: nil)) == "Display unreadable → 100%")
        let settings = AutoDimSettings.defaults
        #expect(AutoDimReadout.line(CoreAutoDim(mode: "schedule", source: "schedule", factor: 0.3, available: true, reading: 1390), settings: settings) == "Schedule: \(UsageTime.clock(minutes: 1390)), inside the window → 30%")
        #expect(AutoDimReadout.line(CoreAutoDim(mode: "schedule", source: "schedule", factor: 1.0, available: true, reading: 600), settings: settings) == "Schedule: \(UsageTime.clock(minutes: 600)), outside the window → 100%")
        #expect(AutoDimReadout.line(CoreAutoDim(mode: "schedule", source: "schedule", factor: 0.3, available: true, reading: 1390)) == "Schedule: \(UsageTime.clock(minutes: 1390)), inside the window → 30%", "without the settings the factor says which side")
        #expect(AutoDimReadout.line(CoreAutoDim(mode: "twilight", source: "twilight", factor: 0.5)) == "Twilight → 50%", "a future mode still reads")
    }

    @Test("the why popover says Auto-dim (mode) and lists the setting")
    func whyPopover() throws {
        #expect(AutoDimReadout.dimmingWord(CoreAutoDim(mode: "ambient", source: "display", factor: 0.6, available: false)) == "Auto-dim (ambient, following display)")

        // The real frames, with the schedule switched on and the light dimmed by it.
        guard case .lights(var lights) = try CoreFixtures.message("real_lights.json"),
              case .settings(let settings) = try CoreFixtures.message("real_settings.json"),
              case .state(let state) = try CoreFixtures.message("pad_off_state.json") else {
            Issue.record("fixtures"); return
        }
        var document = SettingsDocument(settings.document)
        let off = try #require(LightExplainer.explain(lights: lights, state: state, settings: document))
        #expect(off.details.first { $0.label == "Auto-dim" }?.value == "off")
        #expect(!off.details.contains { $0.label == "Dimming" })

        document = document.replacing(AutoDimSettings.modePath, with: .string("schedule"))
        lights.autoDim = CoreAutoDim(mode: "schedule", source: "schedule", factor: 0.3, available: true, reading: 1390)
        var surface = try #require(lights.surfaces["screen_bar"])
        surface.whyDetail = CoreWhyDetail(session: surface.whyDetail?.session, label: surface.whyDetail?.label, provider: surface.whyDetail?.provider,
                                          secondsInState: 12.8, brightnessFactor: 0.3, dimming: ["auto_dim"])
        lights.surfaces["screen_bar"] = surface
        let dimmed = try #require(LightExplainer.explain(lights: lights, state: state, settings: document))
        #expect(dimmed.details.first { $0.label == "Dimming" }?.value == "Auto-dim (schedule) · 30%")
        #expect(dimmed.details.first { $0.label == "Auto-dim" }?.value == "schedule \(UsageTime.clock(minutes: 1320))–\(UsageTime.clock(minutes: 420)) to 30% · Schedule: \(UsageTime.clock(minutes: 1390)), inside the window → 30%")
        #expect(dimmed.headline.hasPrefix("Cyan chase: Claude jr-bar-67 is working") || dimmed.headline.contains("is working"), "the headline is the working one: \(dimmed.headline)")

        // Every other word keeps the plain spelling.
        surface.whyDetail = CoreWhyDetail(session: nil, label: nil, provider: nil, secondsInState: 1, brightnessFactor: 0.06, dimming: ["idle_dim", "quiet", "sleep", "auto_dim"])
        lights.surfaces["screen_bar"] = surface
        let stacked = try #require(LightExplainer.explain(lights: lights, state: state, settings: document))
        #expect(stacked.details.first { $0.label == "Dimming" }?.value == "idle dim, quiet, sleep, Auto-dim (schedule) · 6%")
    }
}
