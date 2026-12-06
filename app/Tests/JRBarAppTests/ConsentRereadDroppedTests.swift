import Foundation
import JRBarCore
import JRBarTestSupport
import Testing
@testable import JRBarApp

@Suite("Usage consent changes during a provider read", .hangGuard)
@MainActor
struct ConsentRereadDroppedTests {
    private func row(granted: Bool) throws -> ProviderRow {
        let data = try JSONSerialization.data(withJSONObject: [
            "id": "codex", "enabled": true, "usage_consent": ["granted": granted],
        ])
        return try JSONDecoder().decode(ProviderRow.self, from: data)
    }

    private func reading(reason: String) -> CoreProviderUsage {
        CoreProviderUsage(id: "codex", state: "needs_consent", reason: reason)
    }

    @Test(arguments: [false, true])
    func aConsentChangeDuringAnOlderReadRefreshesAgain(publishedRows: Bool) async throws {
        let core = CoreModel(socketPath: "/nonexistent-consent-reread.sock")
        let list = ProviderListStore(core: core)
        let stale = try row(granted: true)
        let fresh = try row(granted: false)
        if publishedRows {
            list.readRows = { [stale] }
            await list.refresh()
        }

        let started = TestSignal()
        var returnStale: CheckedContinuation<[ProviderRow], Never>?
        var reads = 0
        list.readRows = {
            reads += 1
            if reads == 1 {
                return await withCheckedContinuation {
                    returnStale = $0
                    started.signal()
                }
            }
            return [fresh]
        }
        let olderRead = Task { await list.refresh() }
        _ = await started.wait()

        let usage = reading(reason: CoreProviderUsage.usageOffReason)
        core.apply(.state(CoreState(usage: CoreUsage(providers: [usage]))))
        list.checkConsentAgainstUsage()
        list.checkConsentAgainstUsage()
        if publishedRows { await list.pendingConsentRead?.value }

        returnStale?.resume(returning: [stale])
        await olderRead.value
        await list.pendingConsentRead?.value
        #expect(reads == 2)
        #expect(list.rows.first?.usageConsent?.granted == false)
    }

}
