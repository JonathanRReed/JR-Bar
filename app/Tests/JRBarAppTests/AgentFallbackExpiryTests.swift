import Foundation
import JRBarCore
import JRBarTestSupport
import Testing
@testable import JRBarApp

@Suite("Offline agent snapshot expiry", .temporaryDirectory)
@MainActor
struct AgentFallbackExpiryTests {
    @Test(arguments: ["waiting", "active"], [false, true])
    func aFreshOfflineSnapshotArmsAnExpiryWithoutDirectoryWrites(_ lifecycle: String,
                                                               stopBeforeExpiry: Bool) async throws {
        let folder = TestTemporaryDirectory.currentURL.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        var now = Date(timeIntervalSince1970: 1_700_000_000)
        let timestamp = now.timeIntervalSince1970
        let json = #"{"agents":{"lifecycle_counts":{"\#(lifecycle)":1}},"updated_at":\#(timestamp)}"#
        try Data(json.utf8).write(to: folder.appendingPathComponent("latest.json"))

        var scheduled: [(delay: TimeInterval, work: DispatchWorkItem)] = []
        let monitor = AgentStateMonitor(directory: folder.path, watch: { _ in {} }, now: { now },
            scheduleExpiry: { scheduled.append(($0, $1)) })
        monitor.start()
        defer { monitor.stop() }
        await monitor.readTask?.value
        let initial: AgentAggregateState = lifecycle == "waiting" ? .needsInput : .working
        #expect(monitor.state == initial)
        let deadline = try #require(scheduled.first)
        #expect(deadline.delay == AgentMonitorFeed.staleAfter)

        if stopBeforeExpiry { monitor.stop() }
        now += AgentMonitorFeed.staleAfter
        deadline.work.perform()
        if stopBeforeExpiry {
            #expect(deadline.work.isCancelled)
            #expect(monitor.state == initial)
        } else {
            #expect(monitor.state == .idle)
            #expect(monitor.detail.contains("Last update"))
        }
        #expect(scheduled.count == 1)
    }
}
