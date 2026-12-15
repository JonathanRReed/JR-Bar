import Foundation
@testable import JRBarCore
import JRBarTestSupport
import Testing
@testable import JRBarApp

enum OutcomeExample {
    static let report = #"""
    {
      "version":1,"enabled":true,"retention_days":30,"timezone":"America/Chicago",
      "start":"2026-12-09","end":"2026-12-15","as_of":1797359400,"partial":false,
      "summary":{"eligible":10,"reviewed":7,"accepted":5,"needs_work":1,"discarded":1,
        "unreviewed":3,"ignored":0,"attempts":12,"first_pass":4,"reworked":3,
        "reopened":1,"mature":0,"reopened_7d":0,"entries":9,"timed_entries":4,
        "timed_accepted":3,"minutes":28,"coverage":0.7,"acceptance":0.714285714,
        "first_pass_rate":0.57142857,"rework_rate":0.4285714,"reopen_rate":null},
      "groups":[
        {"dimension":"provider","label":"claude","eligible":6,"reviewed":4,"accepted":3,"first_pass":2,"reworked":2},
        {"dimension":"provider","label":"codex","eligible":4,"reviewed":3,"accepted":2,"first_pass":2,"reworked":1}
      ],
      "resources":{"processed_tokens":48320,"status":"ready"},
      "total":10,"offset":0,
      "rows":[
    """#
    static func sample(queue: Bool = false) throws -> OutcomeReport {
        let providers = ["claude","claude","codex","claude","claude","codex","codex","codex","claude","claude"]
        let names = ["Date range picker","Retry policy","Release notes","Parser tests","Search index",
                     "Cache invalidation","Table layout","Import tests","Keyboard navigation","Sort order"]
        let states = ["unreviewed","unreviewed","unreviewed","needs_work","accepted",
                      "accepted","discarded","accepted","accepted","accepted"]
        var rows: [String] = []
        for index in 0..<(queue ? 3 : 10) {
            let at = 1797358800 - 6800 * index
            let events: [(String, Int?)]
            switch index {
            case 0...2: events = []
            case 3: events = [("accept", nil), ("reopen", nil)]
            case 4: events = [("needs_work", 6), ("accept", 10)]
            case 5: events = [("needs_work", 0), ("accept", nil)]
            case 6: events = [("discard", nil)]
            case 7: events = [("accept", 12)]
            default: events = [("accept", nil)]
            }
            let history = events.enumerated().map { offset, event in
                """
                {"action":"\(event.0)","at":\(at + 120 + offset * 1200),"minutes":\(event.1.map(String.init) ?? "null"),"undone":false}
                """
            }.joined(separator: ",")
            let times = events.compactMap { $0.1 }
            let minutes = times.isEmpty ? "null" : String(times.reduce(0, +))
            rows.append("""
            {"id":"synthetic-\(index)","revision":1,"state":"\(states[index])",
             "provider":"\(providers[index])","category":null,"alias":"\(names[index])",
             "completed_at":\(at),"attempts":\(index == 4 || index == 5 ? 2 : 1),
             "children":\(index == 0 ? 2 : 0),"sessions":1,"minutes":\(minutes),"history":[\(history)]}
            """)
        }
        let prefix = queue ? report.replacingOccurrences(of: "\"total\":10", with: "\"total\":3") : report
        let json = prefix + rows.joined(separator: ",") + "]}"
        return try JSONDecoder().decode(OutcomeReport.self, from: Data(json.utf8))
    }
}

@Suite("Outcomes in History")
@MainActor
struct OutcomeViewTests {
    @Test func labelsRespectPrivacyAndUnknownValues() throws {
        let report = try OutcomeExample.sample()
        let row = try #require(report.rows.first)
        #expect(row.title(hideAlias: false) == "Date range picker")
        #expect(!row.title(hideAlias: true).contains("Date range picker"))
        #expect(report.summary.minutes == 28)
        #expect(report.summary.reopen_rate == nil)
        #expect(row.minutes == nil)
        #expect(report.summary.first_pass == 4)
        #expect(report.summary.accepted == 5)
    }

    @Test func queueIsIndependentOfReportDates() {
        let store = OutcomeStore(core: CoreModel(socketPath: "/tmp/unused-outcomes-test.sock"))
        store.period = .today
        store.review = true
        #expect(store.query["queue"] == .bool(true))
        #expect(store.query["days"] == .number(366))
        store.filter = .needsWork
        #expect(store.query["scope"] == .string("needs_work"))
        #expect(store.query["queue"] == nil)
        store.filter = .all
        #expect(store.query["scope"] == .string("all"))
        store.review = false
        #expect(store.query["days"] == .number(1))
        store.period = .custom
        #expect(store.query["days"] == nil)
        #expect(store.query["start"]?.stringValue?.count == 10)
        #expect(store.query["end"]?.stringValue?.count == 10)
    }
}

extension OutcomeViewTests {
    private func makeCore() -> CoreModel {
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "unused-outcome-view.sock")
        core.handle(.connected)
        core.apply(.hello(CoreHello(capabilities: ["outcomes"])))
        return core
    }

    @Test func unsupportedDaemonNeverReceivesAnOutcomeCommand() async {
        let core = makeCore()
        core.apply(.hello(CoreHello(capabilities: ["history"])))
        let model = OutcomeStore(core: core)
        model.read = { _ in
            Issue.record("Attempted a read without the capability")
            return try OutcomeExample.sample()
        }
        await model.reload()
        #expect(model.error?.contains("Update") == true)
        #expect(model.report == nil)
    }

    @Test func decisionsWaitForConfirmationAndRefreshTheSelectedTask() async throws {
        let core = makeCore()
        let model = OutcomeStore(core: core)
        var writes: [[String: JSONValue]] = []
        var reads = 0
        model.read = { _ in
            reads += 1
            return try OutcomeExample.sample()
        }
        model.write = { writes.append($0) }
        await model.reload()
        let row = try #require(model.report?.rows.first)
        let decision = try #require(model.decide(row, action: "accept", fields: ["minutes": .number(0)]))
        #expect(model.decide(row, action: "accept") == nil)
        await decision.value
        #expect(reads == 2)
        #expect(writes == [["id": .string(row.id), "revision": .number(1), "action": .string("accept"), "minutes": .number(0)]])
        #expect(model.selection == row.id)
        #expect(!model.saving)
        model.write = { _ in throw CoreReplyError(code: "conflict", message: "Refresh this task") }
        await model.decide(row, action: "reopen")?.value
        #expect(model.error == "Refresh this task.")
        #expect(model.notice == nil)
        #expect(reads == 2)
        core.handle(.disconnected(reason: "offline"))
        await model.reload()
        #expect(model.report?.summary.accepted == 5)
        #expect(model.error?.contains("offline") == true)
        #expect(model.decide(row, action: "undo") == nil)
    }

    @Test func linkingUsesAllRetainedTasksAndARevisionForBothSides() async throws {
        let model = OutcomeStore(core: makeCore())
        model.review = true
        model.read = { query in
            #expect(query["days"] == .number(366))
            if query["queue"] == nil { #expect(query["offset"] == .number(100)) }
            return try OutcomeExample.sample()
        }
        await model.reload()
        let page = try await model.targets(offset: 100)
        let source = page.rows[0]
        let target = page.rows[3]
        model.write = { args in
            #expect(args["target_id"] == .string(target.id))
            #expect(args["target_revision"] == .number(Double(target.revision)))
            #expect(args["revision"] == .number(Double(source.revision)))
        }
        await model.decide(source, action: "link", fields: [
            "target_id": .string(target.id), "target_revision": .number(Double(target.revision))
        ])?.value
        #expect(model.selection == target.id)
        var undo: [String: JSONValue] = [:]
        model.write = { undo = $0 }
        let undoTask = model.undoLast()
        await undoTask?.value
        #expect(undo["action"] == .string("undo"))
        #expect(undo["id"] == .string(target.id))
        #expect(undo["revision"] == .number(Double(target.revision + 1)))
        #expect(model.savedChange == nil)
    }
}

extension OutcomeViewTests {
    @Test func incomingCompletionsCannotRedirectAKeyboardDecision() async throws {
        let model = OutcomeStore(core: makeCore())
        model.read = { _ in try OutcomeExample.sample() }
        await model.reload()
        let last = try #require(model.report?.rows.last)
        model.selection = last.id
        model.read = { _ in try OutcomeExample.sample(queue: true) }
        await model.reload(background: true)
        #expect(model.selection == nil)
        await model.reload(background: true)
        #expect(model.selection == nil)
    }

    @Test func openingRequiresOneCurrentLocalSession() throws {
        let document = """
        {"id":"t1","state":"unreviewed","provider":"codex","revision":1,"completed_at":100,
         "latest_at":160,"live_session":"fixture","attempts":2,"children":0,"sessions":1,"history":[]}
        """
        let row = try JSONDecoder().decode(OutcomeRow.self, from: Data(document.utf8))
        let session = CoreSession(id: "fixture", provider: "codex")
        #expect(row.latest == 160)
        #expect(row.match(in: [session])?.id == session.id)
        #expect(row.match(in: []) == nil)
        #expect(row.match(in: [session, session]) == nil)
        var other = session
        other.remote = true
        #expect(row.match(in: [other]) == nil)
        other.remote = false
        other.stale = true
        #expect(row.match(in: [other]) == nil)
    }
}
