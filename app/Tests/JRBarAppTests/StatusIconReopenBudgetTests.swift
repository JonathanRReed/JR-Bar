import Foundation
import Testing
@testable import JRBarApp

@Suite("Status icon recovery on reopen")
struct StatusIconReopenBudgetTests {
    private let t0 = Date(timeIntervalSince1970: 1_800_000_000)

    private func proof(onRow: Bool = false) -> StatusIconProof {
        StatusIconProof(itemOnRow: onRow)
    }

    @Test func reopeningAfterTheLaunchRetriesAreSpentCanRecoverTheIcon() {
        var state = StatusIconWatchdogState(launchedAt: t0)
        var launchRetries = 0
        for step in 0..<12 {
            let time = t0.addingTimeInterval(Double(step) * 9)
            if case .recreateItem = state.evaluate(proof(), now: time) { launchRetries += 1 }
        }
        #expect(launchRetries == 3)
        #expect(state.evaluate(proof(onRow: true), now: t0.addingTimeInterval(200)) == .none)

        let reopen = t0.addingTimeInterval(6 * 3600)
        #expect(state.evaluate(proof(), now: reopen.addingTimeInterval(-1)) == .none)
        state.reopened(now: reopen)

        let firstRetry = state.evaluate(proof(), now: reopen)
        guard case .recreateItem(let resetPlacement, _) = firstRetry else {
            Issue.record("Reopening did not recreate the missing icon: \(firstRetry)")
            return
        }
        #expect(!resetPlacement)
        var reopenRetries = 1
        for step in 1..<12 {
            let time = reopen.addingTimeInterval(Double(step) * 9)
            if case .recreateItem = state.evaluate(proof(), now: time) { reopenRetries += 1 }
        }
        #expect(reopenRetries == 3)
    }

}
