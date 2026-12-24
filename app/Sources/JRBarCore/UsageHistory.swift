import Foundation

// The `usage_history` command (an app-proposed protocol extension, see
// app/README.md): `{provider, range}` → `{provider, range, days[], hours[],
// pricing?, account?}`. Days carry a calendar date, hours an ISO hour;
// both carry tokens in/out, cache reads and an estimated cost.

public enum UsageHistoryRange: String, CaseIterable, Sendable, Identifiable {
    case week = "7d"
    case month = "30d"
    case quarter = "90d"
    case year = "365d"

    public var id: String { rawValue }

    public var days: Int {
        switch self {
        case .week: return 7
        case .month: return 30
        case .quarter: return 90
        case .year: return 365
        }
    }

    public var label: String { rawValue }
}

public struct UsageHistoryDay: Codable, Hashable, Sendable, Identifiable {
    /// `YYYY-MM-DD` in the daemon's local calendar.
    public var date: String
    public var tokensIn: Int
    public var tokensOut: Int
    public var cacheRead: Int
    public var costUsd: Double?

    public var id: String { date }
    public var totalTokens: Int { tokensIn.saturatingAdd(tokensOut).saturatingAdd(cacheRead) }

    public init(date: String, tokensIn: Int = 0, tokensOut: Int = 0, cacheRead: Int = 0, costUsd: Double? = 0) {
        self.date = date
        self.tokensIn = tokensIn
        self.tokensOut = tokensOut
        self.cacheRead = cacheRead
        self.costUsd = UsageNumber.nonnegative(costUsd)
    }

    enum CodingKeys: String, CodingKey {
        case date
        case tokensIn = "tokens_in"
        case tokensOut = "tokens_out"
        case cacheRead = "cache_read"
        case costUsd = "cost_usd"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = try c.decodeIfPresent(String.self, forKey: .date) ?? ""
        tokensIn = c.contains(.tokensIn) ? try c.decode(Int.self, forKey: .tokensIn) : 0
        tokensOut = c.contains(.tokensOut) ? try c.decode(Int.self, forKey: .tokensOut) : 0
        cacheRead = c.contains(.cacheRead) ? try c.decode(Int.self, forKey: .cacheRead) : 0
        costUsd = c.amount(forKey: .costUsd)
    }

    /// The date as a `Date` at local midnight, for the chart's axis.
    public var day: Date? { HistoryDayParse.date(date) }
}

public struct UsageHistoryHour: Codable, Hashable, Sendable, Identifiable {
    /// `YYYY-MM-DDTHH:00` local, or an epoch under `at`.
    public var hour: String
    public var at: Double?
    public var tokensIn: Int
    public var tokensOut: Int
    public var cacheRead: Int
    public var costUsd: Double?

    public var id: String { hour }
    public var totalTokens: Int { tokensIn.saturatingAdd(tokensOut).saturatingAdd(cacheRead) }

    public init(hour: String, at: Double? = nil, tokensIn: Int = 0, tokensOut: Int = 0, cacheRead: Int = 0, costUsd: Double? = 0) {
        self.hour = hour
        self.at = at
        self.tokensIn = tokensIn
        self.tokensOut = tokensOut
        self.cacheRead = cacheRead
        self.costUsd = UsageNumber.nonnegative(costUsd)
    }

    enum CodingKeys: String, CodingKey {
        case hour, at
        case tokensIn = "tokens_in"
        case tokensOut = "tokens_out"
        case cacheRead = "cache_read"
        case costUsd = "cost_usd"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        hour = try c.decodeIfPresent(String.self, forKey: .hour) ?? ""
        at = c.optional(Double.self, forKey: .at)
        tokensIn = c.contains(.tokensIn) ? try c.decode(Int.self, forKey: .tokensIn) : 0
        tokensOut = c.contains(.tokensOut) ? try c.decode(Int.self, forKey: .tokensOut) : 0
        cacheRead = c.contains(.cacheRead) ? try c.decode(Int.self, forKey: .cacheRead) : 0
        costUsd = c.amount(forKey: .costUsd)
    }

    public var date: Date? {
        if let at, at.isFinite { return Date(timeIntervalSince1970: at) }
        return HistoryDayParse.hour(hour)
    }
}

/// Per-million-token prices the daemon used for `cost_usd`: the model's
/// own list price when its table row priced the records (`estimated ==
/// false`), else a stand-in's rate marked approximate.
public struct UsagePricing: Codable, Hashable, Sendable {
    public var inputPerMillion: Double?
    public var outputPerMillion: Double?
    public var cacheReadPerMillion: Double?
    public var asOf: String?
    /// The rate-table generation this quote was priced under
    /// (`jrbar-rates-v3`), when the daemon stamps it.
    public var tableVersion: String?
    /// The same flag as `estimated`: a stand-in rate is approximate, a
    /// model's own table row is a list price. Kept decoded-and-derived —
    /// the daemon writes it, and older daemons that hardcoded `true`
    /// stay honest because it is recomputed from `estimated` here.
    public var approximate: Bool
    public var currency: String
    /// The model this quote is for — the dominant model's own row, the
    /// Codex default, or the provider's reference stand-in.
    public var model: String?
    /// `table` / `family` / `override` / `codex_default` / `reference` —
    /// where the rate came from.
    public var source: String?
    /// The price row a stand-in rate was taken from (`gpt-6`).
    public var pricedAs: String?
    /// True when the rate is a stand-in, not the model's own table row.
    public var estimated: Bool

    public init(inputPerMillion: Double? = nil, outputPerMillion: Double? = nil, cacheReadPerMillion: Double? = nil,
                asOf: String? = nil, tableVersion: String? = nil, approximate: Bool = true, currency: String = "USD",
                model: String? = nil, source: String? = nil, estimated: Bool = false, pricedAs: String? = nil) {
        self.pricedAs = pricedAs
        self.inputPerMillion = inputPerMillion
        self.outputPerMillion = outputPerMillion
        self.cacheReadPerMillion = cacheReadPerMillion
        self.asOf = asOf
        self.tableVersion = tableVersion
        self.approximate = approximate
        self.currency = currency
        self.model = model
        self.source = source
        self.estimated = estimated
    }

    enum CodingKeys: String, CodingKey {
        case inputPerMillion = "input_per_mtok"
        case outputPerMillion = "output_per_mtok"
        case cacheReadPerMillion = "cache_read_per_mtok"
        case asOf = "as_of"
        case tableVersion = "table_version"
        case approximate, currency, model, source, estimated
        case pricedAs = "priced_as"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        inputPerMillion = try c.decodeIfPresent(Double.self, forKey: .inputPerMillion)
        outputPerMillion = try c.decodeIfPresent(Double.self, forKey: .outputPerMillion)
        cacheReadPerMillion = try c.decodeIfPresent(Double.self, forKey: .cacheReadPerMillion)
        asOf = try c.decodeIfPresent(String.self, forKey: .asOf)
        tableVersion = try c.decodeIfPresent(String.self, forKey: .tableVersion)
        currency = try c.decodeIfPresent(String.self, forKey: .currency) ?? "USD"
        model = try c.decodeIfPresent(String.self, forKey: .model)
        source = try c.decodeIfPresent(String.self, forKey: .source)
        pricedAs = try c.decodeIfPresent(String.self, forKey: .pricedAs)
        estimated = try c.decodeIfPresent(Bool.self, forKey: .estimated) ?? false
        // The wire's `approximate` says the same thing `estimated` does;
        // derive it here so a daemon that still hardcodes true cannot
        // call a list price approximate.
        approximate = estimated
    }
}

/// The last week's hours as a weekday × hour-of-day grid — when you burn
/// quota, at a glance, so long runs can be planned around resets.
/// `usage_history.hours` is exactly the last 7×24 hours, so each cell is
/// one real hour, never an average.
public struct UsagePunchCard: Equatable, Sendable {
    /// `cells[weekday][hour]` — weekday 0 is the calendar's first weekday.
    public var cells: [[Int]]
    public var peak: Int
    /// The weekday row labels in the grid's order ("Mon", "Tue", …).
    public var weekdayLabels: [String]

    public static func build(hours: [UsageHistoryHour], calendar: Calendar = .current) -> UsagePunchCard {
        var cells = Array(repeating: Array(repeating: 0, count: 24), count: 7)
        for hour in hours {
            guard let date = hour.date else { continue }
            let weekday = calendar.component(.weekday, from: date)          // 1...7, Sunday first
            let row = (weekday - calendar.firstWeekday + 7) % 7
            let column = calendar.component(.hour, from: date)
            cells[row][column] = cells[row][column].saturatingAdd(hour.totalTokens)
        }
        let symbols = calendar.shortWeekdaySymbols
        let labels = (0..<7).map { symbols[(calendar.firstWeekday - 1 + $0) % 7] }
        return UsagePunchCard(cells: cells, peak: cells.flatMap { $0 }.max() ?? 0, weekdayLabels: labels)
    }

    /// 0...1 of the week's busiest hour; 0 for an empty grid.
    public func intensity(_ weekday: Int, _ hour: Int) -> Double {
        guard peak > 0, cells.indices.contains(weekday), cells[weekday].indices.contains(hour) else { return 0 }
        return Double(cells[weekday][hour]) / Double(peak)
    }

    /// One grid cell: a weekday row and an hour column.
    public struct Cell: Hashable, Sendable {
        public var weekday: Int
        public var hour: Int

        public init(weekday: Int, hour: Int) {
            self.weekday = weekday
            self.hour = hour
        }
    }

    public static func cell(of date: Date, calendar: Calendar = .current) -> Cell {
        let weekday = (calendar.component(.weekday, from: date) - calendar.firstWeekday + 7) % 7
        return Cell(weekday: weekday, hour: calendar.component(.hour, from: date))
    }

    /// Every cell a window touched between `start` and `end` (epoch
    /// seconds), clipped to the grid's week — the hour it is in now
    /// included, even when it opened mid-hour. Empty when `start` is
    /// after `end`.
    public static func cells(from start: Double, to end: Double,
                             calendar: Calendar = .current) -> Set<Cell> {
        guard start.isFinite, start <= end,
              (Date.distantPast.timeIntervalSince1970...Date.distantFuture.timeIntervalSince1970).contains(end) else {
            return []
        }
        let first = max(start, end - 7 * 86_400)
        let hours = Int(clampingFinite: (end - first) / 3600, to: 0...168) ?? 0
        var cells: Set<Cell> = [cell(of: Date(timeIntervalSince1970: end), calendar: calendar)]
        for hour in 0...hours {
            let at = first + Double(hour) * 3600
            cells.insert(cell(of: Date(timeIntervalSince1970: at), calendar: calendar))
        }
        return cells
    }
}

/// One model's share of a range: `usage_history.models[]`.
public struct UsageHistoryModel: Codable, Hashable, Sendable, Identifiable {
    /// The model exactly as the transcript named it (`claude-opus-5-6`,
    /// `gpt-5.6-sol`). Rows kept from a deleted transcript carry the older
    /// price-row name (`opus`).
    public var model: String
    public var tokens: Int
    public var costUsd: Double?
    public var records: Int
    /// False when the model has no price at all: its dollars are a real
    /// absence, not a zero.
    public var priced: Bool
    /// True when a stand-in rate priced it.
    public var estimated: Bool
    /// The price row that stand-in rate came from (`gpt-6`).
    public var pricedAs: String?

    public var id: String { model }
    /// "Opus 4.5" — `ModelName`'s reading, the raw key when it has none.
    public var displayName: String { ModelName.display(model) ?? model }
    /// "No price for GPT-6.9 Nova yet. Using GPT-6." for a stand-in rate.
    public var estimateNote: String? { estimated ? Self.estimateNote(model: model, pricedAs: pricedAs) : nil }

    public static func estimateNote(model: String?, pricedAs: String?) -> String? {
        guard let model, let pricedAs else { return nil }
        let used = ModelName.display(pricedAs) ?? pricedAs
        if model == pricedAs { return "The exact model was not recorded. Using \(used)." }
        return "No price for \(ModelName.display(model) ?? model) yet. Using \(used)."
    }

    public init(model: String, tokens: Int, costUsd: Double? = 0, records: Int = 0, priced: Bool = true, estimated: Bool = false, pricedAs: String? = nil) {
        self.pricedAs = pricedAs
        self.model = model
        self.tokens = tokens
        self.costUsd = UsageNumber.nonnegative(costUsd)
        self.records = records
        self.priced = priced
        self.estimated = estimated
    }

    enum CodingKeys: String, CodingKey {
        case model, tokens, records, priced, estimated
        case pricedAs = "priced_as"
        case costUsd = "cost_usd"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        model = (try? c.decodeIfPresent(String.self, forKey: .model)) ?? "unknown"
        tokens = (try? c.decodeIfPresent(Int.self, forKey: .tokens)) ?? 0
        costUsd = c.amount(forKey: .costUsd)
        records = (try? c.decodeIfPresent(Int.self, forKey: .records)) ?? 0
        priced = (try? c.decodeIfPresent(Bool.self, forKey: .priced)) ?? true
        pricedAs = try? c.decodeIfPresent(String.self, forKey: .pricedAs)
        estimated = (try? c.decodeIfPresent(Bool.self, forKey: .estimated)) ?? false
    }
}

/// The account behind a provider's usage: plan name, a label (an email or
/// an org), and how the daemon knows (`official`, `derived`, `manual`).
public struct UsageAccount: Codable, Hashable, Sendable {
    public var id: String?
    public var plan: String?
    public var label: String?
    public var fidelity: String?

    public init(plan: String? = nil, label: String? = nil, fidelity: String? = nil, id: String? = nil) {
        self.id = id
        self.plan = plan
        self.label = label
        self.fidelity = fidelity
    }
}

public struct UsageHistory: Codable, Hashable, Sendable {
    public var provider: String
    public var range: String
    public var days: [UsageHistoryDay]
    public var hours: [UsageHistoryHour]
    public var pricing: UsagePricing?
    public var account: UsageAccount?
    /// How many transcript records the scan counted; 0 means the provider
    /// has no local records at all (as opposed to a range with none).
    public var records: Int?
    /// True while the daemon's scan is still running and these rows are
    /// what it has so far; a `usage_history_ready` event follows.
    public var partial: Bool
    /// The rows are a previous reading while a background refresh runs.
    public var stale: Bool
    public private(set) var hasUnreadableRows = false
    /// How many transcripts the scan has not finished reading: it reads a
    /// large history in bounded passes and carries on from where each stopped.
    /// 0 once every transcript in the range is read.
    public var readingFiles: Int = 0
    /// Counted records priced at a reference stand-in rather than their
    /// model's own row (T24: estimates stay labeled).
    public var estimatedRecords: Int
    /// Counted records whose model has no price at all — their tokens are
    /// in the rows; the cost they contributed is a real absence.
    public var unpricedRecords: Int
    public var unpricedModels: [String]
    /// Tokens and dollars per model over the range, most tokens first —
    /// empty from a daemon that predates the split.
    public var models: [UsageHistoryModel] = []
    /// Where the rows come from: `local` (this Mac's own records) or `none`
    /// (this provider keeps no token history here). Nil from a daemon that
    /// predates the field, which is read as `local`.
    public var historySource: String?
    /// False when this provider keeps no token history on this Mac: its zero
    /// rows are an absence, not a quiet range.
    public var hasLocalSource: Bool { historySource != "none" }

    public init(provider: String, range: String, days: [UsageHistoryDay] = [], hours: [UsageHistoryHour] = [], pricing: UsagePricing? = nil,
                account: UsageAccount? = nil, records: Int? = nil, partial: Bool = false,
                estimatedRecords: Int = 0, unpricedRecords: Int = 0, unpricedModels: [String] = [], stale: Bool = false) {
        self.provider = provider
        self.range = range
        self.days = days
        self.hours = hours
        self.pricing = pricing
        self.account = account
        self.records = records
        self.partial = partial
        self.stale = stale
        self.estimatedRecords = estimatedRecords
        self.unpricedRecords = unpricedRecords
        self.unpricedModels = unpricedModels
    }

    enum CodingKeys: String, CodingKey {
        case provider, range, days, hours, pricing, account, records, partial, stale, models
        case readingFiles = "reading_files"
        case historySource = "history_source"
        case estimatedRecords = "estimated_records"
        case unpricedRecords = "unpriced_records"
        case unpricedModels = "unpriced_models"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        provider = try c.decodeIfPresent(String.self, forKey: .provider) ?? ""
        range = try c.decodeIfPresent(String.self, forKey: .range) ?? ""
        let dayRows = c.contains(.days) ? try c.decode(LenientRows<UsageHistoryDay>.self, forKey: .days) : nil
        let hourRows = c.contains(.hours) ? try c.decode(LenientRows<UsageHistoryHour>.self, forKey: .hours) : nil
        days = dayRows?.values ?? []
        hours = hourRows?.values ?? []
        hasUnreadableRows = dayRows?.discarded == true || hourRows?.discarded == true
        if hasUnreadableRows, !days.contains(where: { $0.totalTokens > 0 || ($0.costUsd ?? 0) > 0 }),
           !hours.contains(where: { $0.totalTokens > 0 || ($0.costUsd ?? 0) > 0 }) {
            throw DecodingError.dataCorruptedError(forKey: .days, in: c, debugDescription: "Usage history has no usable totals.")
        }
        pricing = c.optional(UsagePricing.self, forKey: .pricing)
        account = c.optional(UsageAccount.self, forKey: .account)
        records = hasUnreadableRows ? nil : try? c.decodeIfPresent(Int.self, forKey: .records)
        partial = (try? c.decodeIfPresent(Bool.self, forKey: .partial)) ?? false
        let reportedStale = try c.decodeIfPresent(Bool.self, forKey: .stale) ?? false
        stale = reportedStale || hasUnreadableRows
        readingFiles = max(0, (try? c.decodeIfPresent(Int.self, forKey: .readingFiles)) ?? 0)
        estimatedRecords = (try? c.decodeIfPresent(Int.self, forKey: .estimatedRecords)) ?? 0
        unpricedRecords = (try? c.decodeIfPresent(Int.self, forKey: .unpricedRecords)) ?? 0
        unpricedModels = c.rows(String.self, forKey: .unpricedModels)
        models = c.rows(UsageHistoryModel.self, forKey: .models)
        historySource = c.optional(String.self, forKey: .historySource)
    }

    /// Newest day first, the days that carried anything — ccusage's daily
    /// report, for the card's "By day" table.
    public var activeDaysNewestFirst: [UsageHistoryDay] {
        days.filter { $0.totalTokens > 0 || ($0.costUsd ?? 0) > 0 }.reversed()
    }

    /// True while the dollars are approximate: the headline quote is a
    /// stand-in (`pricing.estimated`), some counted record was priced at
    /// a reference rate, or no table was reported at all. The UI prefixes
    /// approximate costs with `≈`; a fully table-priced range drops it.
    public var costsApproximate: Bool {
        (pricing?.estimated ?? true) || estimatedRecords > 0
    }

    /// The share of the range's tokens priced at a stand-in rate, 0...1.
    public var estimatedTokenShare: Double {
        let total = models.reduce(0.0) { $0 + Double($1.tokens) }
        let estimated = models.filter(\.estimated).reduce(0.0) { $0 + Double($1.tokens) }
        return total > 0 ? estimated / total : 0
    }

    /// Tokens were counted and not one dollar could be priced: no price table
    /// at all, or every record unpriced. The sum is then an absence, and a
    /// "$0.00" beside millions of tokens would read as free.
    public var costIsUnpriced: Bool {
        !hasUnreadableRows && (totalCost == 0 || days.allSatisfy { $0.costUsd == nil }) && totalTokens > 0
            && (pricing == nil || unpricedRecords > 0)
    }

    /// The range's dollars as the headline says them: "≈ $12.40" while
    /// approximate, and "No price" when nothing could be priced.
    public var costHeadline: String {
        if costIsUnpriced { return "No price" }
        guard let cost = totalCost else { return "—" }
        let amount = UsageFormat.cost(cost, currency: pricing?.currency ?? "USD")
        return (costsApproximate ? "≈ " : "") + amount
    }

    public var isEmpty: Bool { days.isEmpty && hours.isEmpty }
    /// The scan *finished* and found nothing for this provider on this
    /// Mac. A partial answer is a scan still running, not a verdict — and
    /// the daemon pads its answer with a row per day whether or not it
    /// read anything, so an all-zero month with no records is this, not a
    /// month that happened to be quiet.
    public var hasNoLocalRecords: Bool { records == 0 && !partial && !stale && (isEmpty || totalTokens == 0) }
    public var totalCost: Double? {
        guard !hasUnreadableRows else { return nil }
        let costs = days.compactMap { UsageNumber.nonnegative($0.costUsd) }
        guard costs.count == days.count else { return nil }
        return UsageNumber.sum(costs)
    }
    public var totalTokens: Int { days.reduce(0) { $0.saturatingAdd($1.totalTokens) } }
    public var totalCacheRead: Int { days.reduce(0) { $0.saturatingAdd($1.cacheRead) } }
    public var totalInput: Int { days.reduce(0) { $0.saturatingAdd($1.tokensIn) } }

    /// What the cache reads would have cost at the input price minus what
    /// they cost at the cache price; nil without both prices.
    public var cacheSavings: Double? {
        // One headline rate cannot price savings across different models.
        guard !hasUnreadableRows, Set(models.map(\.model)).count <= 1, unpricedRecords == 0,
              let pricing, let input = pricing.inputPerMillion, let cache = pricing.cacheReadPerMillion,
              input.isFinite, cache.isFinite, cache >= 0, input > cache else { return nil }
        return Double(totalCacheRead) / 1_000_000 * (input - cache)
    }

    /// Share of all input-side tokens served from cache, 0...1.
    public var cacheShare: Double? {
        guard !hasUnreadableRows else { return nil }
        let input = totalInput
        let cache = totalCacheRead
        guard input >= 0, cache >= 0 else { return nil }
        let base = Double(input) + Double(cache)
        guard base > 0 else { return nil }
        return Double(cache) / base
    }
}
