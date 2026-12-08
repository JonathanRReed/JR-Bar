import Foundation
import Testing
import JRBarTestSupport
@testable import JRBarApp
@testable import JRBarCore

@Suite("Ask notice hold", .hangGuard)
@MainActor
struct AskNoticeHoldTests {
    private static let session = "codex:synthetic"
    private static let otherSession = "claude:synthetic"

    @MainActor
    private final class Fixture {
        let core = CoreModel()
        let coordinator: EventCoordinator
        let toys: ToysStore
        var deadlines: [(delay: Duration, task: Task<Void, Never>, fire: @MainActor () -> Void)] = []
        var sounds: [String] = []
        var banners: [String] = []
        var toasts: [String] = []
        var deliveries: [String] = []
        var pulses: [Bool] = []

        init(hold: Duration? = nil) {
            if let hold {
                coordinator = EventCoordinator(core: core, askNoticeHold: hold, hudAnchor: { nil })
            } else {
                coordinator = EventCoordinator(core: core, hudAnchor: { nil })
            }
            var state = ToysState()
            state.notch = NotchSettings(enabled: true, provider: .jrbar, islandEnabled: true)
            toys = ToysStore(core: core, settings: SettingsStore(core: core), state: state,
                             cardModel: makeTestCardModel(), notchRuntimeEnabled: false,
                             nativeSourcesEnabled: false)
            toys.notch.islandVisible = true
            _ = ManualTimers.driving(toys.notch)
            coordinator.toys = toys
            coordinator.quietWhenPaneFrontmost = { false }
            coordinator.scheduleAskNoticeDeadline = { [unowned self] delay, fire in
                let task = Task<Void, Never> {}
                deadlines.append((delay, task, fire))
                return task
            }
            coordinator.scheduleAskBannerDeadline = { _ in Task {} }
            coordinator.bannerSink = { [weak self] banner, _ in self?.banners.append(banner.body) }
            coordinator.sounds.preferences = { SoundPreferences(quietOnCalls: false) }
            coordinator.sounds.playbackOverride = { [weak self] name, _ in
                { self?.sounds.append(name) }
            }
            coordinator.hud.soundEffectsAllowed = { false }
            coordinator.hud.islandPresent = { [weak self] notice in
                self?.toasts.append(notice.title)
                return true
            }
            coordinator.onStatusPulse = { [weak self] pulse in self?.pulses.append(pulse) }
            coordinator.deliveryRules = { [weak self] delivery, event in
                self?.deliveries.append(event.id)
                var delivery = delivery
                // Give the ask a toast to exercise that output too.
                if event.kind == "ask_opened" { delivery.toast = event.id }
                return delivery
            }
            core.handle(.connected)
            core.onEvent = { [weak coordinator] event in coordinator?.handle(event) }
        }

        func state(_ request: String?, other: String? = nil, quieted: Bool = false) {
            var asks: [CoreAsk] = []
            if let request {
                asks.append(CoreAsk(session: AskNoticeHoldTests.session, summary: "Synthetic ask", request: request,
                                    isQuieted: quieted))
            }
            if let other {
                asks.append(CoreAsk(session: AskNoticeHoldTests.otherSession, summary: "Synthetic ask", request: other))
            }
            core.apply(.state(CoreState(asks: asks)))
        }

        func open(_ request: String, session: String = AskNoticeHoldTests.session, eventID: String? = nil) {
            core.apply(.event(CoreEvent(id: eventID ?? request, kind: "ask_opened", session: session,
                                       sound: EventPolicy.askSound, detail: request, request: request)))
        }

        func resolve(_ request: String) {
            core.apply(.event(CoreEvent(id: "resolved-\(request)", kind: "ask_resolved",
                                       session: AskNoticeHoldTests.session, request: request)))
        }

        func stage(_ stage: Int, session: String? = AskNoticeHoldTests.session) {
            core.apply(.event(CoreEvent(id: "stage-\(stage)", kind: "escalation_stage", session: session, stage: stage)))
        }

        func expectQuiet() {
            #expect(sounds.isEmpty)
            #expect(banners.isEmpty)
            #expect(toasts.isEmpty)
            #expect(toys.notch.activeCapsule == nil)
        }
    }

    @Test func malformedRosterCannotEscalateARetainedAsk() throws {
        let fixture = Fixture()
        fixture.state("old")
        fixture.core.apply(try CoreCodec.decode(line: #"{"t":"state","v":1,"generation":2,"asks":false}"#))
        fixture.open("new")
        fixture.stage(3)
        let deadline = try #require(fixture.deadlines.first)
        deadline.fire()
        fixture.expectQuiet()
        #expect(fixture.pulses.isEmpty)
    }

    @Test func resolutionCancelsBeforeTheNextState() throws {
        let fixture = Fixture()
        fixture.open("r1")
        fixture.state("r1")
        fixture.stage(2)
        #expect(fixture.core.openAsks.first?.request == "r1")
        let deadline = try #require(fixture.deadlines.first)
        #expect(deadline.delay == .milliseconds(1_500))
        fixture.expectQuiet()
        #expect(fixture.pulses.isEmpty)
        fixture.resolve("r1")
        #expect(deadline.task.isCancelled)
        deadline.fire()
        fixture.expectQuiet()
        #expect(fixture.pulses.isEmpty)
        #expect(fixture.deliveries == ["resolved-r1"])
    }

    @Test func anOpenAskDeliversOnceAfterItsStateArrives() throws {
        let fixture = Fixture()
        fixture.open("r1")
        fixture.state("r1")
        fixture.expectQuiet()
        let deadline = try #require(fixture.deadlines.first)
        deadline.fire()
        deadline.fire()
        #expect(fixture.deliveries == ["r1"])
        #expect(fixture.sounds == [EventPolicy.askSound])
        #expect(fixture.banners == ["r1"])
        #expect(fixture.toasts == ["r1"])
        #expect(fixture.toys.notch.activeCapsule?.ask?.request == "r1")
    }

    @Test func disappearanceCancelsThroughState() async throws {
        let fixture = Fixture()
        fixture.state("r1")
        fixture.open("r1")
        let deadline = try #require(fixture.deadlines.first)
        fixture.state(nil)
        #expect(await waitForObservedState {
            fixture.core.logTail.last?.message?.hasSuffix("(notice skipped, quiet)") == true
        })
        #expect(deadline.task.isCancelled)
        deadline.fire()
        fixture.expectQuiet()
        #expect(fixture.deliveries.isEmpty)
    }

    @Test func quietingWithdrawsAndCancelsWithoutRemovingTheAsk() async throws {
        let fixture = Fixture()
        let withdrawn = TestEvents<String>()
        fixture.coordinator.askWithdrawalSink = { withdrawn.send($0) }
        fixture.state("r1")
        fixture.open("r1")
        let held = try #require(fixture.deadlines.first)
        fixture.stage(3)
        fixture.state("r1", quieted: true)
        #expect(try await withdrawn.next() == "ask:\(Self.session)")
        #expect(fixture.core.openAsks.first?.request == "r1")
        #expect(fixture.core.openAsks.first?.isQuieted == true)
        #expect(held.task.isCancelled)
        held.fire()
        fixture.expectQuiet()

        fixture.state("r1")
        fixture.open("r1", eventID: "reopened-r1")
        var pending: DispatchWorkItem?
        fixture.coordinator.sounds.scheduleBurst = { pending = $0 }
        fixture.coordinator.deliveryRules = { delivery, _ in
            var delivery = delivery
            delivery.soundRepeats = 2
            return delivery
        }
        let fresh = try #require(fixture.deadlines.last)
        fresh.fire()
        #expect(fixture.banners == ["r1"])
        #expect(fixture.toys.notch.activeCapsule?.ask?.request == "r1")
        #expect(await waitForObservedState { fixture.core.openAsks.first?.isQuieted == false })
        fixture.coordinator.reconcileQuietedAsks()
        fixture.state("r1", quieted: true)
        #expect(try await withdrawn.next() == "ask:\(Self.session)")
        try #require(pending).perform()
        #expect(fixture.sounds == [EventPolicy.askSound])
        #expect(fixture.toys.notch.activeCapsule == nil)
    }

    @Test func deadlineRequiresTheSameRequestInState() throws {
        let fixture = Fixture()
        fixture.open("r1")
        fixture.state("r2")
        let deadline = try #require(fixture.deadlines.first)
        deadline.fire()
        fixture.expectQuiet()
        #expect(fixture.deliveries.isEmpty)
    }

    @Test func aStateThatHasNotCaughtUpStillGetsTheNotice() throws {
        let fixture = Fixture()
        fixture.open("r1")
        let deadline = try #require(fixture.deadlines.first)
        deadline.fire()
        // Delivered; the banner keeps its own wait for the ask's verbs.
        #expect(fixture.deliveries == ["r1"])
        #expect(fixture.sounds == [EventPolicy.askSound])
    }

    @Test func aStateBuiltBeforeTheAskDoesNotSilenceIt() throws {
        let fixture = Fixture()
        fixture.core.apply(.event(CoreEvent(id: "r1", kind: "ask_opened", session: AskNoticeHoldTests.session,
                                             at: 1_000, sound: EventPolicy.askSound, detail: "r1", request: "r1")))
        fixture.core.apply(.state(CoreState(now: 999)))
        let deadline = try #require(fixture.deadlines.first)
        deadline.fire()
        #expect(fixture.deliveries == ["r1"])
    }

    @Test func aStateBuiltAfterTheAskWithoutItSilencesIt() throws {
        let fixture = Fixture()
        fixture.core.apply(.event(CoreEvent(id: "r1", kind: "ask_opened", session: AskNoticeHoldTests.session,
                                             at: 1_000, sound: EventPolicy.askSound, detail: "r1", request: "r1")))
        fixture.core.apply(.state(CoreState(now: 1_001)))
        let deadline = try #require(fixture.deadlines.first)
        deadline.fire()
        fixture.expectQuiet()
        #expect(fixture.deliveries.isEmpty)
    }

    @Test func replacementGetsItsOwnHold() throws {
        let fixture = Fixture()
        fixture.state("r1")
        fixture.open("r1")
        fixture.stage(2)
        fixture.open("r2")
        fixture.resolve("r1")
        fixture.state("r2")
        try #require(fixture.deadlines.count == 2)
        #expect(fixture.deadlines[0].task.isCancelled)
        fixture.deadlines[0].fire()
        fixture.expectQuiet()
        fixture.deadlines[1].fire()
        #expect(fixture.banners == ["r2"])
        #expect(fixture.toys.notch.activeCapsule?.ask?.request == "r2")
        #expect(fixture.deliveries == ["resolved-r1", "r2"])
    }

    @Test func zeroHoldDeliversImmediately() {
        let fixture = Fixture(hold: .zero)
        fixture.state("r1")
        fixture.open("r1")
        #expect(fixture.deadlines.isEmpty)
        #expect(fixture.banners == ["r1"])
        #expect(fixture.toys.notch.activeCapsule?.ask?.request == "r1")
    }

    @Test func anotherSessionKeepsItsOwnDeadline() throws {
        let fixture = Fixture()
        fixture.state("r1", other: "r2")
        fixture.open("r1")
        fixture.open("r2", session: Self.otherSession)
        fixture.resolve("r1")
        try #require(fixture.deadlines.count == 2)
        #expect(fixture.deadlines[0].task.isCancelled)
        #expect(!fixture.deadlines[1].task.isCancelled)
        fixture.deadlines[1].fire()
        #expect(fixture.banners == ["r2"])
    }

    @Test func resetCancelsTheHoldEvenIfItsStateIsStillPresent() throws {
        let fixture = Fixture()
        fixture.state("r1")
        fixture.open("r1")
        fixture.stage(2)
        let deadline = try #require(fixture.deadlines.first)
        fixture.coordinator.reset()
        #expect(deadline.task.isCancelled)
        deadline.fire()
        fixture.expectQuiet()
        #expect(fixture.deliveries.isEmpty)
    }

    @Test func latestStageFollowsTheAsk() throws {
        let fixture = Fixture()
        fixture.state("r1")
        fixture.open("r1")
        fixture.stage(1)
        fixture.stage(2)
        fixture.expectQuiet()
        #expect(fixture.pulses.isEmpty)
        let deadline = try #require(fixture.deadlines.first)
        deadline.fire()
        #expect(fixture.pulses == [true])
        #expect(fixture.deliveries == ["r1", "stage-2"])
    }

    @Test func aNewerGlobalStageSupersedesTheHeldStage() throws {
        let fixture = Fixture()
        fixture.state("r1")
        fixture.open("r1")
        fixture.stage(2)
        fixture.stage(0, session: nil)
        #expect(fixture.deliveries == ["stage-0"])
        let deadline = try #require(fixture.deadlines.first)
        deadline.fire()
        #expect(fixture.pulses.isEmpty)
        #expect(fixture.deliveries == ["stage-0", "r1"])
    }
}
