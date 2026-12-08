import Foundation
import Testing
@testable import JRBarApp
@testable import JRBarCore

@Suite
@MainActor
struct AskBannerOwnershipTests {
    private let session = "codex:synthetic"

    @Test func delayedResolutionLeavesReplacementBannerQueued() {
        let core = CoreModel()
        core.handle(.connected)
        let coordinator = EventCoordinator(core: core, hudAnchor: { nil })
        coordinator.quietWhenPaneFrontmost = { false }
        coordinator.scheduleAskBannerDeadline = { _ in Task {} }

        var deliveredRequests: [String] = []
        coordinator.bannerSink = { _, request in
            if let request { deliveredRequests.append(request) }
        }

        coordinator.deliverAskBanner(banner, session: session, request: "request-new")
        coordinator.handle(CoreEvent(id: "resolution-old", kind: "ask_resolved",
                                     session: session, request: "request-old"))
        core.apply(.state(CoreState(asks: [
            CoreAsk(session: session, summary: "Synthetic ask", request: "request-new"),
        ])))
        coordinator.deliverReadyAskBanners()
        #expect(deliveredRequests == ["request-new"])
    }

    @Test(arguments: [false, true])
    func disconnectRetiresQueuedAskBanner(resetImmediately: Bool) throws {
        let core = CoreModel()
        core.handle(.connected)
        core.apply(.state(CoreState()))
        let coordinator = EventCoordinator(core: core, hudAnchor: { nil })
        var fire: (@MainActor () -> Void)?
        coordinator.scheduleAskBannerDeadline = { deadline in
            fire = deadline
            return Task {}
        }
        var wentOut = false
        coordinator.bannerSink = { _, _ in wentOut = true }
        coordinator.deliverAskBanner(banner, session: session, request: "request-new")
        let deadline = try #require(fire)

        core.handle(.disconnected(reason: "synthetic disconnect"))
        if resetImmediately { coordinator.reset() }
        deadline()
        #expect(!wentOut)
    }

    @Test func anOlderFrameCannotRetireAReplacementBanner() throws {
        let core = CoreModel()
        core.handle(.connected)
        let old = CoreAsk(session: session, request: "old")
        let replacement = CoreAsk(session: session, request: "replacement")
        let older = CoreState(generation: 1, now: 100, asks: [old])
        core.apply(.state(older))
        let coordinator = EventCoordinator(core: core, askNoticeHold: .zero, hudAnchor: { nil })
        coordinator.quietWhenPaneFrontmost = { false }
        var fire: (@MainActor () -> Void)?
        coordinator.scheduleAskBannerDeadline = { deadline in
            fire = deadline
            return Task<Void, Never> {}
        }
        var posted: [EventDelivery.Notification] = []
        var withdrawn: [String] = []
        coordinator.bannerSink = { banner, request in
            #expect(request == "replacement")
            posted.append(banner)
        }
        coordinator.bannerWithdrawSink = { withdrawn.append($0) }

        coordinator.handle(CoreEvent(id: "resolution", kind: "ask_resolved", session: session, request: "old"))
        coordinator.deliverAskBanner(banner, session: session, request: "replacement")
        core.apply(.state(CoreState(generation: 2, now: 100, asks: [old])))
        coordinator.deliverReadyAskBanners()
        let deadline = try #require(fire)
        deadline()
        #expect(posted.map(\.category) == [.plain])

        core.apply(.state(CoreState(generation: 3, now: 102, asks: [replacement])))
        coordinator.deliverReadyAskBanners()
        core.apply(.state(older))
        coordinator.deliverReadyAskBanners()
        #expect(withdrawn.isEmpty)

        core.apply(.state(CoreState(generation: 3, now: 104, asks: [old])))
        coordinator.deliverReadyAskBanners()
        #expect(withdrawn.isEmpty)

        core.apply(.state(CoreState(generation: 4, now: 103, asks: [old])))
        coordinator.deliverReadyAskBanners()
        #expect(withdrawn == posted.map(\.identifier))
    }

    @Test(arguments: [99.0, 101.0])
    func laterGenerationWithdrawsTheBannerAfterClockRollback(_ closingTime: Double) throws {
        let core = CoreModel()
        core.handle(.connected)
        let ask = CoreAsk(session: session, request: "request")
        core.apply(.state(CoreState(generation: 2, now: 102, asks: [ask])))
        let coordinator = EventCoordinator(core: core, hudAnchor: { nil })
        coordinator.scheduleAskBannerDeadline = { _ in Task<Void, Never> {} }
        var posted: [String] = []
        var withdrawn: [String] = []
        coordinator.bannerSink = { notification, _ in posted.append(notification.identifier) }
        coordinator.bannerWithdrawSink = { withdrawn.append($0) }
        coordinator.deliverAskBanner(banner, session: session, request: ask.request)
        let identifier = try #require(posted.first)

        core.apply(.state(CoreState(generation: 3, now: closingTime)))
        coordinator.deliverReadyAskBanners()
        #expect(withdrawn == [identifier])
    }

    @Test(arguments: [false, true])
    func newStateRetiresAnUnmatchedBanner(replaced: Bool) throws {
        let core = CoreModel()
        core.handle(.connected)
        core.apply(.state(CoreState()))
        let coordinator = EventCoordinator(core: core, hudAnchor: { nil })
        var fire: (@MainActor () -> Void)?
        coordinator.scheduleAskBannerDeadline = { deadline in
            fire = deadline
            return Task {}
        }
        var wentOut = false
        coordinator.bannerSink = { _, _ in wentOut = true }
        coordinator.deliverAskBanner(banner, session: session, request: "request-old")
        let deadline = try #require(fire)

        let asks = replaced ? [CoreAsk(session: session, request: "request-new")] : []
        core.apply(.state(CoreState(asks: asks)))
        coordinator.deliverReadyAskBanners()
        deadline()
        #expect(!wentOut)
    }

    enum Retirement: CaseIterable { case resolved, replaced, disconnected, reconnected }

    @Test(arguments: Retirement.allCases)
    func postedBannerBelongsToItsRequest(_ retirement: Retirement) throws {
        let core = CoreModel()
        core.handle(.connected)
        core.apply(.state(CoreState(asks: [CoreAsk(session: session, request: "request-new")])))
        let coordinator = EventCoordinator(core: core, hudAnchor: { nil })
        coordinator.quietWhenPaneFrontmost = { false }
        var deadlines: [@MainActor () -> Void] = []
        coordinator.scheduleAskBannerDeadline = { fire in
            deadlines.append(fire)
            return Task {}
        }
        var delivered: [String] = []
        var withdrawn: [String] = []
        coordinator.bannerSink = { banner, _ in delivered.append(banner.identifier) }
        coordinator.bannerWithdrawSink = { withdrawn.append($0) }

        coordinator.deliverAskBanner(banner, session: session, request: "request-new")
        coordinator.deliverAskBanner(banner, session: session, request: "request-old")
        try #require(deadlines.count == 2)
        deadlines[1]()
        coordinator.handle(CoreEvent(id: "resolution-old", kind: "ask_resolved",
                                     session: session, request: "request-old"))
        #expect(delivered.count == 1)
        #expect(withdrawn.isEmpty)

        switch retirement {
        case .resolved:
            coordinator.handle(CoreEvent(id: "resolution-new", kind: "ask_resolved",
                                         session: session, request: "request-new"))
        case .replaced:
            core.apply(.state(CoreState(asks: [CoreAsk(session: session, request: "request-next")])))
            coordinator.deliverReadyAskBanners()
        case .disconnected:
            core.handle(.disconnected(reason: "synthetic disconnect"))
            coordinator.reset()
        case .reconnected:
            core.handle(.disconnected(reason: "synthetic disconnect"))
            core.handle(.connected)
            core.apply(.state(CoreState(asks: [CoreAsk(session: session, request: "request-new")])))
            coordinator.deliverReadyAskBanners()
        }
        #expect(withdrawn == delivered)
    }

    private var banner: EventDelivery.Notification {
        .init(identifier: "ask:\(session)", title: "Synthetic ask", body: "Synthetic body",
              category: .ask, session: session)
    }
}
