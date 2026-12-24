import JRBarTestSupport
import Foundation
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore

@MainActor
@Suite("Provider settings discovery", .serialized, .renderProofAppearance, .hangGuard)
struct SettingsProviderSearchTests {
    private func connectedCore() -> CoreModel {
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "jrbar-provider-search-\(UUID().uuidString).sock")
        core.handle(.connected)
        core.apply(.state(CoreState()))
        #expect(core.isLive)
        return core
    }

    private func row(on: Bool) throws -> ProviderRow {
        let json = "{\"id\":\"factory\",\"instance\":\"default\",\"label\":\"Factory\",\"enabled\":true,\"usage_consent\":{\"granted\":\(on),\"version\":1,\"question\":\"Show Factory usage?\",\"detail\":\"Uses a saved API key for subscription usage.\"}}"
        return try JSONDecoder().decode(ProviderRow.self, from: Data(json.utf8))
    }

    @Test(arguments: ["Factory", "Factory API key"])
    func factoryFallbackRoutesToProviders(query: String) throws {
        let store = SettingsStore(core: CoreModel(socketPath: "/nonexistent-factory-search.sock"))
        store.searchQuery = query
        let hit = try #require(store.searchHits.first { $0.title == "Providers" })
        store.reveal(hit)
        #expect(store.page == .agents && store.sheet == nil)
        #expect(store.selectedProvider == nil && store.searchHit == hit)
        #expect(hit.group == "Providers")
        #expect(!store.isLive)
    }

    @Test func searchHitsFollowFactoryRowsThatArriveAfterTyping() async throws {
        let store = SettingsStore(core: connectedCore())
        store.searchQuery = "Factory API key"
        #expect(!store.searchHits.contains { $0.providerID == "factory" })
        let factory = try row(on: false)
        store.providerList.readRows = { [factory] }
        await store.providerList.refresh()
        #expect(store.searchHits.contains { $0.providerID == "factory" && $0.title == "API key" })
        #expect(!store.searchHits.contains { $0.title == "Providers" })
    }

    @Test func savingACredentialUpdatesTheActiveSearchLabel() async throws {
        let store = SettingsStore(core: connectedCore())
        var kilo = try row(on: false)
        kilo.id = "kilo"
        store.providerList.readRows = { [kilo] }
        await store.providerList.refresh()
        store.searchQuery = "Kilo API key"
        let before = try #require(store.searchHits.first { $0.providerID == "kilo" })
        #expect(before.title == "Add API key…")

        kilo.credentials = try JSONDecoder().decode([ProviderCredentialRow].self,
            from: Data(#"[{"account":"api-key","available":true}]"#.utf8))
        await store.providerList.refresh()
        #expect(store.searchHits.contains { $0.providerID == "kilo" && $0.title == "Replace API key…" })
        #expect(!store.searchHits.contains { $0.providerID == "kilo" && $0.title == before.title })
    }

    @Test("search reuses actual default-provider controls without starting a read or write")
    func metadataRowsAreSharedAndSearchIsReadOnly() async throws {
        let core = connectedCore()
        let settings = SettingsStore(core: core)
        let factory = try row(on: false)
        var named = factory
        named.instance = "secondary"
        var grok = factory
        grok.id = "grok"
        grok.label = "Grok"
        var reads = 0
        var writes = 0
        var claude = factory
        claude.id = "claude"
        claude.label = "Claude"
        settings.providerList.readRows = { reads += 1; return [factory, named, grok, claude] }
        settings.providerList.writeConsent = { _, _ in writes += 1; return factory }
        await settings.providerList.refresh()
        #expect(settings.providerList.providers.count == 3)
        let entry = try #require(SettingsSearch.search("Factory API key", in: settings.searchEntries).first)
        #expect(entry.title == "API key")
        let droid = try #require(SettingsSearch.search("droid", in: settings.searchEntries).first)
        #expect(droid.providerID == "factory")
        #expect(entry.chapter == .usage && entry.group == "Provider usage")
        #expect(settings.searchEntries.filter { $0.title == "API key" }.count == 1)
        #expect(SettingsSearch.search("Show Grok usage", in: settings.searchEntries).first?.title == "Read usage")
        let limits = try #require(SettingsSearch.search("Claude plan limits", in: settings.searchEntries).first)
        #expect(limits.title == "Read usage" && limits.providerID == "claude", "the one switch that allows the read")
        #expect(!settings.searchEntries.contains { $0.card == "provider:t3code" })
        let planned = try #require(SettingsSearch.search("copilot", in: settings.searchEntries).first)
        #expect(planned.title == "Coming soon" && planned.chapter == .usage)
        #expect(planned.group == "Coming soon")
        #expect(!settings.searchEntries.contains { $0.card == "provider:copilot" })
        settings.reveal(planned)
        #expect(settings.page == .agents && settings.searchHit?.title == "Coming soon")
        for _ in 0..<10 { _ = SettingsSearch.search("factory", in: settings.searchEntries) }
        #expect(reads == 1 && writes == 0)
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func searchAndRetryRenderProof() async throws {
        let core = connectedCore()
        let settings = SettingsStore(core: core)
        settings.page = .agents
        let expected = try row(on: false)
        settings.providerList.readRows = { [expected] }
        await settings.providerList.refresh()
        settings.searchQuery = "Factory API key"
        settings.settleSearch()
        try WindowsRenderProofTests.write("provider-search-factory", size: CGSize(width: 400, height: 320)) {
            List { SettingsSearchResults(store: settings) }
                .listStyle(.sidebar)
        }
        settings.providerList.readRows = { throw CoreClientError.notConnected }
        await settings.providerList.refresh()
        let hit = try #require(settings.searchHits.first { $0.title == "API key" })
        settings.reveal(hit)
        let provider = try #require(settings.selectedProvider)
        try WindowsRenderProofTests.write("provider-search-retry", size: CGSize(width: 560, height: 520)) {
            SettingsProviderDetail(store: settings, provider: provider).environment(settings)
        }
    }
}
