import Testing
@testable import JRBarCore

struct LyricsTimestampValidationTests {
    @Test(arguments: ["inf", "1e308"])
    func nonFiniteStampIsSkipped(minutes: String) {
        let parsed = SyncedLyrics.parse("[\(minutes):00] Invalid\n[00:10.00] Valid")
        #expect(parsed.lines == [.init(time: 10, text: "Valid")])
    }
}
