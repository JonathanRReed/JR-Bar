import JRBarTestSupport
import Foundation
import JRBarLEDS
@testable import JRBarCore
import Testing

/// The daemon's motions, drawn by the app. `scripts/export_motion_fixtures.py`
/// writes every motion (and the Iris lid looks and the Land and Ripple
/// finishes) exactly as `render_effect` sends it, with the firmware's own
/// colours at reference times, into `JRBarLEDSTests/Fixtures/programs/motions`.
///
/// Always: the Swift sampler must agree with the firmware on every one of
/// them, so what Studio and Settings draw is what the strip plays.
@Suite("LED motion render proof", .renderProofAppearance)
@MainActor
struct LEDMotionRenderProofTests {
    struct MotionFixture: Decodable {
        struct Sample: Decodable {
            let t_ms: Int
            let colors: [[Int]]
        }
        let name: String
        let motion: String
        let variant: String
        let led_count: Int
        let program: String
        let samples: [Sample]
    }

    nonisolated static var fixtureDirectory: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appending(path: "JRBarLEDSTests/Fixtures/programs/motions")
    }

    nonisolated static func fixtures() throws -> [MotionFixture] {
        let files = try FileManager.default.contentsOfDirectory(at: fixtureDirectory, includingPropertiesForKeys: nil)
            .filter { $0.pathExtension == "json" }
            .sorted { $0.lastPathComponent < $1.lastPathComponent }
        return try files.map { try JSONDecoder().decode(MotionFixture.self, from: Data(contentsOf: $0)) }
    }

    // MARK: Always

    @Test func everyMotionIsExportedForTheProAndTheDot() throws {
        let exported = try Self.fixtures()
        let motions = Set(exported.map(\.motion))
        #expect(motions.isSuperset(of: ["comet", "scanner", "heartbeat", "ripple", "pendulum", "lid_iris_open", "finish_land"]))
        for motion in motions where !motion.hasPrefix("lid_") && !motion.hasPrefix("finish_") {
            for variant in ["default", "min", "max"] {
                for leds in [8, 2] {
                    #expect(exported.contains { $0.motion == motion && $0.variant == variant && $0.led_count == leds },
                            "\(motion) \(variant) at \(leds) LEDs")
                }
            }
        }
    }

    @Test func theSamplerDrawsEveryMotionAsTheFirmwareDoes() throws {
        for fixture in try Self.fixtures() {
            let program = try LEDSProgram.parse(fixture.program, ledCount: fixture.led_count)
            let sampler = LEDSSampler(program: program, ledCount: fixture.led_count)
            var worst = 0
            for sample in fixture.samples {
                let codes = sampler.codes(atMilliseconds: sample.t_ms)
                for (index, expected) in sample.colors.enumerated() where index < codes.count {
                    let got = codes[index]
                    let diff = max(abs(Int(got.r) - expected[0]), abs(Int(got.g) - expected[1]), abs(Int(got.b) - expected[2]))
                    worst = max(worst, diff)
                }
            }
            #expect(worst <= 1, "\(fixture.name): worst per-channel error \(worst)")
        }
    }

    /// A Pro mounted the right way round, a Dot reversed and wiping in
    /// `role`, and the Screen Bar, with every key the rows read.
    static func deviceDocument(role: String) -> JSONValue {
        func device(_ id: String, _ name: String, direction: String) -> JSONValue {
            .object(["id": .string(id), "name": .string(name), "path": .string("/Volumes/\(name)"),
                     "led_display": .string("agent"), "brightness": .number(255),
                     "led_direction": .string(direction), "dot_travel_style": .string("wipe")])
        }
        return .object(["devices_linked": .bool(true), "dot_role": .string(role), "devices": .array([
            device("sidepulse:pro:1", "SidePulse", direction: "forward"),
            device("sidepulse:dot:1", "PulseDot", direction: "reversed"),
            device("status-bar", "Screen Bar", direction: "forward"),
        ])])
    }
}
