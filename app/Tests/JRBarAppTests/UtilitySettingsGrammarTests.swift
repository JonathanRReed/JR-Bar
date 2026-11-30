import AppKit
import JRBarCore
import JRBarTestSupport
import Observation
import SwiftUI
import Testing

@testable import JRBarApp

@Suite("Utility settings grammar", .serialized, .temporaryDirectory)
@MainActor
struct UtilitySettingsGrammarTests {
    @Test func everyFeatureRendersItsPurposeAndStatus() async throws {
        let fixture = try SettingsRenderProofTests.fixture()
        defer { fixture.toys.shutdown() }
        let previousHolders = KeepAwakeUtility.shared.proofHolders
        KeepAwakeUtility.shared.proofHolders = []
        defer { KeepAwakeUtility.shared.proofHolders = previousHolders }
        for id in UtilitySettingsRenderProofTests.cards {
            let toy = try #require(fixture.settings.cardToy(id) ?? (id == "fold" ? fixture.toys.fold : nil))
            let values = headings(SettingsFeatureDetail(toy: toy).environment(fixture.settings))
            try requireHeading(values, name: id)
            await Task.yield()
        }
        try requireHeading(headings(SeasonalSettingsSection(toys: fixture.toys)), name: "seasonal")
        let screenBar = ScreenBarSettingsCard(
            store: fixture.settings,
            device: fixture.settings.deviceEntries.first { $0.kind == "screen_bar" })
        let screenBarPaths = try await SettingsRenderProofTests.controlPaths(screenBar)
        #expect(screenBarPaths.contains("virtual_status_device_enabled"))
        try requireHeading(headings(ShortcutsPage(store: fixture.settings)), name: "control-center")
    }

    @Test func headerFollowsTheFeatureState() async throws {
        let toy = GrammarToy()
        #expect(headings(SettingsFeatureDetail(toy: toy)).first?.status == "Off")
        toy.isOn = true
        toy.status = .failed("Could not start")
        #expect(headings(SettingsFeatureDetail(toy: toy)).first?.status == "Could not start")
        toy.status = .paused("Waiting for permission")
        #expect(headings(SettingsFeatureDetail(toy: toy)).first?.status == "Waiting for permission")
    }

    @Test func searchOpensEveryNewOptionsGroupWithoutChangingSettings() throws {
        let fixture = try SettingsRenderProofTests.fixture()
        defer { fixture.toys.shutdown() }
        let before = fixture.core.settings?.document
        let entries = fixture.settings.searchEntries.filter(SettingsFeatureOptions.contains)
        #expect(!entries.isEmpty)
        for entry in entries {
            fixture.settings.openFolds.removeAll()
            fixture.settings.reveal(entry)
            let id = entry.card ?? "seasonal"
            #expect(fixture.settings.isFoldOpen(SettingsFeatureOptions.fold(id)), "\(entry.title)")
            #expect(fixture.settings.searchHit == entry)
        }
        #expect(fixture.core.settings?.document == before)
        let rules = try #require(fixture.settings.searchEntries.first { $0.card == "agents" && $0.title == "Alert rules" })
        fixture.settings.reveal(rules)
        for provider in fixture.utilities.agents.alertProviders {
            #expect(fixture.settings.isFoldOpen(SettingsFeatureOptions.agentProvider(provider)))
        }
    }

    @Test func calendarAccessOffDoesNotLeaveSeasonalTouchesWaiting() async throws {
        let fixture = try SettingsRenderProofTests.fixture()
        defer { fixture.toys.shutdown() }
        fixture.toys.seasonal.clock = { Date(timeIntervalSince1970: 1_800_000_000) }
        fixture.toys.state.seasonal.enabled = true
        let values = headings(SeasonalSettingsSection(toys: fixture.toys))
        #expect(values.first?.status == "On · No occasion today")
    }

    private func requireHeading(_ values: [SettingsFeatureHeadingValue], name: String) throws {
        let heading = try #require(values.first, "No feature header rendered for \(name)")
        #expect(values.count == 1, "Repeated feature header for \(name)")
        #expect(!heading.title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        #expect(!heading.purpose.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, "\(name)")
        #expect(!heading.status.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, "\(name)")
    }

    private func headings<V: View>(_ view: V) -> [SettingsFeatureHeadingValue] {
        var headings: [SettingsFeatureHeadingValue] = []
        let root = view.environment(\.ledPreviewsHeld, true)
            .backgroundPreferenceValue(SettingsFeatureHeadings.self) { value in
                headings = value
                return Color.clear
            }
        _ = testViewLayout(root, width: 720, height: 1)
        return headings
    }
}

@MainActor @Observable
private final class GrammarToy: Toy {
    let id = "synthetic"
    let name = "Synthetic utility"
    let blurb = "Configure a synthetic utility."
    let symbol = "gearshape"
    var isOn = false
    var status: ToyStatus = .off
    var controls: AnyView { AnyView(EmptyView()) }
}
