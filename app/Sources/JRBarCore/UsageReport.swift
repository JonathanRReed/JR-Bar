import Foundation

/// `usage_report`: tokens and estimated cost for some days, by project.
/// docs/CORE-PROTOCOL.md, "Usage report".
public struct UsageReport: Decodable, Equatable, Sendable {
    public struct Row: Decodable, Equatable, Sendable {
        /// Nil is the unknown project, and the total.
        public var name: String?
        public var tokens: Int
        public var costUsd: Double
        /// Nil when nothing in the report has a price.
        public var costSharePct: Double?
        public var estimatedTokens: Int
        public var unpricedTokens: Int
        public var agents: Int

        public var isUnpriced: Bool { tokens > 0 && unpricedTokens == tokens }

        enum CodingKeys: String, CodingKey {
            case name, tokens, agents
            case costUsd = "cost_usd"
            case costSharePct = "cost_share_pct"
            case estimatedTokens = "estimated_tokens"
            case unpricedTokens = "unpriced_tokens"
        }
    }

    public var pricesAsOf: String
    public var rows: [Row]
    public var total: Row
    public var readingFiles: Int
    public var unreadFiles: Int
    public var unreadProviders: [String]

    enum CodingKeys: String, CodingKey {
        case rows, total
        case pricesAsOf = "prices_as_of"
        case readingFiles = "reading_files"
        case unreadFiles = "unread_files"
        case unreadProviders = "unread_providers"
    }

    /// The days a range covers, today included, as the daemon writes them.
    public static func days(_ range: UsageHistoryRange, endingOn now: Date, timeZone: TimeZone = .current) -> (from: String, to: String) {
        let calendar = HistoryDayParse.wireCalendar(timeZone: timeZone)
        let first = calendar.date(byAdding: .day, value: 1 - range.days, to: now) ?? now
        func day(_ date: Date) -> String {
            let parts = calendar.dateComponents([.year, .month, .day], from: date)
            return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
        }
        return (day(first), day(now))
    }
}

extension CoreModel {
    /// The report by project. It can wait behind a chart scan.
    public func usageReport(from: String, to: String) async throws -> UsageReport {
        let reply = try await send("usage_report", args: ["from": .string(from), "to": .string(to)], timeout: 150)
        guard reply.ok else { throw reply.error ?? CoreReplyError(code: "error", message: "usage_report failed") }
        return try await ReplyDecoding.decodeOffMain(UsageReport.self, from: reply.result)
    }
}
