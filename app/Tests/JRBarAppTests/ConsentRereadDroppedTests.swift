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

    @Test func consentFlapsAllowOnlyOneImmediateFollowUp() async throws {
        let core = CoreModel(socketPath: "/nonexistent-consent-flap.sock")
        let list = ProviderListStore(core: core)
        let stale = try row(granted: true)
        let off = reading(reason: CoreProviderUsage.usageOffReason)
        list.readRows = { [stale] }
        await list.refresh()

        func flap() {
            core.apply(.state(CoreState()))
            list.checkConsentAgainstUsage()
            core.apply(.state(CoreState(usage: CoreUsage(providers: [off]))))
            list.checkConsentAgainstUsage()
        }

        let startedWaiting = TestSignal()
        let firstDelay = TestSignal()
        let finalDelay = TestSignal()
        var waits = 0
        list.waitForConsentQuiet = {
            waits += 1
            startedWaiting.signal()
            _ = await (waits == 1 ? firstDelay : finalDelay).wait()
        }
        defer { list.pendingConsentRead?.cancel() }

        var reads = 0
        list.readRows = {
            reads += 1
            if reads <= 6 { flap() }
            return [stale]
        }
        await list.refresh()
        #expect(reads == 2)
        #expect(!list.loading)

        let firstQueued = try #require(list.pendingConsentRead)
        _ = await startedWaiting.wait()
        flap()
        flap()
        let finalQueued = try #require(list.pendingConsentRead)
        #expect(firstQueued.isCancelled)
        let fresh = try row(granted: false)
        list.readRows = { reads += 1; return [fresh] }
        _ = await startedWaiting.wait()
        #expect(waits == 2 && reads == 2 && !list.loading)
        finalDelay.signal()
        await firstQueued.value
        await finalQueued.value
        #expect(reads == 3)
        #expect(list.rows.first?.usageConsent?.granted == false)
        #expect(!list.loading && list.pendingConsentRead == nil)
    }

}
