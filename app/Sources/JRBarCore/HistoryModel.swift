import Foundation

/// One `list_history` row: something that happened to a session.
public struct CoreHistoryRow: Codable, Hashable, Sendable, Identifiable {
    public var at: Double
    /// `started`, `completed`, `asked`, `answered`, `failed`, `ended`.
    public var kind: String
    public var provider: String?
    public var instance: String?
    public var instanceLabel: String?
    public var session: String?
    public var label: String?
    public var detail: String?
    /// Seconds the thing took, when the daemon knows (a completed run, an answered ask).
    public var duration: Double?
    /// On a `not_running` row, how many sessions finished in the gap.
    public var finished: Int?
    /// True when the row is newer than the daemon's `last_seen` watermark —
    /// everything recorded since the History window last looked, however the
    /// Mac spent that time (asleep, locked, or simply unopened).
    public var unseen: Bool

    /// Two rows can share a moment, a kind and a name (a poll that crosses
    /// the 75 and the 90 percent lines at once), so the detail is part of
    /// who a row is.
    public var id: String {
        let base = "\(at)|\(kind)|\(session ?? "")|\(label ?? "")|\(detail ?? "")"
        guard let instance, !instance.isEmpty, instance != "default" else { return base }
        return "\(base)|\(instance)"
    }

    /// The shared session title, without an opaque id fallback.
    public var displayLabel: String {
        let providerID = provider ?? session?.split(separator: ":").first.map(String.init) ?? ""
        let providerName = SessionLabel.providerName(providerID)
        if session == nil && ((label ?? "").isEmpty || label?.caseInsensitiveCompare(providerName) == .orderedSame) {
            return providerName
        }
        let text = SessionLabel.display(label: label, shortId: nil, id: session ?? "", provider: providerID)
        if text.isEmpty { return SessionLabel.providerName(providerID) }
        return text
    }

    public var displayTitle: String {
        guard session != nil else { return displayLabel }
        return SessionLabel.display(label: label, shortId: nil, id: session ?? "", provider: provider ?? session?.split(separator: ":").first.map(String.init) ?? "", detail: detail)
    }

    public var detailIsTitle: Bool { displayTitle != displayLabel }

    /// Older journals stored a generated session name in the detail line.
    public var displayDetail: String? {
        guard let detail, !detail.isEmpty else { return nil }
        guard let session, !QuotaAccountCaption.isQuota(kind) else { return detail }
        if detailIsTitle { return nil }
        let providerID = provider ?? session.split(separator: ":").first.map(String.init) ?? ""
        let text = SessionLabel.display(label: detail, shortId: nil, id: session, provider: providerID)
        let fallback = SessionLabel.display(label: nil, shortId: nil, id: session, provider: providerID)
        return text == fallback || text == displayTitle ? nil : text
    }


    public init(at: Double, kind: String, provider: String? = nil, session: String? = nil, label: String? = nil,
                detail: String? = nil, duration: Double? = nil, unseen: Bool = false, instance: String? = nil, instanceLabel: String? = nil,
                finished: Int? = nil) {
        self.at = at
        self.kind = kind
        self.provider = provider
        self.instance = instance
        self.instanceLabel = instanceLabel
        self.session = session
        self.label = label
        self.detail = detail
        self.duration = duration
        self.finished = finished
        self.unseen = unseen
    }

    enum CodingKeys: String, CodingKey {
        case at, kind, provider, session, label, detail, duration, finished, unseen, instance
        case instanceLabel = "instance_label"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        at = try c.decodeIfPresent(Double.self, forKey: .at) ?? 0
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "event"
        provider = c.optional(String.self, forKey: .provider)
        instance = c.optional(String.self, forKey: .instance)
        instanceLabel = c.optional(String.self, forKey: .instanceLabel)
        session = c.optional(String.self, forKey: .session)
        label = c.optional(String.self, forKey: .label)
        detail = c.optional(String.self, forKey: .detail)
        duration = c.optional(Double.self, forKey: .duration)
        finished = c.optional(Int.self, forKey: .finished)
        unseen = c.optional(Bool.self, forKey: .unseen) ?? false
    }

    public func displayTitle(privacyMode: Bool?) -> String {
        let original = displayTitle
        guard QuotaAccountCaption.isQuota(kind), let provider, !provider.isEmpty else { return original }
        let name = SessionLabel.providerName(provider)
        let caption = QuotaAccountCaption.provider(provider, instance: instance, label: instanceLabel, privacyMode: privacyMode)
        guard caption != name else { return original }
        if original.caseInsensitiveCompare(name) == .orderedSame { return caption }
        if original.range(of: name + " ", options: [.anchored, .caseInsensitive]) != nil {
            return caption + String(original.dropFirst(name.count))
        }
        let sourceLabel = label?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if sourceLabel.range(of: name + " ", options: [.anchored, .caseInsensitive]) != nil {
            // SessionLabel removes the provider prefix from the ordinary title.
            return "\(caption) \(original)"
        }
        return "\(original) · \(caption)"
    }

    public var date: Date { Date(timeIntervalSince1970: at) }

    /// True for the row that says JR-Bar was not running while agents worked.
    public var isGap: Bool { kind == "not_running" }

    /// "1:10 PM to 3:02 PM. 14 sessions finished in that time.", nil on any
    /// other row. A gap that began on an earlier day names that day.
    public func gapDetail(calendar: Calendar = .current, locale: Locale = .autoupdatingCurrent) -> String? {
        guard isGap, let duration, duration.isFinite, at.isFinite else { return nil }
        let start = at - duration
        let sameDay = calendar.isDate(Date(timeIntervalSince1970: start), inSameDayAs: date)
        let from = UsageDateFormatters.shared.withFormatter(locale: locale, timeZone: calendar.timeZone,
                                                            format: .template(sameDay ? "jm" : "MMMdjm")) {
            $0.string(from: Date(timeIntervalSince1970: start))
        }
        let until = UsageTime.clock(at, locale: locale, timeZone: calendar.timeZone)
        let outcome: String
        switch finished ?? 0 {
        case ..<1: outcome = "Agents were working in that time."
        case 1: outcome = "1 session finished in that time."
        case let count: outcome = "\(count) sessions finished in that time."
        }
        return "\(from) to \(until). \(outcome)"
    }

    /// "JR-Bar was not running from 1:10 PM to 3:02 PM. 14 sessions finished in that time."
    public func gapLine(calendar: Calendar = .current, locale: Locale = .autoupdatingCurrent) -> String? {
        gapDetail(calendar: calendar, locale: locale).map { "JR-Bar was not running from \($0)" }
    }

    /// The kinds the daemon's `list_history` emits (`completed`, `asked`,
    /// `failed`, `quota_crossed`, `ask_expired`, `not_running`) plus the ones older
    /// documents carried.
    public static let kinds = ["started", "completed", "asked", "answered", "failed", "ended",
                               "quota_crossed", "ask_expired", "not_running"]

    /// "Started", "Needed you", "Answered", "Finished", "Failed", "Ended",
    /// "Quota crossed", "Ask expired unanswered", "Not running".
    public var kindWord: String {
        switch kind {
        case "started": return "Started"
        case "completed": return "Finished"
        case "asked": return "Needed you"
        case "answered": return "Answered"
        case "failed": return "Failed"
        case "ended": return "Ended"
        case "quota_crossed": return "Quota crossed"
        case "ask_expired": return "Ask expired unanswered"
        case "not_running": return "Not running"
        default: return EventKindWords.title(kind)
        }
    }
}

/// The History window's filter: provider chips, kind chips and free text.
/// Empty sets mean "everything".
public struct HistoryFilter: Equatable, Sendable {
    public var providers: Set<String> = []
    public var kinds: Set<String> = []
    public var text: String = ""
    /// One calendar day (local midnight), when the Overview's heatmap
    /// sent History to it; nil is every day.
    public var day: Date?

    public init(providers: Set<String> = [], kinds: Set<String> = [], text: String = "", day: Date? = nil) {
        self.providers = providers
        self.kinds = kinds
        self.text = text
        self.day = day
    }

    public var isEmpty: Bool {
        providers.isEmpty && kinds.isEmpty && text.trimmingCharacters(in: .whitespaces).isEmpty && day == nil
    }

    public func matches(_ row: CoreHistoryRow) -> Bool {
        if let day, !Calendar.current.isDate(row.date, inSameDayAs: day) { return false }
        if !providers.isEmpty, !providers.contains(row.provider ?? "") { return false }
        if !kinds.isEmpty, !kinds.contains(row.kind) { return false }
        return matchesOwnWords(row)
    }

    /// The text test against the row's own words (label, detail,
    /// provider, session id, kind); an empty text passes.
    public func matchesOwnWords(_ row: CoreHistoryRow) -> Bool {
        let needle = text.trimmingCharacters(in: .whitespaces).lowercased()
        guard !needle.isEmpty else { return true }
        let haystack = [row.label, row.detail, row.provider, row.session, row.kindWord].compactMap { $0?.lowercased() }
        return haystack.contains { $0.contains(needle) }
    }

    public func apply(_ rows: [CoreHistoryRow]) -> [CoreHistoryRow] {
        rows.filter(matches)
    }
}

/// Rows for one calendar day, newest first.
public struct HistoryDay: Identifiable, Equatable, Sendable {
    public var date: Date
    public var title: String
    /// One row per run of consecutive rows about one session: the newest.
    public var rows: [CoreHistoryRow]
    /// A row's id → the older rows of its session folded under it,
    /// newest first. Absent for a row that stands alone.
    public var folded: [String: [CoreHistoryRow]] = [:]
    public var id: Date { date }

    public init(date: Date, title: String, rows: [CoreHistoryRow], folded: [String: [CoreHistoryRow]] = [:]) {
        self.date = date
        self.title = title
        self.rows = rows
        self.folded = folded
    }
}

public enum HistoryGrouping {
    /// Consecutive rows (newest first) about one session fold under the
    /// newest, so a session that ended forty turns in a row reads as one
    /// row, not forty. A failure never folds and never takes others in:
    /// it stays its own red row. Rows with no session stand alone.
    public static func fold(_ rows: [CoreHistoryRow]) -> (rows: [CoreHistoryRow], folded: [String: [CoreHistoryRow]]) {
        var heads: [CoreHistoryRow] = []
        var folded: [String: [CoreHistoryRow]] = [:]
        for row in rows {
            if let head = heads.last, let session = row.session, !session.isEmpty, head.session == session,
               head.kind != "failed", row.kind != "failed" {
                folded[head.id, default: []].append(row)
            } else {
                heads.append(row)
            }
        }
        return (heads, folded)
    }

    /// "Finished ×2 · Started": what a folded row stands for beyond itself.
    public static func foldedSummary(_ rows: [CoreHistoryRow]) -> String {
        var order: [String] = []
        var counts: [String: Int] = [:]
        for row in rows {
            if counts[row.kind] == nil { order.append(row.kind) }
            counts[row.kind, default: 0] += 1
        }
        return order.map { kind in
            let word = CoreHistoryRow(at: 0, kind: kind).kindWord
            let count = counts[kind] ?? 0
            return count > 1 ? "\(word) ×\(count)" : word
        }.joined(separator: " · ")
    }

    /// Groups newest first, folding each day's consecutive rows of one
    /// session (`fold`); titles are Today, Yesterday, then a weekday and
    /// date. `now` and `calendar` are injectable for tests.
    public static func days(_ rows: [CoreHistoryRow], now: Date = Date(), calendar: Calendar = .current) -> [HistoryDay] {
        var buckets: [Date: [CoreHistoryRow]] = [:]
        for row in rows.firstRows(by: \.id) where row.at.isFinite {
            buckets[calendar.startOfDay(for: row.date), default: []].append(row)
        }
        let today = calendar.startOfDay(for: now)
        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.setLocalizedDateFormatFromTemplate("EEEE d MMMM")
        return buckets.keys.sorted(by: >).map { day in
            let title: String
            if day == today { title = "Today" }
            else if let yesterday = calendar.date(byAdding: .day, value: -1, to: today), day == yesterday { title = "Yesterday" }
            else { title = formatter.string(from: day) }
            let run = fold(buckets[day]!.sorted { TimestampOrder.newest($0.at, $1.at) })
            return HistoryDay(date: day, title: title, rows: run.rows, folded: run.folded)
        }
    }
}

/// "While you were away: 2 finished, 1 needed you" — built from the unseen
/// rows at the top of the history, counting sessions rather than rows: a
/// session that finished eight turns while you were out finished once
/// here. Nil when the newest row was seen.
public struct AwaySummary: Equatable, Sendable {
    public var rows: [CoreHistoryRow]
    public var since: Date
    /// Kind → how many sessions had a row of that kind in the run. A row
    /// with no session (a quota crossing) counts on its own.
    public var counts: [String: Int]
    /// How many sessions the run covers, sessionless rows each as one.
    public var sessions: Int
    /// The newest time JR-Bar was not running while agents worked, if the
    /// run has one. It is about JR-Bar, so it is not counted above.
    public var gap: CoreHistoryRow? { rows.first(where: \.isGap) }

    public var text: String {
        let order = ["completed", "asked", "failed", "answered", "started", "quota_crossed", "ask_expired", "ended"]
        let parts = order.compactMap { kind -> String? in
            guard let count = counts[kind], count > 0 else { return nil }
            switch kind {
            case "completed": return "\(count) finished"
            case "asked": return count == 1 ? "1 needed you" : "\(count) needed you"
            case "failed": return "\(count) failed"
            case "answered": return "\(count) answered"
            case "started": return "\(count) started"
            case "quota_crossed": return count == 1 ? "1 quota crossing" : "\(count) quota crossings"
            case "ask_expired": return count == 1 ? "1 ask expired unanswered" : "\(count) asks expired unanswered"
            default: return "\(count) ended"
            }
        }
        let fallback = sessions == 1 ? "1 session" : "\(sessions) sessions"
        return "While you were away: " + (parts.isEmpty ? fallback : parts.joined(separator: ", "))
    }

    /// Only a run of unseen rows at the newest end counts as "away"; older
    /// unseen rows have been scrolled past already.
    public static func make(from rows: [CoreHistoryRow]) -> AwaySummary? {
        let newestFirst = rows.firstRows(by: \.id).filter { $0.at.isFinite }.sorted { TimestampOrder.newest($0.at, $1.at) }
        var run: [CoreHistoryRow] = []
        for row in newestFirst {
            guard row.unseen else { break }
            run.append(row)
        }
        guard !run.isEmpty else { return nil }
        var seen: [String: Set<String>] = [:]
        var everyone: Set<String> = []
        for row in run where !row.isGap {
            let who = row.session.flatMap { $0.isEmpty ? nil : $0 } ?? "row:\(row.id)"
            seen[row.kind, default: []].insert(who)
            everyone.insert(who)
        }
        return AwaySummary(rows: run, since: run.last!.date, counts: seen.mapValues(\.count),
                           sessions: everyone.count)
    }
}
