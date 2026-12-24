import Foundation
import JRBarTestSupport
import Testing
@testable import JRBarCore

@Suite("The Dot's role", .hangGuard)
struct DotRoleTests {
    @Test("an unknown or absent value reads as extend, the daemon's default")
    func parsing() {
        #expect(DotRole.parse(nil) == .extend)
        #expect(DotRole.parse("extend") == .extend)
        #expect(DotRole.parse("asks") == .asks)
        #expect(DotRole.parse("status") == .status)
        #expect(DotRole.parse("call") == .call, "the daemon's busylight role is no longer read as extend")
        #expect(DotRole.parse("beacon") == .extend)
        #expect(DotRole.parse("") == .extend)
        #expect(DotRole.allCases.map(\.rawValue) == ["extend", "asks", "call", "status"])
    }

    @Test("only the beacon, and the call light between calls, speak to completions")
    func completionsApply() {
        #expect(DotRole.asks.usesCompletions)
        #expect(DotRole.call.usesCompletions)
        #expect(!DotRole.extend.usesCompletions)
        #expect(!DotRole.status.usesCompletions)
        for role in DotRole.allCases {
            #expect(!role.label.isEmpty)
            #expect(role.explanation.count > 40, "\(role) explains itself")
        }
    }

    @Test("`role` decodes off the dot surface and nowhere else needs it")
    func surfaceDecodesRole() throws {
        let frame = """
        {"t":"lights","v":1,"surfaces":{
          "hardware":{"program":"off","led_count":8},
          "dot":{"program":"#FF9F0A 1200ms cosine\\noff 1200ms cosine\\nrepeat","led_count":2,
                 "anchor":1788982891.31,"brightness":0.8,"role":"asks","why":"waiting"}},
         "linked":true}
        """
        let message = try CoreCodec.decode(frame: Data(frame.utf8))
        guard case .lights(let lights) = message else { Issue.record("not lights"); return }
        #expect(lights.dot?.role == "asks")
        #expect(lights.hardware?.role == nil)
        #expect(DotRole.parse(lights.dot?.role) == .asks)
    }

    @Test("a dot surface with no role means the Dot is driving itself")
    func statusHasNoRole() throws {
        let frame = """
        {"t":"lights","v":1,"surfaces":{"dot":{"program":"off 200ms none","led_count":2}}}
        """
        let message = try CoreCodec.decode(frame: Data(frame.utf8))
        guard case .lights(let lights) = message else { Issue.record("not lights"); return }
        #expect(lights.dot != nil && lights.dot?.role == nil)
    }

    @Test("the real lights frame carries the link's timing and the device receipts")
    func realLightsTiming() throws {
        guard case .lights(let lights) = try CoreFixtures.message("real_lights.json") else {
            Issue.record("not lights"); return
        }
        let link = try #require(lights.dotLink)
        #expect(link.phaseErrorMs == 18.4)
        #expect(link.clockRate == 0.9734)
        #expect(link.clockSource == "measured")
        #expect(link.toleranceMs == 40)
        #expect(link.syncWritesHour == 3)
        #expect(link.rotation == "exact")
        #expect(link.style == "mirror" && link.rung == "brightest")
        let receipt = try #require(lights.deviceReceipts["sidepulse:pro:serial:67"])
        #expect(receipt.foreignWrites == 1 && !receipt.paused)
        #expect(DeviceReceiptWords.line(receipt, deviceName: "SidePulse")?.contains("Another app wrote") == true)
        var paused = receipt
        paused.paused = true
        #expect(DeviceReceiptWords.line(paused, deviceName: "SidePulse")?.contains("stopped rewriting") == true)
        #expect(DeviceReceiptWords.line(nil, deviceName: "SidePulse") == nil)
        // A daemon that sends none of it still decodes.
        let bare = try JSONDecoder().decode(CoreDotLink.self, from: Data(#"{"state":"linked"}"#.utf8))
        #expect(bare.phaseErrorMs == nil && bare.clockRate == nil)
    }

    @Test("the eject guard reads as what it protects, not whether it is installed")
    func ejectGuardWords() {
        let never = EjectGuardReading.parse(.object([
            "installed": .bool(true), "protects": .bool(false), "protects_mounted": .bool(false),
            "running": .bool(false), "runs": .number(0), "mounted_volume_uuid": .string("5E1F0C2A-7B3D-4C8E-9A61-0D2F4B6C8E10"),
        ]))
        #expect(never?.words.contains("never run") == true)
        #expect(never?.canProtect == true)
        let guarding = EjectGuardReading(installed: true, protects: true, protectsMounted: true, running: true,
                                         volumeUUID: "B293", mountedVolumeUUID: "B293")
        #expect(guarding.words.hasPrefix("Protecting this SidePulse"))
        #expect(!guarding.canProtect)
        #expect(guarding.canRelease, "a protected card refuses Finder's Eject: the card offers the way back")
        #expect(guarding.words.contains("Stop protecting"))
        #expect(!EjectGuardReading(installed: true, protects: true, volumeUUID: "7F02", mountedVolumeUUID: "B293").canRelease)
        #expect(EjectGuardReading(installed: false).words.hasPrefix("Not installed"))
        #expect(!EjectGuardReading(installed: false).canProtect, "nothing mounted, nothing to protect")
        #expect(EjectGuardReading.parse(.object(["protects": .bool(true)])) == nil)
    }

    @Test("an eject guard that is not protecting says why, and only what is true")
    func ejectGuardWhyNot() {
        // Told nothing, but it did run once: not "never run".
        let ranOnce = EjectGuardReading(installed: true, runs: 2, mountedVolumeUUID: "B293")
        #expect(!ranOnce.words.contains("never run"))
        #expect(ranOnce.words.contains("not told which SidePulse"))
        // Told which SidePulse, but launchd has not loaded it: not "never
        // told".
        let unloaded = EjectGuardReading.parse(.object([
            "installed": .bool(true), "protects": .bool(false), "loaded": .bool(false),
            "runs": .number(0), "volume_uuid": .string("B293"), "mounted_volume_uuid": .string("B293"),
        ]))
        #expect(unloaded?.loaded == false)
        #expect(unloaded?.words.contains("not loaded") == true)
        #expect(unloaded?.words.contains("never told") == false)
        let idle = EjectGuardReading(installed: true, volumeUUID: "B293", mountedVolumeUUID: "B293", loaded: true)
        #expect(idle.words.contains("not kept running"))
    }

    @Test("dot_link decodes")
    func dotLinkDecoding() throws {
        let frame = """
        {"t":"lights","v":1,"surfaces":{"dot":{"program":"off 200ms none","led_count":2}},
         "devices_linked":true,"linked_skew_ms":11.0,"linked_skew_at":1788982891.31,
         "dot_link":{"state":"linked","role":"extend","error":null}}
        """
        let message = try CoreCodec.decode(frame: Data(frame.utf8))
        guard case .lights(let lights) = message else { Issue.record("not lights"); return }
        #expect(lights.dotLink == CoreDotLink(state: "linked", role: "extend"))
        #expect(lights.linkedSkewAt == 1788982891.31)
    }

    @Test("both keys are in the Devices catalogue")
    func catalogued() {
        let devices = SettingsKey.keys(on: .devices).map(\.path)
        #expect(devices.contains("dot_role"))
        #expect(devices.contains("dot_role_include_completions"))
        #expect(devices.contains("linked_dot_scale"))
        #expect(SettingsKey.all.first { $0.path == "dot_role" }?.kind == .string)
        #expect(SettingsKey.all.first { $0.path == "dot_role_include_completions" }?.kind == .bool)
        for path in ["linked_follow_brightness", "dot_extend_style", "dot_extend_side",
                     "linked_dot_phase_trim_ms", "linked_dot_clock_correction", "linked_sync_tolerance_ms"] {
            #expect(devices.contains(path), "\(path) resets with the Devices page")
        }
    }
}

@Suite("The Dot's role against the mock", .serialized, .hangGuard)
struct DotRoleMockTests {
    @Test("writing dot_role republishes lights with the role the Dot is playing")
    @MainActor
    func roleRoundTrip() async throws {
        let socket = MockCoreIntegrationTests.temporarySocketPath()
        // --start-at 2 opens the Codex permission ask, so the beacon has
        // something to be amber about.
        let mock = try MockCoreIntegrationTests.launchMock(socket: socket, extraArguments: ["--step", "60", "--start-at", "2"])
        defer {
            mock.terminate()
            mock.waitUntilExit()
            try? FileManager.default.removeItem(atPath: socket)
        }
        #expect(await MockCoreIntegrationTests.waitForSocket(socket))
        let model = CoreModel(socketPath: socket)
        model.start()
        defer { model.stop() }
        try #require(await MockCoreIntegrationTests.wait { model.isLive && model.lights != nil && model.settings != nil })

        #expect(SettingsDocument(model.settings!.document).string("dot_role") == "extend")
        #expect(await MockCoreIntegrationTests.wait { model.lights?.dot?.role == "extend" })
        #expect(model.lights?.dot?.ledCount == 2)

        // The beacon: amber while the ask is open.
        #expect(try await model.setSetting("dot_role", value: "asks").ok)
        #expect(await MockCoreIntegrationTests.wait { model.lights?.dot?.role == "asks" })
        let beacon = try #require(model.lights?.dot)
        #expect(beacon.why == "waiting")
        #expect(beacon.program.contains("#FF9F0A"))

        #expect(try await model.setSetting("dot_role", value: "status").ok)
        try #require(await MockCoreIntegrationTests.wait { model.lights?.dot != nil && model.lights?.dot?.role == nil })

        // The completions switch is a plain bool the daemon keeps.
        #expect(try await model.setSetting("dot_role_include_completions", value: true).ok)
        #expect(await MockCoreIntegrationTests.wait {
            SettingsDocument(model.settings!.document).bool("dot_role_include_completions") == true
        })
    }
}
