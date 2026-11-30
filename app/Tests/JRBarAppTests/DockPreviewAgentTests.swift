import AppKit
import Foundation
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// The Dock preview's agent half: which card hosts which session, what
/// Close all may touch, and the refusals of the desk its ask rows
/// answer through.
@Suite(.hangGuard)
@MainActor
struct DockPreviewAgentTests {
    static let ghostty = "com.mitchellh.ghostty"

    private func session(_ id: String, label: String, waiting: Bool = false,
                         answerable: Bool? = nil, host: String = ghostty) -> CoreSession {
        CoreSession(id: "claude:session:\(id)", provider: "claude", label: label,
                    mode: waiting ? "waiting" : "working",
                    ask: waiting ? CoreAsk(summary: "Allow Bash?", answerable: answerable) : nil,
                    terminal: CoreTerminal(app: "Ghostty", bundleId: host))
    }

    private func window(_ id: Int, _ title: String) -> DockPreviewWindow {
        DockPreviewWindow(id: id, title: title, minimized: false, fullScreen: nil,
                          frame: nil, thumbnail: nil, element: nil)
    }

    @Test("cards take their exclusive session; the app lists every live one, waiting first")
    func agentMap() {
        let marks = DockAgentMark.marks(from: [
            session("a", label: "Build the thing"),
            session("b", label: "Answer me", waiting: true),
            session("c", label: "Elsewhere", host: "com.apple.Terminal"),
        ])
        let map = DockEnhanceMath.agentMap(
            windows: [window(1, "✳ Build the thing"), window(2, "zsh")],
            bundleID: Self.ghostty, marks: marks)
        #expect(map.cards[1]?.label == "Build the thing")
        #expect(map.cards[2] == nil)
        #expect(map.app.map(\.label) == ["Answer me", "Build the thing"],
                "the unmatched waiting session still counts for the header and its ask row")
        let none = DockEnhanceMath.agentMap(windows: [window(1, "x")], bundleID: nil, marks: marks)
        #expect(none.cards.isEmpty && none.app.isEmpty)
    }

    @Test("one Claude card that is not Claude's only window takes no session; the header still counts it")
    func soleCardNotSoleWindow() {
        let claude = DockAgentMatch.appHostedBundleIDs.first { $0.contains("claude") } ?? ""
        let marks = DockAgentMark.marks(from: [
            session("ask", label: "Asker", waiting: true, host: claude),
            session("work", label: "Build the sample", host: claude),
        ])
        let cards = [window(1, "Claude")]
        let sole = DockEnhanceMath.agentMap(windows: cards, bundleID: claude, marks: marks)
        #expect(sole.cards[1]?.label == "Asker", "Claude's only window carries its waiting session")
        let elsewhere = DockEnhanceMath.agentMap(windows: cards, bundleID: claude, marks: marks,
                                                 soleAppWindows: false)
        #expect(elsewhere.cards.isEmpty,
                "a second window on another display or Space leaves nothing to say which holds the ask")
        #expect(elsewhere.app.map(\.label) == ["Asker", "Build the sample"],
                "the waiting session still counts for the header and its ask row")
    }

    @Test("close all keeps the windows a live agent runs in")
    func closeAllSkipsAgents() {
        let marks = DockAgentMark.marks(from: [session("a", label: "Build the thing")])
        let windows = [window(1, "Build the thing"), window(2, "zsh"), window(3, "vim")]
        let agents = DockEnhanceMath.agentMap(windows: windows, bundleID: Self.ghostty, marks: marks).cards
        let split = DockEnhanceMath.closable(windows, agents: agents)
        #expect(split.close.map(\.id) == [2, 3])
        #expect(split.keep.map(\.id) == [1])
    }

    @Test("an embedded ask learns its session; a pinned one wins for its episode id")
    func asksKnowTheirSession() {
        let embedded = DockAgentMark.marks(from: [session("a", label: "Asker", waiting: true)])[0]
        #expect(embedded.ask?.session == "claude:session:a")
        let pinned = CoreAsk(session: "claude:session:a", summary: "Pinned", request: "request:v1:x")
        let withPin = DockAgentMark.marks(from: [session("a", label: "Asker", waiting: true)],
                                          asks: [pinned])[0]
        #expect(withPin.ask?.request == "request:v1:x")
    }

    @Test("a preview's Approve reports the desk's verdict from the daemon, never a guessed success")
    func answerPath() async {
        let ask = CoreAsk(session: "claude:session:a", summary: "?", request: "r1")
        var sent: [(String, AskVerdict, String?)] = []
        let desk = AskAnswerDesk(send: { session, verdict, request in
            sent.append((session, verdict, request))
            return CoreReply(id: "1", ok: true)
        })
        let ok = await desk.answer(ask, .approve)
        #expect(ok.ok && ok.line == "Approved")
        #expect(sent.count == 1 && sent[0].0 == "claude:session:a" && sent[0].1 == .approve && sent[0].2 == "r1")
        desk.send = { _, _, _ in
            CoreReply(id: "2", ok: false, error: CoreReplyError(code: "stale_request", message: "The ask moved on"))
        }
        let refused = await desk.answer(ask, .deny)
        #expect(!refused.ok && refused.line == "That request changed — nothing was sent")
        desk.send = { _, _, _ in throw CoreClientError.notConnected }
        let down = await desk.answer(ask, .approve)
        #expect(!down.ok && down.line == NotchAskRefusal.unreachable)
        #expect(desk.note(for: "claude:session:a")?.refused == true,
                "the row's line says the ask is still open")
    }

    @Test("the locator finds the one window hosting a session, and nothing when two claim it")
    func locator() {
        let marks = DockAgentMark.marks(from: [
            session("a", label: "Ship the dock"), session("b", label: "Write docs"),
        ])
        func item(_ id: String, _ title: String) -> SwitcherItem {
            SwitcherItem(id: id, pid: 7, appName: "Ghostty", icon: nil, title: title,
                         minimized: false, onScreen: id != "off", element: nil, windowID: 1)
        }
        let items = [item("w1", "zsh"), item("off", "✳ Ship the dock"), item("w3", "Write docs")]
        let hit = SessionWindowLocator.locate(sessionID: "claude:session:a", marks: marks,
                                              items: items, bundleID: { _ in Self.ghostty })
        #expect(hit?.id == "off", "a window on another Space is still found by its title")
        #expect(SessionWindowLocator.locate(sessionID: "claude:session:b", marks: marks,
                                            items: items, bundleID: { _ in Self.ghostty })?.id == "w3")
        let twins = [item("x", "Write docs"), item("y", "Write docs")]
        #expect(SessionWindowLocator.locate(sessionID: "claude:session:b", marks: marks,
                                            items: twins, bundleID: { _ in Self.ghostty }) == nil,
                "two windows claim it — the caller falls back to open_session")
        #expect(SessionWindowLocator.locate(sessionID: "claude:session:zzz", marks: marks,
                                            items: items, bundleID: { _ in Self.ghostty }) == nil)
    }

    @Test("no running host, no search: both raises answer notFound without reading a window")
    func locatorWithoutHosts() async {
        // A terminal nobody runs: the hosts list is empty, so neither the
        // synchronous raise nor the worker's ever lists a window.
        let marks = DockAgentMark.marks(from: [session("a", label: "Ship the dock",
                                                       host: "com.example.jrbar.absent-terminal")])
        #expect(SessionWindowLocator.hosts(sessionID: "claude:session:a", marks: marks).isEmpty)
        #expect(SessionWindowLocator.hosts(sessionID: "claude:session:zzz", marks: marks).isEmpty)
        let landed = SessionWindowLocator.land(sessionID: "claude:session:a", marks: marks, hosts: [])
        #expect(landed.outcome == .notFound && landed.pid == nil, "nothing to activate either")
        // A synchronous context picks the synchronous raise.
        func raiseNow(_ id: String) -> SessionWindowLocator.Outcome {
            SessionWindowLocator.raise(sessionID: id, marks: marks)
        }
        #expect(raiseNow("claude:session:a") == .notFound)
        #expect(await SessionWindowLocator.raise(sessionID: "claude:session:a", marks: marks) == .notFound)
        #expect(await SessionWindowLocator.raise(sessionID: "claude:session:zzz", marks: marks) == .notFound)
    }

    @Test("a live refresh keeps surviving cards' ids and stills and adds newcomers")
    func liveMerge() {
        let still = NSImage(size: NSSize(width: 4, height: 4))
        var a = DockPreviewWindow(id: 101, title: "Old title", minimized: false, fullScreen: nil,
                                  frame: nil, thumbnail: still, element: nil, windowID: 1)
        a.thumbnail = still
        let b = DockPreviewWindow(id: 102, title: "Closed", minimized: false, fullScreen: nil,
                                  frame: nil, thumbnail: nil, element: nil, windowID: 2)
        let fresh = [
            DockPreviewWindow(id: 900, title: "New title", minimized: true, fullScreen: nil,
                              frame: nil, thumbnail: nil, element: nil, windowID: 1),
            DockPreviewWindow(id: 901, title: "Brand new", minimized: false, fullScreen: nil,
                              frame: nil, thumbnail: nil, element: nil, windowID: 3),
        ]
        let merged = DockEnhanceMath.mergeWindows(old: [a, b], new: fresh)
        #expect(merged.map(\.id) == [101, 901], "the survivor keeps its card id; the closed one leaves")
        #expect(merged[0].title == "New title" && merged[0].minimized, "its state is the new truth")
        #expect(merged[0].thumbnail === still, "its still survives the refresh")
        #expect(DockEnhanceMath.cardsDiffer([a, b], merged))
        #expect(!DockEnhanceMath.cardsDiffer(merged, merged), "a no-op burst re-lays out nothing")
        let titleless = DockPreviewWindow(id: 5, title: "x", minimized: false, fullScreen: nil,
                                          frame: nil, thumbnail: nil, element: nil)
        #expect(!DockEnhanceMath.sameWindow(titleless, titleless),
                "with no id and no element, nothing proves two rows are one window")
    }

    @Test("a read that got no answer keeps the open cards; a genuinely empty one still empties them")
    func unansweredRefreshKeepsTheCards() {
        let still = NSImage(size: NSSize(width: 4, height: 4))
        let open = [
            DockPreviewWindow(id: 101, title: "Busy", minimized: false, fullScreen: nil,
                              frame: nil, thumbnail: still, element: nil, windowID: 1),
            DockPreviewWindow(id: 102, title: "Other", minimized: false, fullScreen: nil,
                              frame: nil, thumbnail: nil, element: nil, windowID: 2),
        ]
        let unresponsive = DockPreviewRead.refreshedCards(old: open, reading: .unresponsive)
        #expect(unresponsive.map(\.id) == [101, 102], "a hung app is no news: never []")
        #expect(unresponsive[0].thumbnail === still)
        let resting = DockPreviewRead.refreshedCards(old: open, reading: .skipped)
        #expect(resting.map(\.id) == [101, 102])
        #expect(!DockEnhanceMath.cardsDiffer(open, unresponsive), "so the refresh does nothing")
        let empty = DockPreviewRead.refreshedCards(old: open, reading: .windows([]))
        #expect(empty.isEmpty, "the last window closed elsewhere still hides the panel")
        let fresh = DockPreviewWindow(id: 900, title: "Renamed", minimized: false, fullScreen: nil,
                                      frame: nil, thumbnail: nil, element: nil, windowID: 1)
        let merged = DockPreviewRead.refreshedCards(old: open, reading: .windows([fresh])) { $0 }
        #expect(merged.map(\.id) == [101], "an answer merges: the survivor keeps its card id")
        #expect(merged[0].title == "Renamed")
        let narrowed = DockPreviewRead.refreshedCards(old: open, reading: .windows([fresh])) { _ in [] }
        #expect(narrowed.isEmpty, "the display filter applies to an answer")
    }

    @Test("a retitle alone asks for no stills; a newcomer or a window back from the Dock does")
    func liveStills() {
        let still = NSImage(size: NSSize(width: 4, height: 4))
        func card(_ id: Int, _ title: String, minimized: Bool = false, still: NSImage? = nil) -> DockPreviewWindow {
            DockPreviewWindow(id: id, title: title, minimized: minimized, fullScreen: nil,
                              frame: nil, thumbnail: still, element: nil, windowID: CGWindowID(id))
        }
        let parked = card(2, "Notes", minimized: true)
        let old = [card(1, "⠂ Claude", still: still), parked]
        #expect(!DockEnhanceMath.wantsStills(old: old, new: [card(1, "⠐ Claude", still: still), parked]),
                "a spinner retitle is a re-list, not a capture")
        #expect(!DockEnhanceMath.wantsStills(old: old, new: [card(1, "⠐ Claude", still: still),
                                                            card(2, "Notes (edited)", minimized: true)]),
                "a minimized card with no still already had its pass")
        #expect(DockEnhanceMath.wantsStills(old: old, new: old + [card(3, "New")]))
        #expect(DockEnhanceMath.wantsStills(old: old, new: [old[0], card(2, "Notes")]),
                "a window back from the Dock can be captured now")
    }

    @Test("a burst's refresh waits for the settle but never past the max wait")
    func observerMaxWait() {
        let debounce = DockWindowObserver.debounce, maxWait = DockWindowObserver.maxWait
        #expect(DockWindowObserver.delay(now: 10, burstStart: 10) == debounce)
        #expect(DockWindowObserver.delay(now: 10.2, burstStart: 10) == debounce)
        #expect(abs(DockWindowObserver.delay(now: 10.4, burstStart: 10) - (maxWait - 0.4)) < 1e-9,
                "the settle is cut short so the burst refreshes by its max wait")
        #expect(DockWindowObserver.delay(now: 10.9, burstStart: 10) == 0)
        #expect(maxWait > debounce && maxWait <= 0.5)
    }

    @Test("a spinner's retitles, faster than the settle, still refresh while they keep coming")
    func observerBurstRefreshes() throws {
        let observer = DockWindowObserver()
        // The settle and the burst clock on a hand-cranked pair: a spinner
        // retitling every 40 ms for two seconds, stepped exactly, so a
        // crowded main queue can neither stretch the burst nor starve it.
        let timers = ManualTimers()
        observer.timer = { delay, work in timers.arm(delay, work) }
        observer.uptime = { timers.now }
        var changes: [TimeInterval] = []
        observer.onChange = { changes.append(timers.now) }
        for _ in 0..<50 {
            observer.fire()
            timers.advance(by: 0.04)
        }
        // A trailing-only settle never fires while the fires keep coming.
        let first = try #require(changes.first, "a trailing-only settle never fired while the title kept spinning")
        #expect(first <= DockWindowObserver.maxWait + 1e-9, "the burst refreshed by its max wait")
        #expect(changes.count >= 3, "a burst that keeps going keeps refreshing, about twice a second")
        #expect(zip(changes, changes.dropFirst()).allSatisfy { $1 - $0 <= DockWindowObserver.maxWait + 0.04 + 1e-9 })
        // When the spinner stops, the settle lands once and nothing follows.
        timers.advance(by: 1)
        let settled = changes.count
        timers.advance(by: 5)
        #expect(changes.count == settled)
        #expect(timers.live == 0)
        observer.stop()
    }

    @Test("stopping the live watch forgets the app")
    func observerStops() {
        let observer = DockWindowObserver()
        observer.observe(pid: ProcessInfo.processInfo.processIdentifier, windows: [])
        observer.stop()
        #expect(observer.pid == nil)
    }

    @Test("an ask the daemon can't type into, or one with no session, never sends")
    func answerRefusals() async {
        var calls = 0
        let desk = AskAnswerDesk(send: { _, _, _ in
            calls += 1
            return CoreReply(id: "x", ok: true)
        })
        let sealed = CoreAsk(session: "claude:session:a", answerable: false)
        #expect(await desk.answer(sealed, .approve).line == "Answer this one in the session's window")
        #expect(await desk.answer(sealed, .deny).line == "Answer this one in the session's window")
        #expect(await desk.answer(CoreAsk(), .approve).line == "This ask has no session left to answer")
        let remote = CoreAsk(session: "remote:studio:claude:session:a")
        #expect(await desk.answer(remote, .approve).line == "Runs on studio — answer it there")
        #expect(calls == 0)
    }

    @Test("a still taken before the agent asked or moved on is stale — the daemon sets the cadence")
    func stillTagFollowsTheAgent() {
        let working = DockAgentMark.marks(from: [session("a", label: "Build")])[0]
        let waiting = DockAgentMark.marks(from: [session("a", label: "Build", waiting: true)])[0]
        let again = DockAgentMark.marks(from: [session("a", label: "Build")])[0]
        #expect(working.stillTag != waiting.stillTag, "an ask opening re-takes the still")
        #expect(working.stillTag == again.stillTag, "the same state keeps the cache")
        #expect(DockThumbnailer.cacheServes(age: 10, maxAge: DockThumbnailer.captureLifetime,
                                            cachedTag: working.stillTag, tag: working.stillTag))
        #expect(!DockThumbnailer.cacheServes(age: 10, maxAge: DockThumbnailer.captureLifetime,
                                             cachedTag: working.stillTag, tag: waiting.stillTag))
        #expect(!DockThumbnailer.cacheServes(age: 31, maxAge: DockThumbnailer.captureLifetime,
                                             cachedTag: nil, tag: nil), "past the half minute, always")
        #expect(DockThumbnailer.cacheServes(age: 3, maxAge: DockThumbnailer.captureLifetime,
                                            cachedTag: nil, tag: nil))
    }

    @Test("the live card plays only when asked for, on a card that carries stills")
    func liveCardGate() {
        func live(_ liveCard: Bool = true, thumbnails: Bool = true, granted: Bool = true,
                  compact: Bool = false, minimized: Bool = false, offscreen: Bool = false) -> Bool {
            DockEnhanceMath.streamsLive(liveCard: liveCard, thumbnails: thumbnails, granted: granted,
                                        compact: compact, minimized: minimized, offscreen: offscreen)
        }
        #expect(live())
        #expect(!live(false), "off by default — the recording dot stays off")
        #expect(!live(thumbnails: false))
        #expect(!live(granted: false))
        #expect(!live(compact: true), "the compact list never captures")
        #expect(!live(minimized: true), "a minimized window only when every window is captured")
        #expect(live(minimized: true, offscreen: true))
        #expect(DockLiveStill.framesPerSecond <= 10, "a thumbnail, not a video call")
    }

    @Test("a live card that couldn't start forgets its window, so the next hover tries again")
    func liveStillRetries() async throws {
        let live = DockLiveStill()
        var asked = 0
        let lookedUp = TestEvents<Void>()
        live.lookup = { _, _ in
            asked += 1
            lookedUp.send(())
            return nil
        }
        live.start(windowID: 42, pid: 1)
        #expect(live.windowID == 42, "the window is claimed while the start resolves")
        _ = try await lookedUp.next()
        #expect(await waitForObservedState { live.windowID == nil })
        #expect(live.windowID == nil, "no such window: nothing is streaming")
        live.start(windowID: 42, pid: 1)
        _ = try await lookedUp.next()
        #expect(asked == 2, "the same card hovered again asks again")
        live.stop()
    }

    @Test("a hovered card re-takes only an aged or out-of-date still, never a missing one")
    func hoverRefresh() {
        #expect(!DockThumbnailer.wantsHoverRefresh(hasStill: false, age: nil, cachedTag: nil, tag: nil),
                "a card with no still is the first pass's job")
        #expect(!DockThumbnailer.wantsHoverRefresh(hasStill: true, age: 2, cachedTag: nil, tag: nil),
                "a fresh glance keeps its still — no extra recording-dot blink")
        #expect(DockThumbnailer.wantsHoverRefresh(hasStill: true, age: 6, cachedTag: nil, tag: nil))
        #expect(DockThumbnailer.wantsHoverRefresh(hasStill: true, age: nil, cachedTag: nil, tag: nil),
                "a still whose cache entry lapsed is at least half a minute old")
        #expect(DockThumbnailer.wantsHoverRefresh(hasStill: true, age: 1, cachedTag: "a|working", tag: "a|waiting"))
    }

    @Test("the compact list keeps a mark or state column any row needs, for every row")
    func compactColumns() {
        let marks = DockAgentMark.marks(from: [session("a", label: "Build the thing")])
        var parked = window(3, "vim")
        parked.minimized = true
        let plain = [window(1, "zsh"), window(2, "htop")]
        #expect(DockCompactColumns.of(plain, agents: [:]) == DockCompactColumns(),
                "nothing to mark, no indent")
        #expect(DockCompactColumns.of(plain + [parked], agents: [1: marks[0]])
                == DockCompactColumns(mark: true, state: true))
        var full = window(4, "Keynote")
        full.fullScreen = true
        #expect(DockCompactColumns.of(plain + [full], agents: [:]) == DockCompactColumns(state: true))
    }
}
