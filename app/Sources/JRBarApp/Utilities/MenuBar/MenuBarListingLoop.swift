import Foundation

/// A short recovery spell after activity or incomplete inventory, then one
/// safety scan every five minutes while there are hidden items.
struct MenuBarListingPace: Equatable, Sendable {
    nonisolated static let beat: TimeInterval = 2
    nonisolated static let settledAfter = 2
    private(set) var calmScans = 0
    private var incompleteScans = 0
    var settled: Bool { calmScans >= Self.settledAfter }
    // Allow the delayed launch probes their full thirty seconds, then
    // back off if an owner keeps refusing to answer.
    private var backedOff: Bool { settled || incompleteScans >= 16 }
    var interval: TimeInterval { backedOff ? 300 : Self.beat }
    mutating func scanned(sameAsBefore: Bool, complete: Bool = true) {
        calmScans = complete && sameAsBefore ? min(calmScans + 1, Self.settledAfter) : 0
        incompleteScans = complete ? 0 : min(incompleteScans + 1, 16)
    }
    mutating func restart() { self = Self() }
}

/// Inventory activity trails by 750 ms, with at least one beat between scans.
/// The timeout remains a recovery scan. Tests supply the clock and scheduler.
@MainActor
final class MenuBarListingWait {
    private var continuation: CheckedContinuation<Void, Never>?
    private var timeout: DispatchWorkItem?
    private var debounce: DispatchWorkItem?
    private var startedAt: TimeInterval = 0
    var now: () -> TimeInterval = { ProcessInfo.processInfo.systemUptime }
    static let activityDebounce: TimeInterval = 0.75
    var schedule: (TimeInterval, DispatchWorkItem) -> Void = { seconds, work in
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: work)
    }
    var waiting: Bool { continuation != nil }

    func wait(_ seconds: TimeInterval) async {
        guard !Task.isCancelled else { return }
        await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                self.continuation = continuation
                startedAt = now()
                if seconds.isFinite {
                    let work = DispatchWorkItem { [weak self] in self?.signal() }
                    timeout = work
                    schedule(seconds, work)
                }
            }
        } onCancel: {
            _ = Task { @MainActor [weak self] in self?.signal() }
        }
    }

    func observeActivity(_ name: Notification.Name, in center: NotificationCenter = .default) -> NSObjectProtocol {
        center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.activityChanged() }
        }
    }

    func activityChanged() {
        guard waiting else { return }
        debounce?.cancel()
        let work = DispatchWorkItem { [weak self] in self?.signal() }
        debounce = work
        let delay = max(Self.activityDebounce, startedAt + MenuBarListingPace.beat - now())
        schedule(delay, work)
    }

    func signal() {
        debounce?.cancel()
        debounce = nil
        timeout?.cancel()
        timeout = nil
        let pending = continuation
        continuation = nil
        pending?.resume()
    }
}

/// The Accessibility listing's refresh loop, with its clock, its scan and its
/// view of the screen handed in so a test can run it without a screen or a
/// second of real time.
///
/// Scans only while visible and trusted. Activity interrupts the injected
/// wait. With no hidden items or open surface it can wait for activity alone.
@MainActor
struct MenuBarListingLoop {
    var visible: @MainActor () -> Bool
    var trusted: @MainActor () -> Bool
    var scan: @MainActor () async -> [MenuBarItem]
    var activity: @MainActor () -> UInt64
    var afterScan: @MainActor () -> Void
    var sleep: @MainActor (TimeInterval) async -> Void
    var complete: @MainActor () -> Bool = { true }
    var needsFallbackScan: @MainActor () -> Bool = { true }
    var keepGoing: @MainActor () -> Bool = { !Task.isCancelled }

    func run() async {
        var pace = MenuBarListingPace()
        var previous: [MenuBarItem] = []
        var seen = activity()
        while keepGoing() {
            if visible(), trusted() {
                let items = await scan()
                guard keepGoing() else { return }
                guard visible(), trusted() else {
                    pace.restart()
                    continue
                }
                pace.scanned(sameAsBefore: MenuBarItemLister.sameListing(items, previous), complete: complete())
                previous = items
                afterScan()
            }
            if seen != activity() {
                seen = activity()
                pace.restart()
            }
            await sleep(pace.settled && !needsFallbackScan() ? .infinity : pace.interval)
            if seen != activity() {
                seen = activity()
                pace.restart()
            }
        }
    }
}
