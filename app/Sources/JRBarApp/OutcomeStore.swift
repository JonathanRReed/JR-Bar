import Foundation
import JRBarCore
import JRBarUI
import Observation

struct OutcomePreferences: Decodable, Sendable {
    let enabled: Bool
    let retention_days: Int
}

/// What the person said about one session, or that they have not said.
enum OutcomeState: String, Decodable, Sendable {
    case kept, not_kept, skipped, unreviewed

    var label: String {
        switch self {
        case .kept: "Kept"
        case .not_kept: "Not kept"
        case .skipped: "Skipped"
        case .unreviewed: "Not reviewed"
        }
    }
}

/// What local git shows about the session's folder. It never sets a state.
struct OutcomeEvidence: Decodable, Hashable, Sendable {
    let status: String
    let commits: Int?
    let on_main: Int?
    let main: String?

    /// Commits are counted by folder, so the words never say whose they are.
    var text: String {
        guard status == "ready", let commits else {
            switch status {
            case "no_folder": return "Folder not found"
            case "no_access": return "No access to its folder"
            case "no_repository": return "Folder is not in git"
            default: return "Commits not checked"
            }
        }
        guard commits > 0 else { return "No commits found in its folder" }
        let made = commits == 1 ? "1 commit in its folder" : "\(commits) commits in its folder"
        guard let on_main, let main else { return made }
        switch (commits, on_main) {
        case (1, 0): return "\(made), not on \(main)"
        case (1, _): return "\(made), on \(main)"
        case (_, 0): return "\(made), none on \(main)"
        case (commits, commits): return "\(made), all on \(main)"
        default: return "\(made), \(on_main) on \(main)"
        }
    }
}

struct OutcomeRow: Decodable, Identifiable, Hashable, Sendable {
    struct Turn: Decodable, Hashable, Sendable {
        let at: Double
        let began: Double?
    }

    let id, provider: String
    var state: OutcomeState
    let title, project, live_session: String?
    let turns: Int
    let latest_at: Double
    let turn_list: [Turn]
    let evidence: OutcomeEvidence

    private var finished: String { Self.time(latest_at) }
    private var turnCount: String { turns == 1 ? "1 turn" : "\(turns) turns" }

    /// The session's own title, or its project with the date and time.
    var name: String {
        title ?? "\(project ?? "\(ProviderStyle.style(for: provider).name) session"), \(finished)"
    }

    var detail: String {
        guard title != nil else { return turnCount }
        return [project, finished, turnCount].compactMap(\.self).joined(separator: " · ")
    }

    /// When each turn finished, newest first.
    var turnTimes: String {
        let shown = turn_list.prefix(4).map { Self.time($0.at) }.joined(separator: ", ")
        let earlier = turns - min(4, turn_list.count)
        return "\(turnCount) finished: \(shown)" + (earlier > 0 ? " and \(earlier) earlier" : "")
    }

    static func time(_ epoch: Double) -> String {
        Date(timeIntervalSince1970: epoch).formatted(.dateTime.day().month(.abbreviated).hour().minute())
    }
}

struct OutcomeReview: Decodable, Sendable {
    let version: Int
    let enabled: Bool
    var total: Int
    var rows: [OutcomeRow]
}

struct OutcomeReport: Decodable, Sendable {
    struct Project: Decodable, Sendable {
        let project: String?
        let kept, not_kept, skipped, unreviewed: Int
    }

    let version, days, sessions: Int
    let kept, not_kept, skipped, unreviewed: Int
    let enabled: Bool
    let complete_from: Double?
    let projects: [Project]

    var sentence: String {
        let span = days == 1 ? "last day" : "last \(days) days"
        if sessions == 0 { return "No sessions finished in the \(span)." }
        let left = unreviewed > 0 ? ", with \(unreviewed) not reviewed" : ""
        return "You kept \(kept) of the \(sessions) session\(sessions == 1 ? "" : "s") that finished in the \(span)\(left)."
    }
}

extension CoreModel {
    var supportsOutcomes: Bool { hello?.capabilities.contains("outcomes") == true }
}

/// The Review list and the Outcomes report.
///
/// An answer shows at once and is written in the order it was given, so the
/// next key never waits for the daemon. When a write fails, the list is read
/// again and shows what the daemon has.
@MainActor @Observable
final class OutcomeStore {
    private struct Answer {
        let row: OutcomeRow
        let index: Int
    }

    let core: CoreModel
    var review: OutcomeReview?
    var report: OutcomeReport?
    var all = false
    var days = 7
    var selection: String?
    private(set) var loading = false
    var error: String?
    private var answers: [Answer] = []
    private var generation = 0
    private var given = 0
    @ObservationIgnored private var lastWrite: Task<String?, Never>?
    @ObservationIgnored var readReview: @MainActor ([String: JSONValue]) async throws -> OutcomeReview
    @ObservationIgnored var readReport: @MainActor ([String: JSONValue]) async throws -> OutcomeReport
    @ObservationIgnored var write: @MainActor ([String: JSONValue]) async throws -> Void

    init(core: CoreModel) {
        self.core = core
        readReview = { try await core.request("outcomes_review", args: $0, as: OutcomeReview.self) }
        readReport = { try await core.request("outcomes_report", args: $0, as: OutcomeReport.self) }
        write = { args in
            let reply = try await core.send("outcomes_decide", args: args)
            guard reply.ok else { throw reply.error ?? CoreReplyError(code: "error") }
        }
    }

    var selected: OutcomeRow? { review?.rows.first { $0.id == selection } }
    var canUndo: Bool { !answers.isEmpty && canAnswer }
    var canAnswer: Bool { review?.enabled == true && core.connection.isConnected && core.supportsOutcomes }

    /// The session behind the selected row, while JR-Bar still lists it.
    var liveSession: CoreSession? {
        guard let id = selected?.live_session else { return nil }
        return core.sessions.first { $0.id == id && !$0.remote && !$0.stale && $0.kind == "main" }
    }

    func reloadReview(reset: Bool = false) async {
        if reset { (review, selection, answers) = (nil, nil, []) }
        await load { store in
            let fresh = try await store.readReview(["all": .bool(store.all)])
            return (fresh.version, {
                let first = store.review == nil
                store.review = fresh
                if !fresh.rows.contains(where: { $0.id == store.selection }) {
                    // A key press must never land on a row that just arrived.
                    store.selection = first ? fresh.rows.first?.id : nil
                }
            })
        }
    }

    func reloadReport() async {
        await load { store in
            let fresh = try await store.readReport(["days": .number(Double(store.days))])
            return (fresh.version, { store.report = fresh })
        }
    }

    private func load(_ read: @MainActor (OutcomeStore) async throws -> (Int, () -> Void)) async {
        generation += 1
        let token = generation
        guard core.connection.isConnected, core.supportsOutcomes else {
            loading = false
            error = core.connection.isConnected ? "Update the background service to review sessions." :
                "The background service is offline. Anything shown here may be out of date."
            return
        }
        loading = true
        defer { if generation == token { loading = false } }
        do {
            var version = 0, apply: () -> Void = {}, before = 0
            // A reading made while an answer was given may not have it.
            repeat {
                _ = await lastWrite?.value
                before = given
                (version, apply) = try await read(self)
                guard generation == token else { return }
            } while before != given
            guard version == 2 else { throw CoreReplyError(code: "unsupported") }
            apply()
            error = nil
        } catch {
            guard generation == token else { return }
            self.error = (error as? CoreReplyError)?.sentence ?? "Couldn’t refresh. Anything shown here may be out of date."
        }
    }

    /// Answers the selected row and moves on to the next one.
    @discardableResult
    func answer(_ state: OutcomeState) -> Task<Void, Never>? {
        guard canAnswer, let row = selected, row.state != state,
              let index = review?.rows.firstIndex(where: { $0.id == row.id }) else { return nil }
        answers.append(Answer(row: row, index: index))
        if all {
            review?.rows[index].state = state
        } else {
            review?.rows.remove(at: index)
            review?.total -= 1
        }
        let next = all ? index + 1 : index
        if let rows = review?.rows { selection = rows.isEmpty ? nil : rows[min(next, rows.count - 1)].id }
        return submit(row.id, state)
    }

    /// Takes back the latest answer and selects its row again.
    @discardableResult
    func undo() -> Task<Void, Never>? {
        guard canUndo, let answer = answers.popLast() else { return nil }
        if let index = review?.rows.firstIndex(where: { $0.id == answer.row.id }) {
            review?.rows[index].state = answer.row.state
        } else {
            let end = review?.rows.count ?? 0
            review?.rows.insert(answer.row, at: min(answer.index, end))
            review?.total += 1
        }
        selection = answer.row.id
        return submit(answer.row.id, answer.row.state)
    }

    private func submit(_ id: String, _ state: OutcomeState) -> Task<Void, Never> {
        let previous = lastWrite
        given += 1
        error = nil
        let writing = Task { () -> String? in
            _ = await previous?.value
            do {
                try await write(["id": .string(id), "state": .string(state.rawValue)])
                return nil
            } catch {
                return (error as? CoreReplyError)?.sentence ?? "Couldn’t save that answer."
            }
        }
        lastWrite = writing
        return Task {
            guard let failure = await writing.value else { return }
            answers = []
            await reloadReview()
            error = failure
        }
    }
}
