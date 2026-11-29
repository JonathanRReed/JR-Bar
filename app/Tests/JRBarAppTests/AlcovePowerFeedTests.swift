import Foundation
import Testing
import JRBarCore
@testable import JRBarApp

/// The island, the card and the Screen Bar share one battery observation.
@Suite("Power feed")
@MainActor
struct AlcovePowerFeedTests {
    private static let battery = AlcovePowerState(hasBattery: true, onAC: false, charging: false,
                                                  percent: 80, fullyCharged: false)
    private static let charging = AlcovePowerState(hasBattery: true, onAC: true, charging: true,
                                                   percent: 80, fullyCharged: false)

    /// The staged battery — a box, so the feed's read sees each change.
    @MainActor
    private final class Staged {
        var reading = AlcovePowerFeedTests.battery
        var reads = 0
        var attachCount = 0
        var callback: (@MainActor (CFTypeRef?) -> Void)?

        func notify() { callback?(nil) }
    }

    private func makeFeed(_ staged: Staged) -> AlcovePowerFeed {
        AlcovePowerFeed(watch: { callback in
            staged.attachCount += 1
            staged.callback = callback
            return { staged.callback = nil }
        }, read: { _ in
            staged.reads += 1
            return staged.reading
        }, snapshot: { nil })
    }

    @Test("three monitors share one notification subscription and each hears one real transition")
    func sharedObservation() {
        let staged = Staged()
        let feed = makeFeed(staged)
        let island = AlcovePowerMonitor(feed: feed)
        let card = AlcovePowerMonitor(feed: feed)
        let ear = AlcovePowerMonitor(feed: feed)
        var heard: [String] = []
        island.onTransition = { _, _ in heard.append("island") }
        card.onTransition = { _, _ in heard.append("card") }
        ear.onTransition = { _, _ in heard.append("ear") }
        island.start()
        card.start()
        ear.start()
        #expect(feed.subscriberCount == 3)
        #expect(staged.attachCount == 1)
        #expect(staged.reads == 1, "one baseline read, not three")
        #expect(heard.isEmpty, "the baseline never speaks")

        staged.notify()
        #expect(staged.reads == 2)
        #expect(heard.isEmpty, "no change, no news")

        staged.reading = Self.charging
        staged.notify()
        #expect(heard.sorted() == ["card", "ear", "island"])
    }

    @Test("a late subscriber joins silently and reads the current state")
    func lateJoiner() {
        let staged = Staged()
        let feed = makeFeed(staged)
        let island = AlcovePowerMonitor(feed: feed)
        island.start()
        staged.reading = Self.charging
        staged.notify()
        let card = AlcovePowerMonitor(feed: feed)
        var cardHeard = 0
        card.onTransition = { _, _ in cardHeard += 1 }
        card.start()
        #expect(cardHeard == 0, "the state it joined in is not a transition")
        #expect(card.current == Self.charging, "but it reads what the feed knows")
    }

    @Test("the last monitor out unsubscribes and forgets the reading")
    func lastOutStops() {
        let staged = Staged()
        let feed = makeFeed(staged)
        let island = AlcovePowerMonitor(feed: feed)
        let card = AlcovePowerMonitor(feed: feed)
        island.start()
        card.start()
        #expect(staged.callback != nil)
        island.stop()
        #expect(staged.callback != nil, "one still listens")
        card.stop()
        #expect(staged.callback == nil)
        #expect(feed.latest == nil)
        #expect(!card.running)
        let reads = staged.reads
        staged.notify()
        #expect(staged.reads == reads)
        card.stop()
        card.start()
        #expect(staged.attachCount == 2)
        #expect(staged.reads == reads + 1)
        card.stop()
    }
}
