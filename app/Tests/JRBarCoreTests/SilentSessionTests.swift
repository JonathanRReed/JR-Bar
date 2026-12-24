import Foundation
import Testing
@testable import JRBarCore

@Suite("Silent sessions")
struct SilentSessionTests {
    private static let now = Date(timeIntervalSince1970: 1_800_000_000)

    private static func session(_ id: String = "claude:run", quietFor seconds: Double, quiet: Bool = true,
                                kind: String = "main", parent: String? = nil) -> CoreSession {
        let signal = now.timeIntervalSince1970 - seconds
        return CoreSession(id: id, provider: "claude", kind: kind, parent: parent, label: id, mode: "working",
                           since: signal, updatedAt: signal, event: "PostToolUse", quiet: quiet)
    }

    @Test("the daemon's word decides, however long the silence")
    func daemonDecides() throws {
        #expect(SilentSession.silence(of: Self.session(quietFor: 5280, quiet: false), now: Self.now) == nil)
        #expect(SilentSession.silence(of: Self.session(quietFor: 5280), now: Self.now) == 5280)
        let row = #"{"id":"claude:run","provider":"claude","mode":"working","lifecycle":"active","quiet":true}"#
        let decoded = try JSONDecoder().decode(CoreSession.self, from: Data(row.utf8))
        #expect(decoded.quiet)
        #expect(SessionActivity.reduce(decoded) == .idle)
        var older = decoded
        older.quiet = false
        #expect(SessionActivity.reduce(older) == .working)
    }

    @Test("each quiet stretch is said once, and again only after the session speaks")
    func watcherSaysEachStretchOnce() {
        var watcher = SilentSessionWatcher()
        let quiet = Self.session(quietFor: 700)
        let first = watcher.observe([quiet], now: Self.now)
        #expect(first.count == 1)
        #expect(first.first?.session == "claude:run")
        #expect(SilentSessionWatcher.title(first[0]) == "Claude session has been silent for 11m 40s")
        // Same stretch (the same last signal), a minute later: nothing more.
        #expect(watcher.observe([quiet], now: Self.now.addingTimeInterval(60)).isEmpty)
        // It speaks (a fresh last signal), then goes quiet again: a new stretch.
        let spoke = Self.session(quietFor: 0, quiet: false)
        #expect(watcher.observe([spoke], now: Self.now).isEmpty)
        var again = spoke
        again.quiet = true
        #expect(watcher.observe([again], now: Self.now.addingTimeInterval(2000)).count == 1)
    }

    @Test("workers, remote rows and open tools are never announced")
    func watcherSkips() {
        var watcher = SilentSessionWatcher()
        let worker = Self.session("claude:w", quietFor: 3600, kind: "worker", parent: "claude:run")
        let building = Self.session("claude:b", quietFor: 3600, quiet: false)
        let remote = Self.session("remote:studio:claude:x", quietFor: 3600)
        #expect(watcher.observe([worker, building, remote], now: Self.now).isEmpty)
    }

    @Test("a muted session is left unsaid and is said once the mute ends")
    func watcherHoldsForMuted() {
        var watcher = SilentSessionWatcher()
        let quiet = Self.session(quietFor: 900)
        #expect(watcher.observe([quiet], now: Self.now, muted: { _ in true }).isEmpty)
        #expect(watcher.observe([quiet], now: Self.now.addingTimeInterval(30), muted: { _ in false }).count == 1)
    }

    @Test("a session that goes away is forgotten")
    func watcherForgets() {
        var watcher = SilentSessionWatcher()
        _ = watcher.observe([Self.session(quietFor: 900)], now: Self.now)
        _ = watcher.observe([], now: Self.now.addingTimeInterval(10))
        #expect(watcher.observe([Self.session(quietFor: 900)], now: Self.now.addingTimeInterval(20)).count == 1)
    }

    @Test("quiet's hold applies: only an everything level admits the banner")
    func bannerHeldByQuiet() {
        let notice = SilentSessionWatcher.Notice(session: "claude:run", label: "jr-bar", seconds: 720)
        #expect(SilentSessionWatcher.banner(for: notice, focus: nil)?.title == "jr-bar has been silent for 12m")
        #expect(SilentSessionWatcher.banner(for: notice, focus: CoreFocus(mode: "normal"))?.session == "claude:run")
        #expect(SilentSessionWatcher.banner(for: notice, focus: CoreFocus(mode: "mute")) == nil)
        #expect(SilentSessionWatcher.banner(for: notice, focus: CoreFocus(mode: "dark")) == nil)
    }
}
