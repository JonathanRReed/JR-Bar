import AppKit
@testable import JRBarCore
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("Provider Settings search destinations", .serialized)
@MainActor
struct ProviderUsageSearchDestinationTests {
    @Test func theRetiredUsageGroupIsNotSearchable() {
        #expect(!SettingsSearch.rows.contains { $0.chapter == .usage && $0.title == "Provider usage" })
    }

    @Test(arguments: ["factory", "kimi", "kilo", "grok"])
    func providerSearchUsesTheWordsOnTheDestination(_ id: String) async throws {
        let core = CoreModel(socketPath: "/nonexistent-provider-search.sock")
        core.handle(.connected)
        core.apply(.state(CoreState()))
        let store = SettingsStore(core: core)
        let sample = try JSONDecoder().decode(ProviderRow.self, from: Data("""
            {"id":"\(id)","enabled":true,"usage_consent":{"granted":false}}
            """.utf8))
        store.providerList.readRows = { [sample] }
        await store.providerList.refresh()
        let entries = store.searchEntries.filter { $0.providerID == id }
        #expect(entries.count == (id == "grok" ? 5 : 6))
        let application = NSApplication.shared
        let enhanced = NSAccessibility.Attribute(rawValue: "AXEnhancedUserInterface")
        let previous = application.accessibilityAttributeValue(enhanced)
        application.accessibilitySetValue(true, forAttribute: enhanced)
        defer { application.accessibilitySetValue(previous ?? false, forAttribute: enhanced) }

        for entry in entries {
            store.reveal(entry)
            #expect(store.page == .agents && store.sheet == nil)
            let provider = try #require(store.selectedProvider)
            #expect(provider == id)
            let root = SettingsProviderDetail(store: store, provider: provider)
                .environment(store)
                .frame(width: 600)
            let host = NSHostingView(rootView: root)
            host.frame.size = host.fittingSize
            host.layoutSubtreeIfNeeded()
            let labels = PolishRound2Tests.elements(host).flatMap { element in
                ["accessibilityLabel", "accessibilityValue", "accessibilityTitle"].compactMap {
                    PolishRound2Tests.accessibilityValue(element, $0) as? String
                }
            }
            if entry.title == "Add API key…" {
                let titles = await SettingsRenderProofTests.settingsPreference(SettingsFeatureRowTitles.self, in: root)
                #expect(titles.contains("API key"))
                #expect(entry.rowAnchor == SettingsStore.rowAnchor("API key"))
                #expect(labels.contains("Add \(ProviderStyle.style(for: id).name) API key"))
            } else {
                #expect(labels.contains(entry.title), "No \(entry.title) control on the \(provider) page: \(labels)")
            }
        }
    }
}
