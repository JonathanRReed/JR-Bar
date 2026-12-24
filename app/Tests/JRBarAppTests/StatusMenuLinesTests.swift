import AppKit
import Foundation
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// The status item's menu speaks the shared words: no socket text, no
/// `why` codes, and the usage figures the meters draw.
@Suite("Status menu lines")
struct StatusMenuLinesTests {
    static let now: Double = 1_790_000_000

    @MainActor @Test func menuOffersRestorationOnlyWhileAWingIsDismissed() throws {
        _ = NSApplication.shared
        let screenBar = ScreenBarController(nativeNoticesEnabled: false)
        let slot = ScreenBarWingSlot(text: "Working", provider: "codex")
        screenBar.wings = ScreenBarWings(left: slot, right: slot)
        let status = StatusItemController(desktop: DesktopServices())
        defer { status.tearDown() }
        status.canShowNotchWings = { screenBar.hasDismissedWings }
        status.onShowNotchWings = { screenBar.restoreWings() }
        let menu = status.preparedMenu()
        let item = try #require(menu.items.first { $0.title == "Show Notch Marks Again" })
        #expect(item.isHidden)

        screenBar.dismissWing(.left)
        screenBar.dismissWing(.right)
        status.menuWillOpen(menu)
        #expect(!item.isHidden && item.isEnabled)
        let action = try #require(item.action)
        #expect(NSApplication.shared.sendAction(action, to: item.target, from: item))
        #expect(!screenBar.hasDismissedWings)
        status.menuWillOpen(menu)
        #expect(item.isHidden)
    }

    @MainActor @Test func lightsLineIsWrittenWhenTheMenuOpensAndWhileItIsOpen() throws {
        _ = NSApplication.shared
        let controller = StatusItemController(desktop: DesktopServices())
        defer { controller.tearDown() }
        let menu = controller.preparedMenu()
        let line = menu.items[4]
        var reads = 0
        var light = "Lights · one"
        controller.lightsLine = { reads += 1; return light }

        for _ in 0..<30 { controller.lightsChanged() }
        #expect(reads == 0, "nobody reads a closed menu")

        light = "Lights · two"
        controller.menuWillOpen(menu)
        #expect(line.attributedTitle?.string == "Lights · two")
        light = "Lights · three"
        controller.lightsChanged()
        #expect(line.attributedTitle?.string == "Lights · three")

        controller.menuDidClose(menu)
        reads = 0
        controller.lightsChanged()
        #expect(reads == 0)
    }

    @MainActor @Test func summaryVisibilityUsesKnownCounts() throws {
        _ = NSApplication.shared
        let controller = StatusItemController(desktop: DesktopServices())
        defer { controller.tearDown() }
        let items = controller.preparedMenu().items
        try #require(items.count > 4)
        let summary = [items[1], items[2], items[4]]
        let monitor = items[3]
        func summaryVisibility() -> [Bool] { summary.map { !$0.isHidden } }

        #expect(summaryVisibility() == [false, false, false])
        #expect(monitor.attributedTitle?.string == MonitorWords.starting)

        controller.update(state: .working, detail: "2 working")
        controller.setFeed(description: "Lights · Sample")
        controller.setCore(connection: .connecting(attempt: 3), hasState: false, isLive: false,
                           supervisor: .running(pid: 123))
        #expect(summaryVisibility() == [true, true, true])
        #expect(monitor.attributedTitle?.string == MonitorWords.starting)

        controller.setCore(connection: .connecting(attempt: 3), hasState: true, isLive: false)
        #expect(summaryVisibility() == [true, true, true])
        #expect(monitor.attributedTitle?.string == MonitorWords.reconnecting + " · Last known state")
        #expect(summary[0].attributedTitle?.string == "JR-Bar · Working")
        #expect(summary[1].attributedTitle?.string.contains("2 working") == true)
        #expect(summary[2].attributedTitle?.string == "Lights · Sample")

        controller.setCore(connection: .connected, hasState: true, isLive: true)
        #expect(monitor.attributedTitle?.string == "Background service · Connected")

        controller.setCore(connection: .disconnected(reason: "synthetic disconnect"), hasState: false, isLive: false)
        #expect(summaryVisibility() == [true, true, true])
        #expect(monitor.attributedTitle?.string == MonitorWords.unavailable)
    }

    @MainActor @Test func menuKeepsTheLastCountWhenThePanelFallsBackToAnEmptyFeed() throws {
        _ = NSApplication.shared
        let core = CoreModel(socketPath: "/tmp/jrbar-status-count-unused.sock")
        let suite = ScratchDefaults.suiteName("menu-count-reconnect")
        defer { ScratchDefaults.remove(suite) }
        let panel = PanelStore(core: core, draftsDefaults: ScratchDefaults.open(suite))
        let controller = StatusItemController(desktop: DesktopServices())
        defer { controller.tearDown() }
        let items = controller.preparedMenu().items
        try #require(items.count > 4)
        let count = items[2]
        let monitor = items[3]
        func refresh() {
            controller.setCore(connection: core.connection, hasState: core.state != nil, isLive: core.isLive)
            controller.update(state: panel.aggregate, detail: panel.headerCounts)
        }

        core.handle(.connected)
        core.apply(.state(CoreState(aggregate: CoreAggregate(active: 2))))
        refresh()
        #expect(count.attributedTitle?.string == "2 working")

        core.handle(.disconnected(reason: "closed the socket"))
        refresh()
        core.handle(.connecting(attempt: 2))
        refresh()
        #expect(!count.isHidden)
        #expect(count.attributedTitle?.string == "2 working · Last known")
        #expect(monitor.attributedTitle?.string == MonitorWords.reconnecting)
        panel.fallbackDetail = "Background service quiet"
        refresh()
        #expect(count.attributedTitle?.string == "2 working · Last known")

        core.handle(.connected)
        core.apply(.state(CoreState(aggregate: CoreAggregate(active: 3))))
        refresh()
        #expect(count.attributedTitle?.string == "3 working")
        #expect(monitor.attributedTitle?.string == "Background service · Connected")
    }

    @MainActor @Test(.hangGuard) func lateFirstStateUsesTheOriginalSocket() async throws {
        let fixture = try CoreCommandReplyFixture(holdFirstState: true)
        do {
            try await fixture.start()
            let core = fixture.core
            let suite = ScratchDefaults.suiteName("late-first-state")
            defer { ScratchDefaults.remove(suite) }
            let panel = PanelStore(core: core, draftsDefaults: ScratchDefaults.open(suite))
            let pid = try #require(core.hello?.pid)
            panel.supervisorState = .running(pid: Int32(pid))
            #expect(panel.connectionTitle == MonitorWords.starting)
            fixture.replyClock.advance(by: 10)
            await drainMainQueue()
            #expect(panel.connectionTitle == "Still waiting for the background service")
            let reply = try await core.send("fixture_first_state")
            #expect(reply.ok)
            #expect(await fixture.until { core.isLive })
            #expect(panel.connectionTitle == MonitorWords.connected)
            await fixture.stop()
        } catch {
            await fixture.stop()
            throw error
        }
    }

    @Test func monitorLinesUseTheSharedWords() {
        #expect(StatusMenuLines.monitor(.connected, hasState: true) == "Background service · Connected")
        #expect(StatusMenuLines.monitor(.connected, hasState: false) == "Background service · \(MonitorWords.waiting)")
        #expect(StatusMenuLines.monitor(.connecting(attempt: 1), hasState: false) == MonitorWords.starting)
        #expect(StatusMenuLines.monitor(.connecting(attempt: 3), hasState: false) == MonitorWords.reconnecting)
        #expect(StatusMenuLines.monitor(.disconnected(reason: "connect: Connection refused"), hasState: false)
                == MonitorWords.label)
        #expect(StatusMenuLines.monitor(.idle, hasState: false) == MonitorWords.unavailable)
        #expect(StatusMenuLines.monitor(.disconnected(reason: "x"), hasState: false, supervisor: .crashed(failures: 10))
                == MonitorWords.label)
        #expect(StatusMenuLines.monitor(.disconnected(reason: "x"), hasState: false,
                                        supervisor: .backingOff(failures: 2, delay: 1.5))
                == MonitorWords.label)
        #expect(MonitorWords.menuHint(.disconnected(reason: "x"), supervisor: .backingOff(failures: 2, delay: 1.5))
                .contains("A restart is scheduled."))
    }

    @Test func aConnectionProblemDoesNotClaimTheServiceStopped() {
        #expect(StatusMenuLines.monitor(.disconnected(reason: "permission denied"), hasState: false)
                == "Background service unavailable")
    }

    @Test func occupiedSocketNamesTheOtherListenerUntilRecovery() {
        #expect(StatusMenuLines.monitor(.idle, hasState: false, supervisor: .externalDaemon)
            == "Background service unavailable")
        #expect(MonitorWords.menuHint(.idle, supervisor: .externalDaemon)
            .contains("Another process is using JR-Bar's background service socket."))
        #expect(StatusMenuLines.monitor(.connected, hasState: true, supervisor: .running(pid: 42))
            == "Background service · Connected")
    }

    @MainActor @Test func theAppWaitsForItsOwnDaemonBeforeConnecting() {
        var transitions: [String] = []
        let start = { transitions.append("connected") }
        let stop = { transitions.append("disconnected") }

        AppDelegate.updateCoreConnection(for: .idle, start: start, stop: stop)
        #expect(transitions.isEmpty)
        AppDelegate.updateCoreConnection(for: .externalDaemon, start: start, stop: stop)
        AppDelegate.updateCoreConnection(for: .running(pid: 42), start: start, stop: stop)
        #expect(transitions == ["disconnected", "connected"])
    }

    @Test func aRunningChildWithoutStateShowsStarting() {
        let refused: CoreModel.Connection = .disconnected(reason: "connect: Connection refused")
        #expect(StatusMenuLines.monitor(refused, hasState: false, supervisor: .running(pid: 123))
                == MonitorWords.starting)
    }

    @MainActor @Test func firstStateDeadlineSurvivesRetriesAndResetsForANewChild() async {
        let clock = TestReplyClock()
        let core = CoreModel(socketPath: "/tmp/jrbar-startup-unused.sock", replyClock: clock.clock)
        let suite = ScratchDefaults.suiteName("first-state")
        defer { ScratchDefaults.remove(suite) }
        let panel = PanelStore(core: core, draftsDefaults: ScratchDefaults.open(suite))
        panel.supervisorState = .running(pid: 123)
        core.handle(.connecting(attempt: 2))
        #expect(panel.connectionTitle == MonitorWords.starting)
        clock.advance(by: 9)
        await drainMainQueue()
        core.handle(.connected)
        core.handle(.stateRejected("synthetic bad frame"))
        #expect(!core.isLive)

        clock.advance(by: 1)
        await drainMainQueue()
        core.handle(.connecting(attempt: 24))
        #expect(panel.connectionTitle == "Still waiting for the background service")
        #expect(StatusMenuLines.monitor(core.connection, hasState: false,
                                        supervisor: panel.supervisorState, startup: core.supervisedStartup)
                == "Still waiting for the background service")

        core.handle(.connected)
        core.apply(.hello(CoreHello(pid: 123)))
        core.apply(.state(CoreState()))
        #expect(panel.connectionTitle == MonitorWords.connected)
        core.handle(.disconnected(reason: "synthetic disconnect"))
        core.handle(.connecting(attempt: 1))
        #expect(panel.connectionTitle == MonitorWords.reconnecting)
        #expect(panel.connectionDescription == "The connection dropped. JR-Bar is reconnecting.")

        panel.supervisorState = .running(pid: 124)
        #expect(panel.connectionTitle == MonitorWords.starting)
        core.handle(.connected)
        core.apply(.hello(CoreHello(pid: 124)))
        core.apply(.state(CoreState()))
        clock.advance(by: 10)
        await drainMainQueue()
        #expect(core.isLive)
        #expect(panel.connectionTitle == MonitorWords.connected)
    }

    @Test func noLineShowsRawText() {
        let raw = ["core closed the socket", "core sent no hello within 5 s", "Connection refused"]
        for reason in raw {
            let line = StatusMenuLines.monitor(.disconnected(reason: reason), hasState: false)
            #expect(!line.contains(reason), "\(line)")
            #expect(!line.contains("disconnected ·"))
        }
    }

    @Test func lightsSayWhatPlays() {
        let explanation = LightExplanation(why: "waiting", kind: .waiting, motion: "Amber pulse",
                                           reason: "Claude is waiting on you")
        #expect(StatusMenuLines.lights(live: true, explanation: explanation, offline: nil, refused: false)
                == "Lights · Amber pulse: Claude is waiting on you")
        #expect(StatusMenuLines.lights(live: false, explanation: nil, offline: .idleBreath, refused: true,
                                       notes: ["still under Reduce Motion"])
                == "Lights · Playing the built-in idle breath · refused a program, holding the last safe one · still under Reduce Motion")
        let offline = StatusMenuLines.lights(live: false, explanation: nil, offline: .strip, refused: false)
        #expect(!offline.contains("/"), "a feed's path never reaches the menu")
    }

    @Test func usageLinesNameTheWindowTheUseAndTheReset() {
        let utc = TimeZone(identifier: "UTC")!
        let locale = Locale(identifier: "en_US")
        var claude = CoreProviderUsage(id: "claude", windows: [
            CoreUsageWindow(name: "5h", usedPct: 42, resetsAt: Self.now + 25 * 60),
            CoreUsageWindow(name: "7d", usedPct: 18, resetsAt: Self.now + 86_400 * 3),
        ], state: "ready")
        claude.availability = "available"
        let codex = CoreProviderUsage(id: "codex", windows: [
            CoreUsageWindow(name: "5h", usedPct: 90, resetsAt: Self.now - 60),
        ], state: "ready")
        let lines = StatusMenuLines.usage([claude, codex], live: true, now: Self.now, locale: locale, timeZone: utc)
        #expect(lines.count == 2)
        #expect(lines[0].hasPrefix("Claude "))
        #expect(lines[0].contains("% used · Resets "))
        #expect(lines[1] == "Codex 5h · reset, waiting for a new reading")
        let offline = StatusMenuLines.usage([claude], live: false, now: Self.now, locale: locale, timeZone: utc)
        #expect(offline[0].hasSuffix(" · Stale"))
    }
}
