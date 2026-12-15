import Foundation
import JRBarCore
import JRBarUI
import Observation

struct OutcomePreferences: Decodable, Sendable {
    let enabled: Bool
    let retention_days: Int
    let timezone: String
}

struct OutcomeEntry: Decodable, Hashable, Sendable {
    let action: String
    let at: Double
    let minutes: Int?
    let undone: Bool
}

struct OutcomeRow: Decodable, Identifiable, Hashable, Sendable {
    let id, state, provider: String
    let category, alias: String?
    let revision, attempts, children: Int
    let sessions: Int?
    let completed_at: Double
    let latest_at: Double?
    let live_session: String?

    func match(in sessions: [CoreSession]) -> CoreSession? {
        guard let live_session else { return nil }
        let matches = sessions.filter { $0.id == live_session && !$0.remote && !$0.stale && $0.kind == "main" && $0.parent == nil }
        return matches.count == 1 ? matches.first : nil
    }

    var latest: Double { latest_at ?? completed_at }
    let minutes: Int?
    let history: [OutcomeEntry]

    func title(hideAlias: Bool) -> String {
        if !hideAlias, let alias, !alias.isEmpty { return alias }
        return "\(ProviderStyle.style(for: provider).name) · \(id.prefix(6))"
    }

    var stateLabel: String {
        state == "needs_work" ? "Needs work" : state.capitalized
    }
}

struct OutcomeReport: Decodable, Sendable {
    struct Summary: Decodable, Sendable {
        let eligible, reviewed, accepted, needs_work, discarded, unreviewed, ignored, attempts: Int
        let first_pass, reworked, reopened, mature, reopened_7d: Int
        let entries, timed_entries, timed_accepted: Int
        let minutes: Int?
        let coverage, acceptance, first_pass_rate, rework_rate, reopen_rate: Double?
    }
    struct Group: Decodable, Sendable {
        let dimension, label: String
        let eligible, reviewed, accepted, first_pass, reworked: Int
    }
    struct Resources: Decodable, Sendable {
        let processed_tokens: Int?
        let status: String
    }
    let version, retention_days, total, offset: Int
    let enabled, partial: Bool
    let timezone, start, end: String
    let as_of: Double
    let summary: Summary
    let groups: [Group]
    let resources: Resources
    let rows: [OutcomeRow]

    func timestamp(_ epoch: Double) -> String {
        var style = Date.FormatStyle(date: .abbreviated, time: .shortened)
        if let zone = TimeZone(identifier: timezone) { style.timeZone = zone }
        return Date(timeIntervalSince1970: epoch).formatted(style)
    }
}

extension CoreModel {
    var supportsOutcomes: Bool { hello?.capabilities.contains("outcomes") == true }
}

@MainActor @Observable
final class OutcomeStore {
    enum Period: String, CaseIterable {
        case today = "Today", week = "7 days", month = "30 days", custom = "Custom"
        var title: String { rawValue }
    }

    let core: CoreModel
    var report: OutcomeReport?
    var period = Period.week
    var start = Calendar.current.date(byAdding: .day, value: -6, to: Date()) ?? Date()
    var end = Date()
    // Even a page of tasks with 500 history entries each fits in one frame.
    static let pageSize = 16
    enum Filter { case pending, needsWork, all }
    var filter = Filter.pending
    var queue: Bool { review && filter == .pending }
    var savedChange: (id: String, revision: Int)?
    private var preferredIndex: Int?
    var review = false
    var offset = 0
    var selection: String?
    var loading = false
    var saving = false
    var error: String?
    var notice: String?
    private var generation = 0
    @ObservationIgnored var read: @MainActor ([String: JSONValue]) async throws -> OutcomeReport
    @ObservationIgnored var write: @MainActor ([String: JSONValue]) async throws -> Void

    init(core: CoreModel) {
        self.core = core
        read = { try await core.request("outcomes_review", args: $0, as: OutcomeReport.self) }
        write = { args in
            let reply = try await core.send("outcomes_decide", args: args)
            guard reply.ok else { throw reply.error ?? CoreReplyError(code: "error") }
        }
    }

    static func day(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd"
        return formatter.string(from: date)
    }

    var query: [String: JSONValue] {
        var args: [String: JSONValue] = ["offset": .number(Double(offset)), "limit": .number(Double(Self.pageSize))]
        if review {
            args["days"] = .number(366)
            switch filter {
            case .pending: args["queue"] = .bool(true)
            case .needsWork: args["scope"] = .string("needs_work")
            case .all: args["scope"] = .string("all")
            }
        } else if period == .custom {
            args["start"] = .string(Self.day(start))
            args["end"] = .string(Self.day(end))
        } else {
            args["days"] = .number(period == .today ? 1 : period == .week ? 7 : 30)
        }
        return args
    }

    func targets(offset: Int) async throws -> OutcomeReport {
        try await read(["days": .number(366), "scope": .string("all"),
                        "offset": .number(Double(offset)), "limit": .number(Double(Self.pageSize))])
    }

    func reload(reset: Bool = false, background: Bool = false) async {
        generation += 1
        let token = generation
        if reset {
            offset = 0
            report = nil
        }
        guard core.connection.isConnected, core.supportsOutcomes else {
            loading = false
            error = core.connection.isConnected ? "Update the background service to review outcomes." :
                "The background service is offline. Any results shown are out of date."
            return
        }
        loading = true
        defer { if generation == token { loading = false } }
        do {
            let result = try await read(query)
            guard generation == token else { return }
            guard result.version == 1 else { throw CoreReplyError(code: "unsupported") }
            if result.rows.isEmpty && offset > 0 {
                offset = max(0, offset - Self.pageSize)
                await reload(background: background)
                return
            }
            let wasBrowsing = report?.rows.isEmpty == false
            report = result
            if !result.rows.contains(where: { $0.id == selection }) {
                let index = min(preferredIndex ?? 0, result.rows.count - 1)
                // A completion can push the selected task off this page.
                // Never direct a keyboard decision to a newly arrived row.
                selection = index >= 0 && !(background && wasBrowsing) ? result.rows[index].id : nil
            }
            preferredIndex = nil
            error = nil
        } catch {
            guard generation == token else { return }
            self.error = (error as? CoreReplyError)?.sentence ?? "Couldn’t refresh outcomes. Previous results may be out of date."
        }
    }

    @discardableResult
    func decide(_ row: OutcomeRow, action: String, fields: [String: JSONValue] = [:]) -> Task<Void, Never>? {
        guard !saving, report?.enabled == true, core.connection.isConnected, core.supportsOutcomes else { return nil }
        return submit(id: row.id, revision: row.revision, action: action, fields: fields)
    }

    @discardableResult
    func undoLast() -> Task<Void, Never>? {
        guard let change = savedChange, !saving, report?.enabled == true,
              core.connection.isConnected, core.supportsOutcomes else { return nil }
        return submit(id: change.id, revision: change.revision, action: "undo", fields: [:])
    }

    private func submit(id: String, revision: Int, action: String, fields: [String: JSONValue]) -> Task<Void, Never> {
        var args = fields
        args["action"] = .string(action)
        args["id"] = .string(id)
        args["revision"] = .number(Double(revision))
        let index = report?.rows.firstIndex { $0.id == id }
        savedChange = nil
        saving = true
        notice = nil
        return Task {
            defer { saving = false }
            do {
                try await write(args)
                let target = fields["target_id"]?.stringValue
                preferredIndex = index
                if action == "undo" { selection = id }
                if let target { selection = target }
                // Only undo our own write. A newer revision is a conflict.
                let prior = fields["target_revision"]?.intValue ?? revision
                if review && action != "undo" && prior < Int.max {
                    savedChange = (target ?? id, prior + 1)
                }
                notice = action == "undo" ? "Change undone." : "Saved."
                await reload()
            } catch {
                self.error = (error as? CoreReplyError)?.sentence ?? "Couldn’t confirm this change. Refresh before trying again."
            }
        }
    }
}
