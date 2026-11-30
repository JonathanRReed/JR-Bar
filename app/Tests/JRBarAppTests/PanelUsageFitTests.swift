import JRBarTestSupport
import AppKit
import JRBarCore
import JRBarUI
import SwiftUI
import Testing
@testable import JRBarApp

/// The panel's usage rows give way by rule at both panel widths: a reset
/// caption goes short, then "used" moves from the numbers into the labels.
/// No real reading may reach the overflow form, cut a caption or outgrow the
/// row's reserved height.
@Suite("Panel usage rows fit", .serialized, .renderProofAppearance)
@MainActor
struct PanelUsageFitTests {
    private typealias Fixture = PanelCompositionTests
    nonisolated static let widths: [CGFloat] = [320, 372]
    private static let locale = Locale(identifier: "en_US")
    private static let zone = TimeZone(secondsFromGMT: 0)!
    private static var now: Double { Fixture.time }

    enum State: String, CaseIterable {
        case resetsSoon, resetsToday, resetsThisWeek, resetsLater, runsOut, runsOutClock,
             usedUp, elapsed, noReset, noReading, stale, staleUnknownAge
    }

    struct Case {
        var provider: CoreProviderUsage
        var forecasts: [String: UsageForecast]
        var label: String
    }

    private static func window(_ name: String, _ state: State, used: Double) -> (CoreUsageWindow, UsageForecast?) {
        var window = CoreUsageWindow(name: name, usedPct: used, resetsAt: now + 2400)
        var forecast: UsageForecast?
        switch state {
        case .resetsSoon, .stale, .staleUnknownAge: break
        case .resetsToday: window.resetsAt = now + 7200
        case .resetsThisWeek: window.resetsAt = now + 2 * 86400
        case .resetsLater: window.resetsAt = now + 20 * 86400
        case .runsOut, .runsOutClock:
            window.resetsAt = now + 2 * 86400
            let at = state == .runsOut ? now + 23 * 3600 + 59 * 60 : now + 86400 + 3600
            var value = UsageForecast(window: name, usedPct: used, resetsAt: window.resetsAt,
                                      verdict: .runsOut(exhaustsAt: at), ratePctPerHour: 4, source: .daemon, pace: "ahead")
            value.runOutStyle = state == .runsOut ? .timeLeft : .clock
            forecast = value
        case .usedUp:
            window.usedPct = 100
            forecast = UsageForecast(window: name, usedPct: 100, resetsAt: window.resetsAt,
                                     verdict: .exhausted, ratePctPerHour: nil, source: .daemon)
        case .elapsed: window.resetsAt = now - 7200
        case .noReset: window.resetsAt = nil
        case .noReading: window.usedPct = nil
        }
        return (window, forecast)
    }

    static func makeCase(provider id: String, names: [String], states: [State], used: Double) -> Case {
        var provider = CoreProviderUsage(id: id, windows: [], state: "ready")
        provider.availability = "available"
        var forecasts: [String: UsageForecast] = [:]
        for (index, name) in names.enumerated() {
            let (window, forecast) = window(name, states[min(index, states.count - 1)], used: used)
            provider.windows.append(window)
            if let forecast { forecasts[window.id] = forecast }
        }
        if states.contains(.stale) || states.contains(.staleUnknownAge) {
            provider.availability = "missing_recent"
            provider.lastGoodAgeSeconds = states.contains(.staleUnknownAge) ? nil : 10_800
        }
        let label = "\(id) \(names.joined(separator: "+")) \(states.map(\.rawValue).joined(separator: "+")) \(Int(used))%"
        return Case(provider: provider, forecasts: forecasts, label: label)
    }

    private func row(_ value: Case) -> UsageGaugeRow {
        UsageGaugeRow(provider: value.provider, name: ProviderPalette.displayName(for: value.provider.id),
                      now: Self.now, style: .panel, windowNames: ["5h", "7d"], snapshotReceivedAt: Self.now,
                      suppressDisconnectedStatus: true, locale: Self.locale, timeZone: Self.zone,
                      forecasts: value.forecasts, onOpen: {})
    }

    private struct Evidence {
        var form: [String: String] = [:]
        var captions: [String: UsagePanelCaptionFit] = [:]
        var readings: [String: UsageGaugeReading] = [:]
        var size = CGSize.zero
    }

    private func evidence(_ value: Case, width: CGFloat) -> Evidence {
        var result = Evidence()
        let root = row(value)
            .backgroundPreferenceValue(UsagePanelFormEvidence.self) { form in
                result.form = form
                return Color.clear
            }
            .backgroundPreferenceValue(UsagePanelCaptionEvidence.self) { captions in
                result.captions = captions
                return Color.clear
            }
            .backgroundPreferenceValue(UsageGaugeEvidence.self) { readings in
                result.readings = readings
                return Color.clear
            }
        result.size = testViewLayout(root, width: width)
        return result
    }

    private func check(_ value: Case, width: CGFloat) {
        let shown = evidence(value, width: width)
        let form = shown.form[value.provider.identity]
        #expect(form != nil, "\(value.label) at \(Int(width)): the row drew no usage cells")
        #expect(form != "overflow", "\(value.label) at \(Int(width)): no form fits")
        for (id, caption) in shown.captions {
            #expect(!caption.truncated, "\(value.label) at \(Int(width)): \(id) cut to \(caption.text)")
        }
        #expect(shown.size.width == width, "\(value.label) at \(Int(width)): the row is \(shown.size.width) wide")
        #expect(shown.size.height <= PanelComposition.usageHeight(value.provider),
                "\(value.label) at \(Int(width)): \(shown.size.height) is taller than its reservation")
        // Reset captions in one row keep one wording: named in a named form.
        if let form, ["named", "labelled", "bare"].contains(form) {
            for (id, reading) in shown.readings where reading.captionIsReset {
                #expect(shown.captions[id]?.text ?? "" == reading.footnote,
                        "\(value.label) at \(Int(width)): \(id) went short in a named row")
            }
        }
    }

    @Test(arguments: widths)
    func everyCaptionStatePairFitsBesideTheOther(width: CGFloat) {
        for first in State.allCases {
            for second in State.allCases {
                let stale = [State.stale, .staleUnknownAge]
                guard stale.contains(first) == stale.contains(second) else { continue }
                for used: Double in [4, 81, 100] {
                    check(Self.makeCase(provider: "claude", names: ["5h", "7d"], states: [first, second], used: used), width: width)
                }
            }
        }
    }

    @Test(arguments: widths)
    func oneAndThreeWindowRowsFit(width: CGFloat) {
        for state in State.allCases {
            for used: Double in [4, 100] {
                check(Self.makeCase(provider: "codex", names: ["7d"], states: [state], used: used), width: width)
                let three = Self.makeCase(provider: "claude", names: ["5h", "7d", "7d Sonnet"], states: [state], used: used)
                #expect(three.provider.panelColumns.count == 2)
                check(three, width: width)
                check(Self.makeCase(provider: "cursor", names: ["Monthly"], states: [state], used: used), width: width)
                check(Self.makeCase(provider: "antigravity", names: ["Gemini 5h", "Argon 7d"], states: [state], used: used), width: width)
                check(Self.makeCase(provider: "factory", names: ["Standard 5h", "Standard Monthly"], states: [state], used: used), width: width)
            }
        }
    }

    @Test(arguments: widths)
    func everyProviderFitsItsLongestCaptions(width: CGFloat) {
        for provider in Set(ProviderID.aliases.values).sorted() {
            for states in [[State.runsOut, .resetsLater], [.resetsLater, .runsOutClock], [.elapsed, .noReading], [.staleUnknownAge]] {
                check(Self.makeCase(provider: provider, names: ["5h", "7d"], states: states, used: 100), width: width)
            }
        }
    }

    /// Before this rule a 320 pt panel drew "Resets in 40mResets Tue 9:13 AM"
    /// and cut the second bar at the edge. Now the row keeps both whole.
    @Test func theOwnersTwoWindowRowGoesShortAtTheNarrowWidth() {
        let owner = Self.makeCase(provider: "claude", names: ["5h", "7d"], states: [.resetsSoon, .resetsThisWeek], used: 81)
        let narrow = evidence(owner, width: 320)
        #expect(narrow.form[owner.provider.identity] == "labelled compact")
        #expect(narrow.captions.values.map { $0.text.replacingOccurrences(of: "\u{202F}", with: " ") }.sorted() == ["Wed 2:13 PM", "in 40m"].sorted())
        let wide = evidence(owner, width: 372)
        #expect(wide.form[owner.provider.identity] == "named")
        #expect(wide.captions.values.map { $0.text.replacingOccurrences(of: "\u{202F}", with: " ") }.sorted() == ["Resets Wed 2:13 PM", "Resets in 40m"].sorted())
    }

    /// One rule for every reset caption: the panel, the Usage Center table and
    /// the provider detail all step down from the named line to the day alone.
    @Test func resetFormsStepDownToTheDay() throws {
        let later = Self.makeCase(provider: "factory", names: ["Standard Monthly"], states: [.resetsLater], used: 31)
        let window = try #require(later.provider.windows.first)
        let reading = UsageGaugeReading(window: window, provider: later.provider, now: Self.now,
                                        locale: Self.locale, timeZone: Self.zone)
        let forms = reading.resetForms.map { $0.replacingOccurrences(of: "\u{202F}", with: " ") }
        #expect(forms.first?.hasPrefix("Resets ") == true)
        #expect(forms.last == "Oct 11")
        #expect(forms.count >= 3)
        let week = Self.makeCase(provider: "claude", names: ["7d"], states: [.resetsThisWeek], used: 31)
        let weekReading = UsageGaugeReading(window: try #require(week.provider.windows.first), provider: week.provider,
                                            now: Self.now, locale: Self.locale, timeZone: Self.zone)
        #expect(weekReading.resetForms.last == "Wed")
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func renderTheMatrix() async throws {
        let pairs: [[State]] = [[.resetsSoon, .resetsThisWeek], [.resetsToday, .resetsLater], [.runsOut, .resetsThisWeek],
                                [.runsOutClock, .resetsLater], [.usedUp, .resetsThisWeek], [.elapsed, .resetsThisWeek],
                                [.noReading, .noReset], [.stale], [.staleUnknownAge]]
        let cases = pairs.flatMap { states in
            [Self.makeCase(provider: "claude", names: ["5h", "7d"], states: states, used: 81),
             Self.makeCase(provider: "codex", names: ["7d"], states: states, used: 100)]
        }
        for width in Self.widths {
            for dark in [false, true] {
                let view = VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(cases.enumerated()), id: \.offset) { _, value in row(value) }
                }
                try await U5Proof.render(view, name: "panel-usage-fit-\(Int(width))", width: width, dark: dark)
            }
        }
    }
}
