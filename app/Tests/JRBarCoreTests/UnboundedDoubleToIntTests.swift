import Foundation
import Testing
@testable import JRBarCore

struct UnboundedDoubleToIntTests {
    private func decodeState(_ data: Data) throws -> CoreState {
        let frame = Data(("{\"t\":\"state\"," + String(decoding: data.dropFirst(), as: UTF8.self)).utf8)
        guard case .state(let state) = try CoreCodec.decode(frame: frame) else {
            throw CoreCodecError.malformed("expected state")
        }
        return state
    }

    @Test(arguments: ["1e20", "9223372036854775808"])
    func hugeHiddenCountsClamp(value: String) throws {
        let data = Data("{\"generation\":1,\"hidden_count\":\(value)}".utf8)
        let state = try decodeState(data)
        #expect(state.hiddenCount == Int.max)
    }

    @Test(arguments: ["nan", "inf", "-inf"])
    func nonFiniteHiddenCountsAreAbsent(value: String) throws {
        let data = Data("{\"generation\":1,\"hidden_count\":\"\(value)\"}".utf8)
        let state = try decodeState(data)
        #expect(state.hiddenCount == nil)
    }

    @Test func hugeTokenCountersClamp() throws {
        let data = Data(#"{"input":1e20,"cached_input":-1e20,"output":0}"#.utf8)
        let decoder = JSONDecoder()
        decoder.nonConformingFloatDecodingStrategy = .convertFromString(
            positiveInfinity: "inf", negativeInfinity: "-inf", nan: "nan")
        let tokens = try decoder.decode(CoreUsageTokens.self, from: data)
        #expect(tokens.input == Int.max)
        #expect(tokens.cachedInput == 0)
        #expect(tokens.output == 0)
        let bad = Data(#"{"output":"nan"}"#.utf8)
        #expect(throws: DecodingError.self) { try decoder.decode(CoreUsageTokens.self, from: bad) }
    }

    @Test func scheduleClampsBeforeConverting() {
        #expect(AutoDimSettings.minutes(1e20, default: 120) == 1439)
        #expect(AutoDimSettings.minutes(-1e20, default: 120) == 0)
        #expect(AutoDimSettings.minutes(.infinity, default: 120) == 120)
    }

    @Test func unknownLuxIsNotNumeric() {
        #expect(AutoDimSettings.luxText(.infinity) == "unknown")
    }

    @Test func hugeFirmwareByteCountsClamp() throws {
        let job = try #require(FirmwareJob(.object([
            "id": .string("job"), "device": .string("pro"), "state": .string("downloading"),
            "download": .object(["bytes": .number(1e20), "total": .number(.infinity)]),
        ])))
        #expect(job.download?.bytes == Int.max)
        #expect(job.download?.total == nil)
    }

    @Test func hugeAmbientAndHoldReadingsDoNotTrap() {
        let ambient = CoreAutoDim(mode: "ambient", source: "ambient", factor: 0.5, reading: .infinity)
        #expect(AutoDimReadout.line(ambient) == "Ambient reading unknown → 50%")
        #expect(KeepAwakeReading.minutes(1e300) == Int.max)
        #expect(KeepAwakeReading.minutes(.nan) == 1)
        let rule = MenuBarTriggerRule(trigger: .screenLocked, action: .reveal(seconds: 1e20))
        #expect(rule.summary.contains("reveal for 9223372036854775807s"))
    }

    @Test func ordinaryReadingsReadAsBefore() {
        let ambient = CoreAutoDim(mode: "ambient", source: "ambient", factor: 0.5, reading: 12)
        #expect(AutoDimReadout.line(ambient) == "Ambient: 12 lux → 50%")
        #expect(AutoDimSettings.luxText(12.5) == "12.5")
        #expect(KeepAwakeReading.minutes(61) == 2)
        #expect(AutoDimSettings.minutes(90.9, default: 0) == 90)
    }

    @Test func malformedClockTriggerRuleDoesNotOverflowOrSurviveDecode() throws {
        let huge = MenuBarTriggerRule(
            id: "huge", enabled: false,
            trigger: .timeOfDay(hour: 200_000_000_000_000_000, minute: 0),
            action: .hideAll)
        #expect(huge.summary.hasPrefix("at ") && huge.summary.hasSuffix("→ hide all items"))

        let extreme = MenuBarTriggerRule(
            id: "extreme", enabled: false,
            trigger: .timeOfDay(hour: .min, minute: .max),
            action: .showAll)
        #expect(extreme.summary.hasPrefix("at ") && extreme.summary.hasSuffix("→ show all items"))

        let badJSON = Data(#"{"id":"bad","enabled":false,"trigger":{"timeOfDay":{"hour":200000000000000000,"minute":0}},"action":{"hideAll":{}}}"#.utf8)
        #expect(throws: DecodingError.self) {
            try JSONDecoder().decode(MenuBarTriggerRule.self, from: badJSON)
        }

        let settingsJSON = Data(#"{"triggerRules":[{"id":"bad","enabled":false,"trigger":{"timeOfDay":{"hour":200000000000000000,"minute":0}},"action":{"hideAll":{}}},{"id":"good","enabled":true,"trigger":{"timeOfDay":{"hour":9,"minute":30}},"action":{"showAll":{}}}]}"#.utf8)
        let settings = try JSONDecoder().decode(MenuBarSettings.self, from: settingsJSON)
        #expect(settings.triggerRules.count == 1)
        #expect(settings.triggerRules.first?.id == "good")
        #expect(settings.triggerRules.first?.trigger == .timeOfDay(hour: 9, minute: 30))
    }
}
