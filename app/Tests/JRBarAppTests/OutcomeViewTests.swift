import AppKit
import Foundation
@testable import JRBarCore
import JRBarTestSupport
import SwiftUI
import Testing
@testable import JRBarApp

enum OutcomeExample {
    static let start = 1_797_358_800

    /// Ten rows: ordinary titles, one very long, and two sessions with none.
    static func review(_ count: Int = 10, answered: Bool = false) throws -> OutcomeReview {
        let titles: [String?] = [
            "Add a date range picker", "Fix the retry policy when the network drops", nil,
            "Rewrite the import tests so that they cover empty files, very long lines, mixed encodings and folders without read access",
            "Speed up the search index", "Draft release notes", nil, "Sort the table by name",
            "Keyboard navigation in lists", "Check the parser",
        ]
        let evidence = [
            #"{"status":"ready","commits":3,"on_main":3,"main":"main"}"#,
            #"{"status":"ready","commits":2,"on_main":0,"main":"main"}"#,
            #"{"status":"ready","commits":0,"on_main":0,"main":"main"}"#,
            #"{"status":"ready","commits":12,"on_main":9,"main":"main"}"#,
            #"{"status":"no_repository"}"#, #"{"status":"no_folder"}"#, #"{"status":"unknown"}"#,
            #"{"status":"ready","commits":1,"on_main":1,"main":"main"}"#,
            #"{"status":"ready","commits":1,"on_main":0,"main":"main"}"#, #"{"status":"ready","commits":4}"#,
        ]
        let states = ["kept", "not_kept", "skipped", "unreviewed"]
        let rows = (0..<count).map { index -> String in
            let slot = index % 10
            let at = start - 6800 * index
            let turns = [1, 6, 2, 3, 1][index % 5]
            let times = (0..<turns).map { #"{"at":\#(at - 900 * $0)}"# }.joined(separator: ",")
            let title = titles[slot].map { #""title":"\#($0)","# } ?? ""
            let project = slot == 6 ? "" : #""project":"\#(["Atlas", "Lantern", "Harbor"][index % 3])","#
            return """
            {"id":"synthetic-\(index)","provider":"\(["claude", "codex"][index % 2])",\(title)\(project)
             "state":"\(answered ? states[index % 4] : "unreviewed")","waiting":true,"live_session":"live-\(index)",
             "turns":\(turns),"first_at":\(at - 900 * (turns - 1)),"latest_at":\(at),"turn_list":[\(times)],
             "evidence":\(evidence[slot])}
            """
        }.joined(separator: ",")
        let json = #"{"version":2,"enabled":true,"total":\#(count),"rows":[\#(rows)]}"#
        return try JSONDecoder().decode(OutcomeReview.self, from: Data(json.utf8))
    }

    static func report(kept: Int = 9, unreviewed: Int = 4) throws -> OutcomeReport {
        let json = """
        {"version":2,"enabled":true,"days":7,"as_of":\(start),"complete_from":\(start - 400_000),
         "sessions":\(kept + 3 + unreviewed),"kept":\(kept),"not_kept":2,"skipped":1,"unreviewed":\(unreviewed),
         "projects":[
          {"project":"Atlas","sessions":8,"kept":5,"not_kept":1,"skipped":0,"unreviewed":2},
          {"project":"A project with quite a long name that has to be shortened somewhere","sessions":5,"kept":3,"not_kept":1,"skipped":1,"unreviewed":0},
          {"sessions":3,"kept":1,"not_kept":0,"skipped":0,"unreviewed":2}]}
        """
        return try JSONDecoder().decode(OutcomeReport.self, from: Data(json.utf8))
    }
}

@Suite("Outcomes in History", .hangGuard)
@MainActor
struct OutcomeViewTests {
    private func makeCore(_ capabilities: [String] = ["outcomes"]) -> CoreModel {
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "unused-outcome-view.sock")
        core.handle(.connected)
        core.apply(.hello(CoreHello(capabilities: capabilities)))
        return core
    }

    private func loaded(_ review: OutcomeReview) async -> OutcomeStore {
        let store = OutcomeStore(core: makeCore())
        store.readReview = { _ in review }
        store.write = { _ in }
        await store.reloadReview()
        return store
    }

    private func evidence(_ json: String) throws -> String {
        try JSONDecoder().decode(OutcomeEvidence.self, from: Data(json.utf8)).text
    }

    @Test func evidenceSaysOnlyWhatGitShowed() throws {
        let rows = try OutcomeExample.review().rows
        #expect(rows.map(\.evidence.text) == [
            "3 commits in its folder, all on main", "2 commits in its folder, none on main",
            "No commits found in its folder", "12 commits in its folder, 9 on main",
            "Folder is not in git", "Folder not found", "Commits not checked",
            "1 commit in its folder, on main", "1 commit in its folder, not on main", "4 commits in its folder",
        ])
        #expect(try evidence(#"{"status":"no_access"}"#) == "No access to its folder")
        #expect(try evidence(#"{"status":"something new"}"#) == "Commits not checked")
    }

    @Test func aRowWithoutATitleNamesItsProjectAndTimeButNeverItsID() throws {
        let rows = try OutcomeExample.review().rows
        let when = OutcomeRow.time(rows[2].latest_at)
        #expect(rows[0].name == "Add a date range picker")
        #expect(rows[0].detail == "Atlas · \(OutcomeRow.time(rows[0].latest_at)) · 1 turn")
        #expect(rows[2].name == "Harbor, \(when)")
        #expect(rows[2].detail == "2 turns")
        #expect(rows[6].name == "Claude session, \(OutcomeRow.time(rows[6].latest_at))")
        #expect(rows.allSatisfy { !$0.name.contains("synthetic") && !$0.detail.contains("synthetic") })
        #expect(rows[1].turnTimes.hasPrefix("6 turns finished: ") && rows[1].turnTimes.hasSuffix(" and 2 earlier"))
    }

    @Test func theReportIsOneSentence() throws {
        #expect(try OutcomeExample.report().sentence == "You kept 9 of the 16 sessions that finished in the last 7 days, with 4 not reviewed.")
    }

    @Test func unsupportedDaemonNeverReceivesAnOutcomeCommand() async throws {
        let store = OutcomeStore(core: makeCore(["history"]))
        store.readReview = { _ in
            Issue.record("Attempted a read without the capability")
            return try OutcomeExample.review()
        }
        await store.reloadReview()
        #expect(store.error?.contains("Update") == true)
        #expect(store.review == nil)
    }

    @Test func tenAnswersNeedNoWaitAndAreWrittenInOrder() async throws {
        let store = await loaded(try OutcomeExample.review())
        var written: [String] = []
        store.write = { args in
            await Task.yield()
            written.append("\(args["id"]?.stringValue ?? "") \(args["state"]?.stringValue ?? "")")
        }
        let states: [OutcomeState] = [.kept, .not_kept, .skipped, .kept, .kept, .skipped, .kept, .not_kept, .kept, .kept]
        var last: Task<Void, Never>?
        for state in states { last = store.answer(state) }
        #expect(store.review?.rows.isEmpty == true && store.review?.total == 0)
        #expect(store.selection == nil && store.answer(.kept) == nil)
        await last?.value
        #expect(written == states.enumerated().map { "synthetic-\($0.offset) \($0.element.rawValue)" })
    }

    @Test func undoTakesBackEachAnswerInTurn() async throws {
        let store = await loaded(try OutcomeExample.review(4))
        var written: [String] = []
        store.write = { written.append($0["state"]?.stringValue ?? "") }
        store.selection = "synthetic-1"
        store.answer(.kept)
        #expect(store.selection == "synthetic-2")
        store.answer(.not_kept)
        store.undo()
        #expect(store.selection == "synthetic-2")
        let last = store.undo()
        #expect(store.review?.rows.map(\.id) == (0..<4).map { "synthetic-\($0)" })
        #expect(store.selection == "synthetic-1" && !store.canUndo && store.undo() == nil)
        await last?.value
        #expect(written == ["kept", "not_kept", "unreviewed", "unreviewed"])
    }

    @Test func allKeepsTheRowAndUndoRestoresItsEarlierAnswer() async throws {
        let store = await loaded(try OutcomeExample.review(4, answered: true))
        store.all = true
        store.answer(.not_kept)
        #expect(store.review?.rows.map(\.state) == [.not_kept, .not_kept, .skipped, .unreviewed])
        #expect(store.selection == "synthetic-1")
        store.undo()
        #expect(store.review?.rows[0].state == .kept)
    }

    @Test func aFailedAnswerPutsTheRowBackAndSaysWhy() async throws {
        let store = await loaded(try OutcomeExample.review(3))
        store.write = { _ in throw CoreReplyError(code: "error", message: "The outcome could not be saved") }
        await store.answer(.kept)?.value
        #expect(store.review?.rows.count == 3)
        #expect(store.error == "The outcome could not be saved.")
        #expect(!store.canUndo)
        store.core.handle(.disconnected(reason: "offline"))
        await store.reloadReview()
        #expect(store.review?.rows.count == 3 && store.error?.contains("offline") == true)
        #expect(store.answer(.kept) == nil)
    }

    @Test func aReadingMadeDuringAnAnswerIsReadAgain() async throws {
        let store = await loaded(try OutcomeExample.review(3))
        var reads = 0
        store.readReview = { _ in
            reads += 1
            if reads > 1 {
                var fresh = try OutcomeExample.review(3)
                fresh.rows.removeFirst()
                return fresh
            }
            store.answer(.kept)
            return try OutcomeExample.review(3)
        }
        await store.reloadReview()
        #expect(reads == 2)
        #expect(store.review?.rows.map(\.id) == ["synthetic-1", "synthetic-2"])
    }

    @Test func incomingCompletionsCannotRedirectAKeyboardAnswer() async throws {
        let store = await loaded(try OutcomeExample.review())
        store.selection = "synthetic-9"
        store.readReview = { _ in try OutcomeExample.review(3) }
        await store.reloadReview()
        #expect(store.selection == nil && store.answer(.kept) == nil)
    }

    @Test func openingNeedsACurrentLocalSession() async throws {
        let store = await loaded(try OutcomeExample.review(1))
        #expect(store.liveSession == nil)
        var session = CoreSession(id: "live-0", provider: "claude")
        for (remote, stale, opens) in [(false, false, true), (true, false, false), (false, true, false)] {
            session.remote = remote
            session.stale = stale
            store.core.apply(.state(CoreState(sessions: [session])))
            #expect((store.liveSession != nil) == opens)
        }
    }

    /// The keys reach the window the way AppKit delivers them, with the list focused.
    @Test func oneKeyAnswersAndArrowsMove() async throws {
        let store = await loaded(try OutcomeExample.review(5))
        let window = NSWindow(contentRect: NSRect(x: -20000, y: -20000, width: 730, height: 460),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = NSHostingView(rootView: OutcomeReviewPage(store: store))
        defer { window.contentView = nil; window.close() }
        window.layoutIfNeeded()
        let table = try #require(Self.table(in: window.contentView))
        window.makeFirstResponder(table)
        func press(_ key: String, code: UInt16, _ flags: NSEvent.ModifierFlags = []) async throws {
            let event = try #require(NSEvent.keyEvent(
                with: .keyDown, location: .zero, modifierFlags: flags, timestamp: 0, windowNumber: window.windowNumber,
                context: nil, characters: key, charactersIgnoringModifiers: key, isARepeat: false, keyCode: code))
            if !window.performKeyEquivalent(with: event) { window.sendEvent(event) }
            await Task.yield()
            window.layoutIfNeeded()
        }
        try await press("k", code: 40)
        #expect(store.review?.rows.map(\.id) == (1..<5).map { "synthetic-\($0)" })
        try await press("\u{F701}", code: 125, [.function, .numericPad])
        #expect(store.selection == "synthetic-2")
        try await press("n", code: 45)
        try await press("s", code: 1)
        #expect(store.review?.rows.map(\.id) == ["synthetic-1", "synthetic-4"])
        try await press("z", code: 6, .command)
        #expect(store.selection == "synthetic-3")
    }

    private static func table(in view: NSView?) -> NSTableView? {
        if let table = view as? NSTableView { return table }
        return view?.subviews.lazy.compactMap { table(in: $0) }.first
    }
}
