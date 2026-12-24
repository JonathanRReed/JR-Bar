import Foundation
@testable import JRBarCore
import Testing
@testable import JRBarApp

/// `one-forecast.json` is what the daemon published for each case, written by
/// `tests/test_one_forecast.py`. That test holds the terminal, the feed and the
/// alert to it; this one holds the panel, the Usage Center and the notch.
@Suite("One forecast on every surface")
@MainActor
struct OneForecastTests {
    private struct Fixture: Decodable {
        var now: Double
        var cases: [String: CoreUsage]
    }

    @Test(arguments: [
        ("runs_out", "Runs out in about 2h", "Runs out in about 2h at this pace for the 5h window", "Runs out in 2h"),
        ("resets_first", "Resets first", "Comfortable: 70% used, resets before you'd hit it", nil),
        ("holding", "Holding", "Holding at 70% used: no agent is working on it here", nil),
        ("not_burning", "Not burning", "Comfortable: 70% used, nothing burning right now", nil),
        ("used_up", "Used up", nil, "Used up"),
        ("too_new", "No pace yet", "70% used · pace needs more readings", nil),
    ] as [(String, String, String?, String?)])
    func surfaces(name: String, word: String, headline: String?, notch: String?) throws {
        let url = URL(filePath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appending(path: "JRBarCoreTests/Fixtures/one-forecast.json")
        let fixture = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "jrbar-one-forecast.sock")
        core.handle(.connected)
        core.apply(.state(CoreState(usage: try #require(fixture.cases[name]))))
        let now = Date(timeIntervalSince1970: fixture.now)
        let provider = try #require(core.state?.usage?.providers.first)
        let window = try #require(provider.windows.first)
        let forecast = UsageCenterStore.forecast(for: provider, window: window, core: core, now: now)
        #expect(forecast.verdictWord(now: now) == word)
        if let headline { #expect(forecast.headline(now: now) == headline) }
        let meter = try #require(UsageCenterStore.notchMeters(core: core, now: now).first)
        #expect(meter.forecast == forecast)
        let caption = NotchMeterCaption(meter: meter, now: now)
        if let notch { #expect(caption.text == notch) } else { #expect(caption.tone == .secondary) }
    }
}
