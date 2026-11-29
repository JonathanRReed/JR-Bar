import Foundation
import OSLog

@MainActor
enum AppLatency {
    private static let signposter = OSSignposter(subsystem: "devin.jrbar", category: .pointsOfInterest)

    static func begin(_ name: StaticString) -> OSSignpostIntervalState {
        signposter.beginInterval(name, id: signposter.makeSignpostID())
    }

    static func end(_ name: StaticString, _ interval: OSSignpostIntervalState) {
        signposter.endInterval(name, interval)
    }

    @MainActor
    final class FirstIcon {
        private let clock: () -> TimeInterval
        private let start: TimeInterval
        private var interval: OSSignpostIntervalState?
        private static let log = Logger(subsystem: "devin.jrbar", category: "launch")

        init(clock: @escaping () -> TimeInterval = { ProcessInfo.processInfo.systemUptime }) {
            self.clock = clock
            start = clock()
            interval = AppLatency.begin("Launch to first status item")
        }

        @discardableResult
        func ready() -> TimeInterval? {
            guard let interval else { return nil }
            self.interval = nil
            let elapsed = clock() - start
            AppLatency.end("Launch to first status item", interval)
            Self.log.info("first status item ready after \(elapsed * 1_000, format: .fixed(precision: 2)) ms")
            return elapsed
        }
    }

}
