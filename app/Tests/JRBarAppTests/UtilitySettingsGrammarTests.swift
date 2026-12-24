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
    @Test func screenBarCardShowsTheVirtualStatusToggle() async throws {
        let fixture = try SettingsRenderProofTests.fixture()
        defer { fixture.toys.shutdown() }
        let previousHolders = KeepAwakeUtility.shared.proofHolders
        KeepAwakeUtility.shared.proofHolders = []
        defer { KeepAwakeUtility.shared.proofHolders = previousHolders }
        let screenBar = ScreenBarSettingsCard(
            store: fixture.settings,
            device: fixture.settings.deviceEntries.first { $0.kind == "screen_bar" })
        let screenBarPaths = try await SettingsRenderProofTests.controlPaths(screenBar)
        #expect(screenBarPaths.contains("virtual_status_device_enabled"))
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

    @Test func everyFeatureSaysWhatItIsAndKeepsItsCostInAdvanced() async throws {
        let fixture = try SettingsRenderProofTests.fixture()
        defer { fixture.toys.shutdown() }
        let toys = fixture.toys.settingsToys + [fixture.toys.notch as (any Toy)?].compactMap { $0 }
        let utilities = [fixture.utilities.menuBar, fixture.utilities.dock, fixture.utilities.agents, KeepAwakeUtility.shared] as [any Toy]
        for toy in toys + utilities {
            #expect(toy.blurb.hasSuffix(".") && !toy.blurb.dropLast().contains("."), "\(toy.id): one sentence")
            #expect(headings(SettingsFeatureDetail(toy: toy).environment(fixture.settings)).first?.purpose == toy.blurb)
        }
        let aquarium = try #require(toys.first { $0.id == "aquarium" })
        #expect(aquarium.blurb == "A tank where each agent is a fish.")
        aquarium.isOn = false
        #expect(FeatureCostGroup.line(aquarium) == UtilityCost.off)
    }

    @Test func calendarAccessOffDoesNotLeaveSeasonalTouchesWaiting() async throws {
        let fixture = try SettingsRenderProofTests.fixture()
        defer { fixture.toys.shutdown() }
        fixture.toys.seasonal.clock = { Date(timeIntervalSince1970: 1_800_000_000) }
        fixture.toys.state.seasonal.enabled = true
        let values = headings(SeasonalSettingsSection(toys: fixture.toys))
        #expect(values.first?.status == "On · No occasion today")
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
