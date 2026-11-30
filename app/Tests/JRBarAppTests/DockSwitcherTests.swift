import AppKit
import ApplicationServices
import Foundation
import JRBarTestSupport
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// The ⌥⇥ switcher's pure half: the CGWindow/AX merge, the recency
/// order, and the selection walk.
struct DockSwitcherTests {
    @Test("switcher exclusions follow a relaunched app and preserve apps with no bundle id")
    func excludedAppsResolveByBundleID() {
        let apps: [pid_t: String?] = [100: "test.remote", 200: "test.editor", 300: nil, 400: "test.remote"]
        let excluded = DockSwitcherList.excludedPIDs(apps, bundleIDs: ["test.remote"], bundleID: { $0 })
        #expect(excluded == [100, 400])
        #expect(DockSwitcherList.excludedPIDs(apps, bundleIDs: [], bundleID: { $0 }).isEmpty)
    }

    @Test("excluded apps never enter the on-screen, minimized or other-Space merge")
    func excludedWindowsAreNotReadOrMerged() {
        let rows = [row(pid: 100, wid: 1, title: "Excluded"), row(pid: 200, wid: 2, title: "Editor")]
        var off = row(pid: 100, wid: 3, title: "Minimized")
        off.onScreen = false
        var readPIDs: [pid_t] = []
        let items = DockSwitcherList.order(rows: rows, offRows: [off], excludedPIDs: [100], windowsForApp: { pid in
            readPIDs.append(pid)
            return pid == 100 ? [self.window(id: 9, title: "Other Space")] : []
        }, appName: { "App\($0)" }, icon: { _ in nil })
        #expect(readPIDs == [200])
        #expect(items.map(\.pid) == [200])
        #expect(items.map(\.title) == ["Editor"])
    }

    @Test("a filter changed while an async AX read was out applies when the merge lands")
    func latestExclusionsFilterLateAXWindows() {
        let apps: [pid_t: String] = [100: "test.remote", 200: "test.editor"]
        let readExclusions = DockSwitcherList.excludedPIDs(apps, bundleIDs: [], bundleID: { $0 })
        #expect(readExclusions.isEmpty)
        let landedExclusions = DockSwitcherList.excludedPIDs(apps, bundleIDs: ["test.remote"], bundleID: { $0 })
        let items = DockSwitcherList.order(rows: [row(pid: 100, wid: 1), row(pid: 200, wid: 2)],
            excludedPIDs: landedExclusions,
            windowsForApp: { pid in [self.window(id: Int(pid), title: "Window")] },
            appName: { "App\($0)" }, icon: { _ in nil })
        #expect(!items.isEmpty)
        #expect(items.allSatisfy { $0.pid == 200 })
    }

    @Test("excluded apps do not return as windowless cards")
    func windowlessAppsRespectExclusions() {
        let items = DockSwitcherList.windowlessItems(
            apps: [(pid: 100, name: "Remote", icon: nil), (pid: 200, name: "Editor", icon: nil),
                   (pid: 300, name: "Notes", icon: nil)], listed: [300], excludedPIDs: [100])
        #expect(items.map(\.pid) == [200])
        #expect(items[0].windowless)
    }


    private func row(pid: pid_t, wid: CGWindowID, title: String = "",
                     x: CGFloat = 0, y: CGFloat = 0,
                     w: CGFloat = 800, h: CGFloat = 600) -> SwitcherWindowRow {
        SwitcherWindowRow(pid: pid, windowID: wid, title: title,
                          bounds: CGRect(x: x, y: y, width: w, height: h))
    }

    private func window(id: Int, title: String, minimized: Bool = false,
                        frame: CGRect? = nil) -> DockPreviewWindow {
        DockPreviewWindow(id: id, title: title, minimized: minimized,
                          fullScreen: nil, frame: frame, thumbnail: nil, element: nil)
    }

    private struct FakeApp: DockRunningApp, Equatable {
        let processIdentifier: pid_t
        var isTerminated = false
        var name = ""
    }

    @Test("two quit apps both read pid -1: the index drops them instead of trapping on the repeat")
    func indexSurvivesQuitApps() {
        // A quit app's object lingers for a turn and reads pid -1; two of
        // them in one list were a duplicate key for `uniqueKeysWithValues`.
        let apps = [
            FakeApp(processIdentifier: 410, name: "Notes"),
            FakeApp(processIdentifier: -1, isTerminated: true, name: "Quit one"),
            FakeApp(processIdentifier: 722, name: "Mail"),
            FakeApp(processIdentifier: -1, isTerminated: true, name: "Quit two"),
        ]
        let byPID = DockSwitcherList.appsByPID(apps)
        #expect(byPID.keys.sorted() == [410, 722])
        #expect(byPID[410]?.name == "Notes" && byPID[722]?.name == "Mail")
        #expect(byPID[-1] == nil)
    }

    @Test("an object that quit between the filter and the read cannot repeat a key either")
    func indexDropsATerminatedAppThatStillHasAPid() {
        let apps = [
            FakeApp(processIdentifier: 410, isTerminated: true, name: "Quit, pid not yet cleared"),
            FakeApp(processIdentifier: 410, name: "Relaunched"),
            FakeApp(processIdentifier: 900, name: "First"),
            FakeApp(processIdentifier: 900, name: "Second"),
            FakeApp(processIdentifier: 0, name: "No pid"),
        ]
        let byPID = DockSwitcherList.appsByPID(apps)
        #expect(byPID.keys.sorted() == [410, 900])
        #expect(byPID[410]?.name == "Relaunched", "the quit object is not the owner")
        #expect(byPID[900]?.name == "First", "a repeat keeps the first object")
    }

    @Test("an ordinary list is indexed as it always was")
    func indexOfLiveAppsIsUnchanged() {
        let apps = (1...5).map { FakeApp(processIdentifier: pid_t($0 * 100), name: "App\($0)") }
        let byPID = DockSwitcherList.appsByPID(apps)
        #expect(byPID.count == 5)
        for app in apps { #expect(byPID[app.processIdentifier] == app) }
        #expect(DockSwitcherList.appsByPID([FakeApp]()).isEmpty)
    }

    @Test("on-screen windows lead in z-order, AX leftovers follow by app recency")
    func ordering() {
        let rows = [
            row(pid: 1, wid: 10, title: "Front", x: 100, y: 100),
            row(pid: 2, wid: 20, title: "Second", x: 200, y: 200),
        ]
        let windows: [pid_t: [DockPreviewWindow]] = [
            1: [window(id: 0, title: "Front", frame: CGRect(x: 100, y: 100, width: 800, height: 600)),
                window(id: 1, title: "Minimized", minimized: true)],
            2: [window(id: 0, title: "Second", frame: CGRect(x: 200, y: 200, width: 800, height: 600))],
        ]
        let items = DockSwitcherList.order(
            rows: rows,
            windowsForApp: { windows[$0] ?? [] },
            appName: { "App\($0)" },
            icon: { _ in nil })
        #expect(items.map(\.title) == ["Front", "Second", "Minimized"])
        #expect(items[2].minimized && !items[2].onScreen)
        // The AX match carries the element for the raise.
        #expect(items[0].element == nil && items[0].windowID == 10)
    }

    @Test("a CGWindow with no AX twin still lists — with the CG title")
    func unmatchedRow() {
        let rows = [row(pid: 7, wid: 42, title: "AX-less")]
        let items = DockSwitcherList.order(
            rows: rows, windowsForApp: { _ in [] },
            appName: { _ in "Ghost" }, icon: { _ in nil })
        #expect(items.count == 1)
        #expect(items[0].title == "AX-less")
        #expect(items[0].element == nil)
    }

    @Test("frame matches before title — two same-named windows split by geometry")
    func frameFirst() {
        let rows = [row(pid: 3, wid: 30, title: "Doc", x: 50, y: 50)]
        let windows: [pid_t: [DockPreviewWindow]] = [
            3: [window(id: 0, title: "Doc", frame: CGRect(x: 900, y: 900, width: 800, height: 600)),
                window(id: 1, title: "Doc", frame: CGRect(x: 50, y: 50, width: 800, height: 600))],
        ]
        let items = DockSwitcherList.order(
            rows: rows, windowsForApp: { windows[$0] ?? [] },
            appName: { _ in "Editor" }, icon: { _ in nil })
        // The frame-matched twin took the on-screen slot; the other
        // window follows in the AX leftover run.
        #expect(items.map(\.title) == ["Doc", "Doc"])
        #expect(items[1].onScreen == false)
    }

    @Test("an all-minimized app still fetches its AX pool — leftover windows list and the row takes the element's truth")
    func offScreenOnlyFetch() {
        // Nothing on-screen for pid 9: the only row is a minimized one.
        // The unmatched pool must be fetched here or every row lands
        // elementless and commit can only activate, never restore.
        let items = DockSwitcherList.order(
            rows: [],
            offRows: [row(pid: 9, wid: 90, title: "Doc")],
            windowsForApp: { _ in
                [window(id: 0, title: "Doc"),          // the row's twin — AX says not minimized
                 window(id: 1, title: "Second")]       // unmatched — must still list
            },
            appName: { _ in "Editor" }, icon: { _ in nil })
        #expect(items.count == 2)
        // The hit's `minimized` wins over the row's assumed true.
        #expect(items[0].title == "Doc" && items[0].minimized == false)
        #expect(items[1].title == "Second" && items[1].onScreen == false)
    }

    @Test("the pick starts on the second window — back to what I was in")
    func initialSelection() {
        var model = SwitcherModel()
        model.open(with: (0..<3).map {
            SwitcherItem(id: "i\($0)", pid: 1, appName: "A", icon: nil,
                         title: "W\($0)", minimized: false, onScreen: true,
                         element: nil, windowID: nil)
        })
        #expect(model.selection == 1)
        model.open(with: [SwitcherItem(id: "only", pid: 1, appName: "A", icon: nil,
                                     title: "W", minimized: false, onScreen: true,
                                     element: nil, windowID: nil)])
        #expect(model.selection == 0)
    }

    @Test("Tab walks forward, ⇧Tab back, both wrap")
    func wrapAround() {
        var model = SwitcherModel()
        model.open(with: (0..<4).map {
            SwitcherItem(id: "i\($0)", pid: 1, appName: "A", icon: nil,
                         title: "W\($0)", minimized: false, onScreen: true,
                         element: nil, windowID: nil)
        })
        #expect(model.selection == 1)
        model.advance(by: 3)
        #expect(model.selection == 0)
        model.advance(by: 1)
        #expect(model.selection == 1)
        model.advance(by: -2)
        #expect(model.selection == 3)
        // A click lands the selection where the pointer said.
        model.select(index: 2)
        #expect(model.selected?.title == "W2")
        model.select(index: 99)
        #expect(model.selection == 2)
    }

    private func named(_ app: String, _ title: String) -> SwitcherItem {
        SwitcherItem(id: "\(app)-\(title)", pid: 1, appName: app, icon: nil,
                     title: title, minimized: false, onScreen: true,
                     element: nil, windowID: nil)
    }

    @Test("typing narrows the strip to matching windows and apps")
    func typeAhead() {
        var model = SwitcherModel()
        model.open(with: [named("Safari", "Inbox"), named("Terminal", "zsh"),
                          named("Safari", "Docs")])
        model.type("s")
        model.type("a")
        #expect(model.query == "sa")
        #expect(model.items.map(\.appName) == ["Safari", "Safari"])
        model.backspace()
        #expect(model.items.count == 3)
        // The window title matches too — "zsh" lands Terminal.
        model.backspace()
        model.type("z")
        #expect(model.items.map(\.title) == ["zsh"])
        // An empty filter shows everything again.
        model.backspace()
        #expect(model.items.count == 3)
    }

    @Test("the selection keeps its row when the row still matches")
    func filterKeepsSelection() {
        var model = SwitcherModel()
        model.open(with: [named("Safari", "Inbox"), named("Terminal", "zsh"),
                          named("Safari", "Docs")])
        model.select(index: 2)
        model.type("s")
        #expect(model.selected?.title == "Docs")
        // The picked row filtered out — the selection clamps in range.
        model.type("z")
        #expect(model.selected == nil)
    }

    @Test("type-ahead is a subsequence, not a substring — Witch's fuzzy")
    func fuzzyTypeAhead() {
        var model = SwitcherModel()
        model.open(with: [named("Safari", "Inbox"), named("Terminal", "zsh"),
                          named("Safari", "Docs"), named("Finder", "Files")])
        // "sfr" is inside "Safari" in order but never contiguous.
        model.type("s"); model.type("f"); model.type("r")
        #expect(model.items.map(\.appName) == ["Safari", "Safari"])
        // A window title fuzzies the same way — "zsh" answers "zs".
        var again = SwitcherModel()
        again.open(with: [named("Safari", "Inbox"), named("Terminal", "zsh")])
        again.type("z"); again.type("s")
        #expect(again.items.map(\.title) == ["zsh"])
    }

    @Test("the unfiltered list survives the query — stills stay attached")
    func allItemsUnderFilter() {
        var model = SwitcherModel()
        model.open(with: [named("Safari", "Inbox"), named("Terminal", "zsh")])
        model.type("z")
        #expect(model.items.count == 1)
        #expect(model.allItems.count == 2)
    }

    @Test("a verb's refresh keeps the row that survived and clamps when it left")
    func refreshKeepsSelection() {
        var model = SwitcherModel()
        model.open(with: [named("Safari", "Inbox"), named("Terminal", "zsh"),
                          named("Safari", "Docs")])
        model.select(index: 2)
        // The rebuild re-ordered but "Docs" survived — selection follows it.
        model.refresh(with: [named("Terminal", "zsh"), named("Safari", "Docs")])
        #expect(model.selected?.title == "Docs")
        // The picked row closed — the selection clamps in range.
        model.refresh(with: [named("Terminal", "zsh")])
        #expect(model.selected?.title == "zsh")
        // The query still filters a refresh — type-ahead and verbs compose.
        model.type("z")
        model.refresh(with: [named("Terminal", "zsh"), named("Safari", "Docs")])
        #expect(model.items.map(\.appName) == ["Terminal"])
        #expect(model.allItems.count == 2)
    }

    @Test("a typed query ranks best-first — a title hit beats an app-only one")
    func rankedFiltering() {
        var model = SwitcherModel()
        // "notes": every app carries it in the name, but only the
        // second row's *title* spells it — the title hit outranks.
        model.open(with: [named("Notes", "groceries"), named("Noter", "notes"),
                          named("Annotate", "scratch")])
        for ch in ["n", "o", "t", "e"] { model.type(ch) }
        #expect(model.items.first?.title == "notes",
                "the exact title beats the fuzzy app names")
        // Ties keep recency — equal-scored rows never reshuffle.
        var tied = SwitcherModel()
        tied.open(with: [named("Safari", "Inbox"), named("Safari", "Docs")])
        tied.type("s")
        #expect(tied.items.map(\.title) == ["Inbox", "Docs"])
    }

    @Test("the ranked order survives a refresh — recency tie-break uses the new list")
    func rankedRefresh() {
        var model = SwitcherModel()
        model.open(with: [named("Alpha", "memo"), named("Beta", "room")])
        model.type("m")
        // "m" hits "memo" (title, prefix bonus) and "room" (title at
        // index 2 — weaker). memo leads.
        #expect(model.items.first?.title == "memo")
        // The rebuild puts "room" first in recency — but the rank
        // still puts memo's stronger match ahead.
        model.refresh(with: [named("Beta", "room"), named("Alpha", "memo")])
        #expect(model.items.first?.title == "memo")
        #expect(model.items.count == 2)
    }

    @Test("a short query learns its pick: next time it leads and is selected")
    func learnedTypeAhead() {
        let items = [named("Safari", "Docs"), named("Ghostty", "zsh"), named("Ghostty", "JR-Bar — claude")]
        let taught = SwitcherModel.remembering("g", pick: items[2], in: [])
        #expect(taught == [DockLearnedPick(query: "g", pick: "Ghostty\u{1F}JR-Bar — claude")])
        var model = SwitcherModel()
        model.learned = taught ?? []
        model.open(with: items)
        model.type("G")
        #expect(model.selected?.title == "JR-Bar — claude", "the query is matched lowercased and the pick is selected")
        #expect(model.items.first?.title == "JR-Bar — claude")
        model.type("x")
        #expect(model.query == "Gx")
        // A retitled window: the same app still answers the query.
        var retitled = SwitcherModel()
        retitled.learned = taught ?? []
        retitled.open(with: [named("Safari", "Docs"), named("Ghostty", "vim"), named("Ghostty", "zsh")])
        retitled.type("g")
        #expect(retitled.selected?.appName == "Ghostty")
    }

    @Test("learning is short queries only, most recent first, capped, and never adds a non-match")
    func learningRules() {
        let a = named("Safari", "Docs"), b = named("Mail", "Inbox")
        #expect(SwitcherModel.remembering("", pick: a, in: []) == nil)
        #expect(SwitcherModel.remembering("!", pick: a, in: []) == nil, "the waiting filter isn't a query to learn")
        #expect(SwitcherModel.remembering("safari docs", pick: a, in: []) == nil, "a spelled-out title needs no memory")
        let first = SwitcherModel.remembering("s", pick: a, in: []) ?? []
        #expect(SwitcherModel.remembering("s", pick: a, in: first) == nil, "the same lesson twice writes nothing")
        let second = SwitcherModel.remembering("m", pick: b, in: first) ?? []
        #expect(second.map(\.query) == ["m", "s"])
        let relearned = SwitcherModel.remembering("s", pick: b, in: second) ?? []
        #expect(relearned.map(\.query) == ["s", "m"] && relearned[0].pick.hasPrefix("Mail"))
        var many: [DockLearnedPick] = []
        for i in 0..<60 { many = SwitcherModel.remembering(String(i), pick: a, in: many) ?? many }
        #expect(many.count == SwitcherModel.learnCap)
        // Learning reorders the matches; it never smuggles in a window
        // the query didn't match.
        let ranked = SwitcherModel.learnedFirst([a], query: "s",
                                                learned: [DockLearnedPick(query: "s", pick: "Mail\u{1F}Inbox")])
        #expect(ranked.map(\.title) == ["Docs"])
    }

    @Test("a hung app is skipped for a while, then asked again; an answer clears it")
    func axBackoff() {
        var backoff = DockAXBackoff()
        #expect(!backoff.skips(7, now: 0))
        backoff.note(7, unresponsive: true, now: 100)
        #expect(backoff.skips(7, now: 105), "no second half-second wait on the next ⌥⇥")
        #expect(!backoff.skips(8, now: 105), "only the app that hung")
        #expect(!backoff.skips(7, now: 100 + DockAXBackoff.backoff + 0.1), "a busy moment isn't exile")
        backoff.note(7, unresponsive: true, now: 200)
        backoff.note(7, unresponsive: false, now: 201)
        #expect(!backoff.skips(7, now: 202))
    }

    @Test("a note made through the controller's shared API is seen by skips")
    @MainActor func controllerBackoffIsShared() {
        let controller = DockSwitcherController(tap: SwitcherKeyTap())
        #expect(!controller.axSkips(7, now: 100))
        controller.noteAX(7, unresponsive: true, now: 100)
        #expect(controller.axSkips(7, now: 105))
        #expect(!controller.axSkips(8, now: 105), "only the app that hung")
        controller.noteAX(7, unresponsive: false, now: 106)
        #expect(!controller.axSkips(7, now: 107), "an answer clears it")
    }

    // MARK: Minimized-window tiles

    @Test("a minimized tile's owner needs a sole claimant — no guessing")
    func minimizedOwner() {
        let rows = [
            row(pid: 1, wid: 10, title: "Doc"),
            row(pid: 2, wid: 20, title: "Doc"),
            row(pid: 3, wid: 30, title: "Solo"),
        ]
        #expect(DockSwitcherList.minimizedOwnerPID(title: "Doc", rows: rows) == nil,
                "two apps claim the title — the tile stays tile-backed")
        #expect(DockSwitcherList.minimizedOwnerPID(title: "Solo", rows: rows) == 3)
        #expect(DockSwitcherList.minimizedOwnerPID(title: "Gone", rows: rows) == nil)
        // Two same-titled windows of ONE app still resolve the owner —
        // the AX match downstream picks between them.
        let sameApp = [row(pid: 4, wid: 40, title: "Doc"),
                       row(pid: 4, wid: 41, title: "Doc")]
        #expect(DockSwitcherList.minimizedOwnerPID(title: "Doc", rows: sameApp) == 4)
    }

    @Test("a shared title narrows to the app whose own list holds that window minimized")
    func minimizedOwnerTieBreak() {
        let rows = [row(pid: 1, wid: 10, title: "Untitled"),
                    row(pid: 2, wid: 20, title: "Untitled")]
        func card(_ wid: CGWindowID, minimized: Bool) -> DockPreviewWindow {
            DockPreviewWindow(id: Int(wid), title: "Untitled", minimized: minimized, fullScreen: nil,
                              frame: CGRect(x: 0, y: 0, width: 800, height: 600),
                              thumbnail: nil, element: nil, windowID: wid)
        }
        // App 2's "Untitled" sits on another Space: off-screen, but not
        // in the Dock — only app 1 holds a minimized one.
        let owner = DockSwitcherList.minimizedOwnerPID(title: "Untitled", rows: rows) { pid in
            pid == 1 ? [card(10, minimized: true)] : [card(20, minimized: false)]
        }
        #expect(owner == 1)
        let both = DockSwitcherList.minimizedOwnerPID(title: "Untitled", rows: rows) { pid in
            [card(pid == 1 ? 10 : 20, minimized: true)]
        }
        #expect(both == nil, "two minimized claimants stay ambiguous — the card stays tile-backed")
        let neither = DockSwitcherList.minimizedOwnerPID(title: "Untitled", rows: rows) { _ in [] }
        #expect(neither == nil)
    }

    // MARK: The preview key surface

    /// nil from `handle` is an eaten event; a returned event passed.
    private func passes(_ tap: SwitcherKeyTap, _ event: CGEvent) -> Bool {
        tap.handle(type: .keyDown, event: event)?.takeUnretainedValue() != nil
    }

    /// A bare key down. An event made with no source copies whatever
    /// modifiers the Mac's session holds right now — a ⌘ held anywhere
    /// turned every "bare" key here into a ⌘-chord — so the flags are
    /// cleared.
    private func bareKey(_ code: CGKeyCode) throws -> CGEvent {
        let event = try #require(CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: true))
        event.flags = []
        return event
    }

    @Test("the preview's keys are the tap's while its panel floats")
    func previewKeyRouting() throws {
        let tap = SwitcherKeyTap()
        let arrow = try bareKey(124)
        // No flag set: the arrow passes through to the front app.
        #expect(passes(tap, arrow))
        tap.setPreviewOpen(true)
        #expect(!passes(tap, arrow),
                "the panel can't take key status — the tap eats its arrows")
        let esc = try bareKey(53)
        let enter = try bareKey(36)
        #expect(!passes(tap, esc))
        #expect(passes(tap, enter), "no card walked: Return is the front app's")
        tap.setPreviewChars([SwitcherKeyTap.walkedMarker])
        #expect(!passes(tap, enter), "a walked card: Return raises it")
        // A letter still passes — the preview owns only its keys.
        let a = try bareKey(0)
        #expect(passes(tap, a))
        tap.setPreviewOpen(false)
        #expect(passes(tap, arrow), "closing the panel hands the keys back")
    }

    @Test("only this display keeps the windows centred on it — minimized and frameless rows stay")
    func displayFilter() {
        func item(_ id: String, x: CGFloat?, minimized: Bool = false) -> SwitcherItem {
            SwitcherItem(id: id, pid: 1, appName: "A", icon: nil, title: id,
                         minimized: minimized, onScreen: !minimized, element: nil, windowID: nil,
                         frame: x.map { CGRect(x: $0, y: 100, width: 400, height: 300) })
        }
        let left = CGRect(x: 0, y: 0, width: 1440, height: 900)
        let kept = DockSwitcherList.onDisplay([
            item("here", x: 100), item("there", x: 2000), item("parked", x: 2000, minimized: true),
            item("unknown", x: nil), item("straddle", x: 1300),
        ], display: left)
        #expect(kept.map(\.id) == ["here", "parked", "unknown"],
                "a window mostly on the next screen belongs to that screen")
        let windows = [
            DockPreviewWindow(id: 1, title: "a", minimized: false, fullScreen: nil,
                              frame: CGRect(x: 10, y: 10, width: 100, height: 100), thumbnail: nil, element: nil),
            DockPreviewWindow(id: 2, title: "b", minimized: false, fullScreen: nil,
                              frame: CGRect(x: 2000, y: 10, width: 100, height: 100), thumbnail: nil, element: nil),
            DockPreviewWindow(id: 3, title: "c", minimized: true, fullScreen: nil,
                              frame: CGRect(x: 2000, y: 10, width: 100, height: 100), thumbnail: nil, element: nil),
        ]
        #expect(DockEnhanceMath.onDisplay(windows, display: left).map(\.id) == [1, 3])
    }

    @Test("the live strip rebuilds on window and agent changes, not retitles")
    func liveSignature() {
        let rows = [row(pid: 1, wid: 10, title: "⠂ Claude"), row(pid: 2, wid: 20)]
        let before = DockSwitcherList.signature(rows: rows, offRows: [], marks: [])
        let retitled = DockSwitcherList.signature(
            rows: [row(pid: 1, wid: 10, title: "⠐ Claude"), row(pid: 2, wid: 20)], offRows: [], marks: [])
        let iconsReady = DockSwitcherList.signature(rows: rows, offRows: [], marks: [], metadataVersion: 1)
        #expect(before != iconsReady, "completed icons rebuild stored cards")
        #expect(before == retitled, "a terminal's spinner must not rebuild the strip every frame")
        let opened = DockSwitcherList.signature(rows: rows + [row(pid: 1, wid: 11)], offRows: [], marks: [])
        #expect(before != opened, "a new window re-lists")
        let minimized = DockSwitcherList.signature(rows: [row(pid: 2, wid: 20)],
                                                   offRows: [row(pid: 1, wid: 10)], marks: [])
        #expect(before == minimized, "a window moving off-screen is the same window")
    }

    @MainActor
    @Test("a key typed just before option lifts lands before the commit")
    func keysKeepTheirOrderWithTheRelease() async throws {
        let tap = SwitcherKeyTap()
        var order: [String] = []
        tap.onArrow = { _ in order.append("arrow") }
        tap.onCommit = { order.append("commit") }
        tap.setOpen(true)
        let arrow = try bareKey(124)
        #expect(tap.handle(type: .keyDown, event: arrow) == nil, "the open strip eats the arrow")
        let release = try #require(CGEvent(source: nil))
        release.type = .flagsChanged
        release.flags = []
        _ = tap.handle(type: .flagsChanged, event: release)
        await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
        #expect(order == ["arrow", "commit"])
        tap.setOpen(false)
    }

    @MainActor
    @Test("switching the switcher off stops listening for input-source changes")
    func keyboardWatchStopsWithTheSwitcher() {
        let keyboard = DockKeyboardLayout()
        keyboard.startWatching()
        #expect(keyboard.watching)
        keyboard.stopWatching()
        #expect(!keyboard.watching)
        keyboard.startWatching()
        #expect(keyboard.watching, "it can start again")
        keyboard.stopWatching()
    }

    @MainActor
    @Test("a tap the system switched off mid-hold still commits the strip when option is up")
    func disabledTapReadsTheKeysAgain() async throws {
        let tap = SwitcherKeyTap()
        var commits = 0
        tap.onCommit = { commits += 1 }
        tap.setOpen(true)
        // Option lifted while the tap was off: the flagsChanged never came.
        tap.liveModifierFlags = { [] }
        let event = try bareKey(0)
        #expect(tap.handle(type: .tapDisabledByTimeout, event: event) != nil)
        await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
        #expect(commits == 1)

        // Still held: nothing commits, the strip stays up.
        tap.setOpen(true)
        tap.liveModifierFlags = { [.maskAlternate] }
        _ = tap.handle(type: .tapDisabledByUserInput, event: event)
        await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
        #expect(commits == 1)
        tap.setOpen(false)
    }

    @Test("` under the open strip is the scope toggle, not a typed character")
    func scopeKey() throws {
        let tap = SwitcherKeyTap()
        let grave = try bareKey(50)
        #expect(passes(tap, grave), "closed: ` types as usual")
        tap.setOpen(true)
        #expect(!passes(tap, grave))
        tap.setOpen(false)
    }

    @Test("stills capture the selected card first, then the strip in order")
    func captureOrder() {
        let items = ["a", "b", "c", "d"].map { named("App", $0) }
        #expect(DockSwitcherThumbs.captureOrder(items, selectedID: "App-c").map(\.title) == ["c", "a", "b", "d"])
        #expect(DockSwitcherThumbs.captureOrder(items, selectedID: nil).map(\.title) == ["a", "b", "c", "d"])
        #expect(DockSwitcherThumbs.captureOrder(items, selectedID: "gone").map(\.title) == ["a", "b", "c", "d"])
    }

    @MainActor
    @Test("the strip joins fullscreen spaces like the preview panel")
    func stripIsFullScreenAuxiliary() {
        let panel = DockSwitcherPanel(controller: DockSwitcherController())
        #expect(panel.collectionBehavior.contains(.fullScreenAuxiliary),
                "without it the switcher can't surface over a fullscreen space")
        panel.close()
    }

    // MARK: The side-by-side reads

    @Test("each app's windows are read side by side — the open waits for the slowest, not the sum")
    func readsSideBySide() async {
        // Every reader waits for the other before it answers: read one
        // after the other, the first would sit out its whole timeout.
        let met = TestSignal()
        let release = TestGate()
        defer { release.signal() }
        let reads = [DockSwitcherList.WindowRead(pid: 11, stamp: 1 << 20),
                     DockSwitcherList.WindowRead(pid: 12, stamp: 2 << 20)]
        let read = Task.detached { DockSwitcherList.readWindows(reads) { pid, stamp in
            met.signal()
            release.wait()
            let window = DockPreviewWindow(id: stamp | 1, title: "\(pid)", minimized: false,
                                           fullScreen: nil, frame: nil, thumbnail: nil, element: nil)
            return ([window], pid == 12)
        } }
        #expect(await met.wait())
        #expect(await met.wait())
        release.signal()
        let readings = await read.value
        #expect(readings.windows[11]?.map(\.id) == [(1 << 20) | 1], "both reads were in flight at once")
        #expect(readings.windows[12]?.map(\.id) == [(2 << 20) | 1], "each app keeps the stamp it was given")
        #expect(readings.unresponsive == [12], "a timed-out app is named so it can rest")
        #expect(DockSwitcherList.readWindows([]) { _, _ in ([], false) }.windows.isEmpty)
    }

    @Test("badges that land after the strip shows keep its order, its filter and its pick")
    func lateBadges() {
        var model = SwitcherModel()
        model.open(with: [named("Mail", "Inbox"), named("Safari", "News"), named("Mail", "Drafts")])
        model.type("m")
        let before = model.items.map(\.id)
        let picked = model.selected?.id
        model.setBadges { $0.appName == "Mail" ? "3" : nil }
        #expect(model.items.map(\.id) == before)
        #expect(model.selected?.id == picked)
        #expect(model.items.allSatisfy { $0.badge == ($0.appName == "Mail" ? "3" : nil) })
        model.backspace()
        #expect(model.items.count == 3 && model.items.filter { $0.badge == "3" }.count == 2,
                "the unfiltered rows took them too")
    }

    @Test("only an app tile's label is a badge")
    func tileBadges() {
        let element = AXUIElementCreateSystemWide()
        let frame = CGRect(x: 0, y: 0, width: 50, height: 50)
        let mail = URL(fileURLWithPath: "/System/Applications/Mail.app")
        let tiles = [
            DockAXItem(element: element, frame: frame, title: "Mail", url: mail, badge: "3"),
            DockAXItem(element: element, frame: frame, title: "Safari",
                       url: URL(fileURLWithPath: "/Applications/Safari.app")),
            DockAXItem(element: element, frame: frame, title: "Downloads",
                       url: URL(fileURLWithPath: "/Users/me/Downloads"), badge: "1", kind: .folder),
        ]
        #expect(DockSwitcherList.badges(of: tiles) == [mail.path: "3"])
    }

    @Test("a strip's cards share one slot, and a ring inset in a card keeps its curve")
    @MainActor func cardSlot() {
        #expect(DockSwitcherView.slotWidth(hasStills: true) == 128)
        #expect(DockSwitcherView.slotWidth(hasStills: false) == 96,
                "icon cards alone keep the narrower slot")
        #expect(DockSwitcherView.ringRadius(inset: 0) == DockSwitcherView.cardRadius)
        #expect(DockSwitcherView.ringRadius(inset: 3) == DockSwitcherView.cardRadius - 3)
        #expect(DockSwitcherView.ringRadius(inset: 40) == 0)
    }

    @Test("the strip's air follows the preview's spacing; Standard is the switcher before it")
    func switcherSpacing() {
        let standard = DockSwitcherMetrics.scaled(1)
        #expect(standard.paneInset == 18 && standard.rowInset == 14 && standard.stripInset == 12)
        #expect(standard.cardGap == 4)
        #expect(standard.cornerRadius == 24, "the corner the switcher has always worn")
        #expect(standard.zoomWidth == 360)
        #expect(DockSwitcherMetrics.standard == standard)
        let tight = DockSwitcherMetrics.scaled(0.6)
        #expect(tight.paneInset == 11 && tight.rowInset == 8 && tight.stripInset == 7 && tight.cardGap == 2)
        #expect(tight.cornerRadius == 19)
        #expect(tight.zoomWidth == 288, "the pane narrows with the scale, to 80 % at most")
        #expect(DockSwitcherMetrics.scaled(1.4).zoomWidth == 360, "and never grows past its old width")
        let least = DockSwitcherMetrics.scaled(0.5)
        #expect(least.paneInset == 10 && least.rowInset == 8 && least.stripInset == 6 && least.cardGap == 2)
        var previous = DockSwitcherMetrics.scaled(0.5)
        for step in 11...32 {
            let current = DockSwitcherMetrics.scaled(Double(step) / 20)
            #expect(current.paneInset >= previous.paneInset && current.rowInset >= previous.rowInset)
            #expect(current.stripInset >= previous.stripInset && current.cardGap >= previous.cardGap)
            #expect(current.zoomWidth >= previous.zoomWidth && current.cornerRadius >= previous.cornerRadius)
            previous = current
        }
    }

    private func item(_ id: String, pid: pid_t, app: String) -> SwitcherItem {
        SwitcherItem(id: id, pid: pid, appName: app, icon: nil, title: id, minimized: false,
                     onScreen: true, element: nil, windowID: nil)
    }

    @Test("most recent first keeps the strip as built; grouped by app gathers each app's windows")
    @MainActor func switcherOrder() {
        let built = [item("a1", pid: 1, app: "A"), item("b1", pid: 2, app: "B"), item("a2", pid: 1, app: "A"),
                     item("c1", pid: 3, app: "C"), item("b2", pid: 2, app: "B"), item("a3", pid: 1, app: "A")]
        #expect(DockSwitcherList.arranged(built, order: .recent).map(\.id) == built.map(\.id))
        #expect(DockSwitcherList.arranged(built, order: .byApp).map(\.id) == ["a1", "a2", "a3", "b1", "b2", "c1"],
                "apps by their most recent window; each app's windows keep their own order")
        #expect(DockSwitcherList.arranged([], order: .byApp).isEmpty)
        // The needs-you lane still leads a grouped strip.
        var waiting = item("c1", pid: 3, app: "C")
        waiting.agent = DockPreviewSamples.waiting
        let grouped = DockSwitcherList.arranged([item("a1", pid: 1, app: "A"), waiting, item("a2", pid: 1, app: "A")],
                                               order: .byApp)
        #expect(DockSwitcherList.needsYouFirst(grouped).items.first?.id == "c1")
    }

    @Test("apps with no windows get one card each, never one the strip already lists")
    @MainActor func windowlessCards() {
        let apps: [(pid: pid_t, name: String, icon: NSImage?)] = [(1, "Safari", nil), (4, "Calculator", nil),
                                                                   (5, "Preview", nil)]
        let cards = DockSwitcherList.windowlessItems(apps: apps, listed: [1, 2])
        #expect(cards.map(\.id) == ["app4", "app5"])
        #expect(cards.map(\.title) == ["Calculator", "Preview"], "the card is titled by its app")
        #expect(cards.allSatisfy { $0.windowless && !$0.onScreen && $0.element == nil && $0.windowID == nil })
        #expect(DockSwitcherList.windowlessItems(apps: apps, listed: [1, 4, 5]).isEmpty)
        // They sit at the strip's end in recency order, and a grouped
        // strip keeps them after the windowed apps.
        let strip = [item("w1", pid: 1, app: "Safari")] + cards
        #expect(DockSwitcherList.arranged(strip, order: .byApp).map(\.id) == ["w1", "app4", "app5"])
    }
}

/// The switcher's key tap when macOS refuses it (no Accessibility yet) and
/// is asked again later. The tap is always made by a counting factory:
/// the real `CGEvent.tapCreate` is never reached, so a Terminal with
/// Accessibility cannot leave a key tap standing that eats ⌥⇥ for the run.
@MainActor
@Suite("Switcher key tap revival", .hangGuard)
struct SwitcherTapReviveTests {
    /// How many times the tap was asked for, and what it answers with.
    private final class TapFactory {
        var asked = 0
        var refusals: Int
        init(refusing refusals: Int) { self.refusals = refusals }

        /// A tap that refuses `refusals` times and then answers with a
        /// plain mach port (serviced by the tap thread like the real one;
        /// enabling a non-tap port is a no-op).
        func make(_ owner: SwitcherKeyTap) -> CFMachPort? {
            asked += 1
            if refusals > 0 { refusals -= 1; return nil }
            return CFMachPortCreate(kCFAllocatorDefault, nil, nil, nil)
        }
    }

    private func keyTap(_ factory: TapFactory) -> SwitcherKeyTap {
        let tap = SwitcherKeyTap()
        tap.makeTap = { factory.make($0) }
        return tap
    }

    @Test("a refused tap is not live, and every start asks again")
    func refusedTapRetries() {
        let factory = TapFactory(refusing: .max)
        let tap = keyTap(factory)
        tap.start()
        #expect(!tap.tapLive)
        #expect(factory.asked == 1)
        tap.start()
        #expect(factory.asked == 2, "a second start retries")
        tap.stop()
        #expect(!tap.tapLive)
    }

    @Test("a tap made on the retry is live until stopped, and a live one is not asked for again")
    func retrySucceeds() {
        let factory = TapFactory(refusing: 1)
        let tap = keyTap(factory)
        tap.start()
        #expect(!tap.tapLive)
        tap.start()
        #expect(tap.tapLive)
        #expect(factory.asked == 2)
        tap.start()
        #expect(factory.asked == 2, "live: the factory is not called")
        tap.stop()
        #expect(!tap.tapLive)
    }

    @Test("the controller never starts a tap nobody chose")
    func reviveNeedsARunningSwitcher() {
        let factory = TapFactory(refusing: 0)
        let controller = DockSwitcherController(tap: keyTap(factory))
        controller.reviveTap()
        #expect(factory.asked == 0)
        #expect(!controller.running)
    }

    @Test("a started switcher whose tap was refused keeps running and revives on the next start or revive")
    func startedSwitcherRevives() {
        let factory = TapFactory(refusing: 1)
        let tap = keyTap(factory)
        let controller = DockSwitcherController(tap: tap)
        controller.start()
        defer { controller.stop() }
        #expect(controller.running)
        #expect(!tap.tapLive)
        #expect(factory.asked == 1)
        // A card edit reconciles through start() again.
        controller.start()
        #expect(tap.tapLive)
        #expect(factory.asked == 2)
        controller.reviveTap()
        #expect(factory.asked == 2, "live: reviving asks for nothing")
    }

    @Test("a tap the system switched off and will not switch on again is taken down, and revives")
    func refusedReenableMarksTheTapNotLive() async throws {
        let factory = TapFactory(refusing: 0)
        let tap = keyTap(factory)
        // The system's answer after the re-enable request: still off.
        tap.tapControl = EventTapHealth.Control(enable: { _, _ in }, isEnabled: { _ in false })
        let controller = DockSwitcherController(tap: tap)
        controller.start()
        defer { controller.stop() }
        #expect(tap.tapLive)

        let event = try #require(CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true))
        _ = tap.handle(type: .tapDisabledByTimeout, event: event)
        await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
        #expect(!tap.tapLive, "a tap the system will not enable is not live")
        #expect(factory.asked == 1)

        // The usual retry: the next reconcile, a grant arriving, or the app
        // becoming active again asks for a new tap.
        tap.tapControl = .system
        controller.reviveTap()
        #expect(factory.asked == 2)
        #expect(tap.tapLive)
    }

    @Test("a tap the system switched back on stays live")
    func acceptedReenableKeepsTheTap() async throws {
        let factory = TapFactory(refusing: 0)
        let tap = keyTap(factory)
        tap.tapControl = EventTapHealth.Control(enable: { _, _ in }, isEnabled: { _ in true })
        tap.start()
        defer { tap.stop() }

        let event = try #require(CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true))
        _ = tap.handle(type: .tapDisabledByUserInput, event: event)
        await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
        #expect(tap.tapLive)
    }

    @Test("reviveTap alone brings the tap up, and a stopped switcher is not resurrected")
    func reviveAndStop() {
        let factory = TapFactory(refusing: 1)
        let tap = keyTap(factory)
        let controller = DockSwitcherController(tap: tap)
        controller.start()
        controller.reviveTap()
        #expect(tap.tapLive)
        controller.stop()
        #expect(!tap.tapLive)
        let asked = factory.asked
        controller.reviveTap()
        #expect(!tap.tapLive, "stopped: nothing to revive")
        #expect(factory.asked == asked)
    }

    @Test("start on a running switcher asks for a tap only while the tap is down")
    func repeatedStartsAskOnlyWhileDown() {
        let factory = TapFactory(refusing: 2)
        let tap = keyTap(factory)
        let controller = DockSwitcherController(tap: tap)
        controller.start()
        defer { controller.stop() }
        controller.start()
        #expect(factory.asked == 2)
        #expect(!tap.tapLive)
        controller.start()
        #expect(tap.tapLive)
        #expect(factory.asked == 3)
        for _ in 0..<3 { controller.start() }
        #expect(factory.asked == 3, "once live, repeated starts change nothing")
    }
}
