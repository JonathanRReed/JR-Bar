import Foundation
import Synchronization

/// Names shown in windows, menus, search, accessibility and documentation.
public enum SurfaceWords {
    public static let statusItem = "Status item"
    public static let panel = "Panel"
    public static let screenBar = "Screen Bar"
    public static let notchIsland = "Notch island"
    public static let toys = "Toys"
    public static let macControls = "Mac controls"
    public static let shelfSwitches = "Shelf switches"
    public static let agents = "Agents"
    public static let summary = "Summary"
    public static let usageCenter = "Usage Center"
    public static let studio = "Studio"
    public static let creatorMicro = "Creator Micro"
    public static let history = "History"
    public static let palette = "Command Palette"
    public static let settings = "Settings"
    public static let whatsNew = "What's New"
    public static let backgroundService = "background service"

    // U5 utility and toy card names.
    public static let hiddenItemsList = "Hidden Items List"
}

/// The Settings pages by the names the sidebar shows, and the one place a
/// sentence, a button or a Setup step gets a page's name. `SettingsStore.Page.title`
/// reads these, so a sentence that points at a page cannot drift from the
/// sidebar. Advanced is the sheet the pages open, named here so a path into it
/// is spelled one way too.
public enum SettingsPageNames {
    public static let general = "General"
    public static let agents = SurfaceWords.agents
    public static let alerts = "Alerts"
    public static let lights = "Lights"
    public static let notchAndTools = "Notch & Tools"
    public static let toys = SurfaceWords.toys
    public static let advanced = "Advanced"

    /// The sidebar, top to bottom.
    public static let sidebar = [general, agents, alerts, lights, notchAndTools, toys]

    /// Every name a sentence may point at: the sidebar and the Advanced sheet.
    public static let reachable = sidebar + [advanced]

    /// "Settings › Agents", "Settings › Lights › Brightness": the way every
    /// sentence spells a trip into Settings.
    public static func path(_ names: String...) -> String {
        ([SurfaceWords.settings] + names).joined(separator: " › ")
    }
}

public enum MenuBarOptionWords {
    public static let hideAllWhileActiveTitle = "Hide all menu bar items"
    public static let hideAllWhileActive = hideAllWhileActiveTitle.lowercased()
}

/// Foundation-only wording shared by daemon facts and every app view.
public enum StatusMarkWords {
    public static let showHiddenItems = "Show Hidden Items"

    public static func asks(_ count: Int) -> String {
        count == 1 ? "1 ask" : "\(count) asks"
    }

    public static func working(_ count: Int) -> String { "\(count) working" }
    public static func failed(_ count: Int) -> String { "\(count) failed" }

    public static func quota(provider: String, used: Double, estimated: Bool) -> String {
        "\(provider) \(estimated ? "~" : "")\(UsageNumber.used(used))"
    }
}

public enum UsageNumber {
    public static func nonnegative(_ value: Double?) -> Double? {
        guard let value, value.isFinite, value >= 0 else { return nil }
        return value
    }

    public static func sum<T: Sequence>(_ values: T) -> Double? where T.Element == Double {
        nonnegative(values.reduce(0, +))
    }

    /// A whole percent for values such as brightness and cache share.
    public static func roundedPercent(_ percent: Double, unit: String = "%") -> String {
        guard let number = Int(clampingFinite: percent.rounded()) else { return "—" }
        return "\(number)" + unit
    }

    public static func thresholdPercent(_ value: Double) -> String {
        guard let number = Int(clampingFinite: value) else { return "—" }
        return "\(number) %"
    }

    public static func percent(_ used: Double?, showUnit: Bool = true) -> String {
        guard let used, used.isFinite else { return "—" }
        let number = String(UsageWindowLabel.wholeUsed(used))
        return number + (showUnit ? "%" : "")
    }

    /// Quota percentages always describe the amount used.
    public static func used(_ value: Double?) -> String {
        guard let value = nonnegative(value) else { return "No reading" }
        return percent(value) + " used"
    }

    public enum QuotaTone: Equatable, Sendable { case normal, attention, failure }

    public static func quotaTone(_ value: Double?, threshold: Double = 90) -> QuotaTone {
        guard let value, value.isFinite else { return .normal }
        if UsageWindowLabel.wholeUsed(value) >= 100 { return .failure }
        return value >= threshold ? .attention : .normal
    }

    public static func missingReading(age: Double?) -> String {
        guard let age, age.isFinite, age >= 0 else { return "No reading" }
        return "No reading for " + UsageTime.duration(age)
    }

    public static func rate(_ value: Double, approximate: Bool = false) -> String {
        guard value.isFinite, value >= 0 else { return "—" }
        let number = String(format: value >= 10 ? "%.0f" : "%.1f", value)
        return (approximate ? "≈ " : "") + number + "%/h"
    }

    /// A budget rounds down so its displayed limit never promises extra quota.
    public static func rateLimit(_ value: Double) -> String {
        guard value.isFinite, value > 0 else { return "≤ 0.0%/h" }
        var places = value >= 10 ? 0 : 1
        var scale = pow(10.0, Double(places))
        while value * scale < 1, places < 6 { places += 1; scale *= 10 }
        return String(format: "≤ %.*f%%/h", places, floor(value * scale) / scale)
    }
}

public enum UsageRunOutStyle: String, CaseIterable, Sendable {
    case timeLeft = "time_left"
    case clock

    public init(setting: String?) { self = Self(rawValue: setting ?? "") ?? .timeLeft }
}

public enum UsageTime {
    public static func settingMinutes(_ value: Double) -> String {
        "\(Int(saturating: value.rounded())) min" // jrbar-token-exception: a setting value keeps the SI space
    }

    public static func spokenMinutes(_ value: Int) -> String {
        value == 1 ? "1 minute" : "\(value) minutes"
    }

    /// The calendar heads-up is part of the frozen notch copy.
    public static func notchCalendarCountdown(to start: Double, now: Date) -> String {
        let seconds = start - now.timeIntervalSince1970
        guard seconds > 30 else { return "now" }
        return "in \(Int(saturating: ceil(seconds / 60))) min" // jrbar-token-exception: frozen notch calendar copy
    }

    /// "45s", "12m 30s", "1h", "1h 05m", "3d", "3d 4h". A whole hour or
    /// day drops the zeros: "1h", never "1h 00m". The daemon's
    /// `jrbar.duration_words.duration` says the same.
    public static func duration(_ seconds: Double) -> String {
        guard seconds.isFinite else { return "unknown" }
        let whole = Int(saturating: max(0, seconds))
        if whole < 60 { return "\(whole)s" }
        let minutes = whole / 60
        if minutes < 60 {
            let rest = whole % 60
            return rest == 0 ? "\(minutes)m" : "\(minutes)m \(rest)s"
        }
        let hours = minutes / 60
        if hours < 24 {
            let rest = minutes % 60
            return rest == 0 ? "\(hours)h" : String(format: "%dh %02dm", hours, rest)
        }
        let days = hours / 24
        let restHours = hours % 24
        return restHours == 0 ? "\(days)d" : "\(days)d \(restHours)h"
    }

    public static func ago(_ seconds: Double) -> String {
        guard seconds.isFinite else { return "unknown" }
        return seconds < 30 ? "now" : "\(duration(seconds)) ago"
    }

    public static func relative(to epoch: Double, now: Date) -> String {
        let seconds = epoch - now.timeIntervalSince1970
        guard seconds.isFinite else { return "unknown" }
        return seconds < 30 ? "now" : "in \(duration(seconds))"
    }

    /// The notch rounds reset countdowns to minutes and keeps the legacy text.
    public static func countdown(to epoch: Double, now: Date) -> String {
        let seconds = Int(saturating: epoch - now.timeIntervalSince1970)
        if seconds < 1 { return "reset — waiting for a new reading" }
        let minutes = max(1, (seconds + 30) / 60)
        return "resets in \(duration(Double(minutes) * 60))"
    }

    public static func clock(_ epoch: Double, locale: Locale = .autoupdatingCurrent,
                             timeZone: TimeZone = .current) -> String {
        guard epoch.isFinite else { return "" }
        return UsageDateFormatters.shared.withFormatter(locale: locale, timeZone: timeZone,
                                                        format: .template("jm")) {
            $0.string(from: Date(timeIntervalSince1970: epoch))
        }
    }

    /// When a logged event happened, to the second, in the person's own clock:
    /// "12:56:32 PM" today, "Oct 25, 12:56:32 PM" on any other day.
    public static func eventStamp(_ epoch: Double, now: Double, locale: Locale = .autoupdatingCurrent,
                                  timeZone: TimeZone = .current) -> String {
        guard epoch.isFinite else { return "" }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timeZone
        let date = Date(timeIntervalSince1970: epoch)
        let today = calendar.isDate(date, inSameDayAs: Date(timeIntervalSince1970: now))
        return UsageDateFormatters.shared.withFormatter(locale: locale, timeZone: timeZone,
                                                        format: .template(today ? "jms" : "MMMdjms")) {
            $0.string(from: date)
        }
    }

    public static func dayPeriods(locale: Locale = .current, timeZone: TimeZone = .current) -> [String] {
        UsageDateFormatters.shared.withFormatter(locale: locale, timeZone: timeZone, format: .template("jm")) {
            [$0.amSymbol, $0.pmSymbol].filter { !$0.isEmpty }
        }
    }

    public static func shortClock(_ date: Date, calendar: Calendar) -> String {
        UsageDateFormatters.shared.withFormatter(locale: .current, timeZone: calendar.timeZone,
                                                calendar: calendar, format: .shortTime) {
            $0.string(from: date)
        }
    }

    public static func clock(minutes: Int, now: Date = Date(), calendar: Calendar = .current,
                             locale: Locale = .autoupdatingCurrent) -> String {
        let normalized = ((minutes % 1440) + 1440) % 1440
        // A schedule is a clock reading, independent of which hours exist today.
        return clock(Double(normalized * 60), locale: locale, timeZone: .gmt)
    }

    public enum QuotaCaptionStyle: Sendable { case named, compact }

    public static func resetLine(_ epoch: Double?, now: Double, locale: Locale = .autoupdatingCurrent,
                                 timeZone: TimeZone = .current, fix: String? = nil, captionStyle: QuotaCaptionStyle = .named) -> String {
        guard let epoch, epoch.isFinite, now.isFinite else { return "Waiting for a new reading" }
        let remaining = epoch - now
        if remaining < 1, let fix, !fix.isEmpty { return fix }
        if remaining <= 0 { return remaining > -30 ? "Reset now" : "Reset \(ago(-remaining))" }
        if remaining < 30 { return captionStyle == .compact ? "now" : "Resets now" }
        if remaining < 3600 { return (captionStyle == .compact ? "in " : "Resets in ") + duration(ceil(remaining / 60) * 60) }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timeZone
        let date = Date(timeIntervalSince1970: epoch)
        if calendar.isDate(date, inSameDayAs: Date(timeIntervalSince1970: now)) {
            return (captionStyle == .compact ? "" : "Resets at ") + clock(epoch, locale: locale, timeZone: timeZone)
        }
        let template = daysUntil(date, now: now, calendar: calendar) < 7 ? "EEEjm" : "MMM d jm"
        return UsageDateFormatters.shared.withFormatter(locale: locale, timeZone: timeZone,
                                                        format: .template(template)) {
            (captionStyle == .compact ? "" : "Resets ") + $0.string(from: date)
        }
    }

    /// The one reset wording a list of rows shares: "resets 7:02 AM" inside the
    /// next day, "resets Tue" or "resets Oct 11" after it, "reset 37m ago" once
    /// it has passed.
    public static func resetWhen(_ epoch: Double, now: Double, locale: Locale = .autoupdatingCurrent,
                                 timeZone: TimeZone = .current) -> String {
        let remaining = epoch - now
        if remaining <= 0 { return remaining > -30 ? "reset now" : "reset \(ago(-remaining))" }
        let day = remaining < 86_400 ? nil : resetDay(epoch, now: now, locale: locale, timeZone: timeZone)
        return "resets \(day ?? clock(epoch, locale: locale, timeZone: timeZone))"
    }

    /// The day alone of a reset after today: "Wed", or "Oct 11" a week or more
    /// out. The shortest reset wording a narrow cell can still show.
    public static func resetDay(_ epoch: Double?, now: Double, locale: Locale = .autoupdatingCurrent,
                                timeZone: TimeZone = .current) -> String? {
        guard let epoch, epoch.isFinite, now.isFinite, epoch - now >= 3600 else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timeZone
        let date = Date(timeIntervalSince1970: epoch)
        if calendar.isDate(date, inSameDayAs: Date(timeIntervalSince1970: now)) { return nil }
        let template = daysUntil(date, now: now, calendar: calendar) < 7 ? "EEE" : "MMM d"
        return UsageDateFormatters.shared.withFormatter(locale: locale, timeZone: timeZone,
                                                        format: .template(template)) { $0.string(from: date) }
    }

    private static func daysUntil(_ date: Date, now: Double, calendar: Calendar) -> Int {
        let today = calendar.startOfDay(for: Date(timeIntervalSince1970: now))
        return calendar.dateComponents([.day], from: today, to: calendar.startOfDay(for: date)).day ?? 0
    }

    public static func runsOut(at epoch: Double, now: Double, locale: Locale = .autoupdatingCurrent,
                               timeZone: TimeZone = .current, style: UsageRunOutStyle = .timeLeft, captionStyle: QuotaCaptionStyle = .named) -> String {
        runOutForms(at: epoch, now: now, locale: locale, timeZone: timeZone, style: style, captionStyle: captionStyle)[0]
    }

    public static func runOutWhen(at epoch: Double, now: Double, locale: Locale = .autoupdatingCurrent,
                                 timeZone: TimeZone = .current, style: UsageRunOutStyle = .timeLeft) -> String {
        guard epoch.isFinite, now.isFinite, epoch > now else { return "earlier" }
        if style == .timeLeft {
            let minutes = max(1, ceil((epoch - now) / 60))
            return "in \(duration(minutes * 60))"
        }
        return runOutClock(at: epoch, now: now, locale: locale, timeZone: timeZone, dayPeriod: true)
    }

    private static func runOutClock(at epoch: Double, now: Double, locale: Locale, timeZone: TimeZone,
                                    dayPeriod: Bool) -> String {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timeZone
        let date = Date(timeIntervalSince1970: epoch)
        let today = Date(timeIntervalSince1970: now)
        let sameDay = calendar.isDate(date, inSameDayAs: today)
        let tomorrow = calendar.date(byAdding: .day, value: 1, to: today)
            .map { calendar.isDate(date, inSameDayAs: $0) } ?? false
        let template = sameDay || tomorrow ? "jm" : (daysUntil(date, now: now, calendar: calendar) < 7 ? "EEEjm" : "MMM d jm")
        let format: UsageDateFormatters.Format = dayPeriod ? .template(template) : .templateWithoutDayPeriod(template)
        let time = UsageDateFormatters.shared.withFormatter(locale: locale, timeZone: timeZone,
                                                             format: format) { $0.string(from: date) }
        return tomorrow ? "tomorrow " + time : time
    }

    /// All notch forms retain the day. Only the day period and leading words shrink.
    public static func runOutForms(at epoch: Double, now: Double, locale: Locale = .autoupdatingCurrent,
                                   timeZone: TimeZone = .current, style: UsageRunOutStyle = .timeLeft, captionStyle: QuotaCaptionStyle = .named) -> [String] {
        guard epoch.isFinite, now.isFinite, epoch > now else {
            return Array(repeating: "Forecast passed", count: 4)
        }
        let when = runOutWhen(at: epoch, now: now, locale: locale, timeZone: timeZone, style: style)
        let full = "\(UsageStatus.runsOut.word) \(when)"
        if style == .timeLeft {
            let duration = String(when.dropFirst("in ".count))
            if captionStyle == .compact { return [full, "Out \(when)", "\(duration) left", "\(duration) left"] }
            return Array(repeating: "Runs out in about \(duration)", count: 4)
        }
        let short = runOutClock(at: epoch, now: now, locale: locale, timeZone: timeZone, dayPeriod: false)
        // Tomorrow is a full sentence word; the shortest form uses its weekday.
        var minimal = short
        if short.hasPrefix("tomorrow ") {
            let weekday = UsageDateFormatters.shared.withFormatter(locale: locale, timeZone: timeZone,
                                                                   format: .template("EEE")) {
                $0.string(from: Date(timeIntervalSince1970: epoch))
            }
            minimal = weekday + " " + short.dropFirst("tomorrow ".count)
        }
        return [full, "Runs out \(short)", "Out \(short)", "Out \(minimal)"]
    }

    public static func spokenAge(_ seconds: Double) -> String {
        guard seconds.isFinite, seconds >= 0 else { return "a while" }
        if seconds < 60 { return "under a minute" }
        let minutes = Int(saturating: seconds / 60)
        if minutes < 60 { return spokenMinutes(minutes) }
        let hours = Int(saturating: seconds / 3600)
        if hours < 48 { return hours == 1 ? "1 hour" : "\(hours) hours" }
        return "\(Int(saturating: seconds / 86400)) days"
    }
}

public enum UsageFormat {
    public static func count(_ count: Int, _ noun: String, plural: String? = nil) -> String {
        "\(count) " + (count == 1 ? noun : (plural ?? noun + "s"))
    }

    public static func tokens(_ reading: Double) -> String {
        guard reading.isFinite, reading >= 0 else { return "—" }
        if reading >= Double(Int.max) { return String(format: "%.3g", reading) }
        guard let count = Int(clampingFinite: reading, to: 0...Int.max) else { return "—" }
        return tokens(count)
    }

    /// 1234 → "1.2k", 4_560_000 → "4.6M".
    public static func tokens(_ count: Int) -> String {
        let value = Double(count)
        // Each tier starts where the one below would round up to 1000, so
        // 999_999 reads "1.0M" and never "1000k", and 9_999 reads "10k".
        if value >= 999_500_000 { return String(format: "%.1fB", value / 1_000_000_000) }
        if value >= 999_500 { return String(format: value >= 9_950_000 ? "%.0fM" : "%.1fM", value / 1_000_000) }
        if value >= 1_000 { return String(format: value >= 9_950 ? "%.0fk" : "%.1fk", value / 1_000) }
        return "\(count)"
    }

    public static func cost(_ usd: Double?, currency: String = "USD") -> String {
        guard let usd = UsageNumber.nonnegative(usd) else { return "—" }
        let symbol = currencySymbol(currency)
        if usd < 0.01, usd > 0 { return "<\(symbol)0.01" }
        // Past a thousand the cents are noise and the digits run together:
        // "$253,305" reads, "$253305" does not.
        if usd >= 999.995 { return symbol + grouped(usd.rounded()) }
        return String(format: "%@%.2f", symbol, usd)
    }

    private static func currencySymbol(_ currency: String) -> String {
        switch currency {
        case "USD": "$"
        case "EUR": "€"
        case "GBP": "£"
        default: currency + " "
        }
    }

    public static func price(perMillion value: Double?, currency: String = "USD") -> String {
        guard let value, value.isFinite, value >= 0 else { return "No price" }
        return cost(value, currency: currency)
    }

    /// 253305 → "253,305", in the reader's own locale.
    private static let groupingFormatter: Mutex<NumberFormatter> = {
        let formatter = NumberFormatter()
        formatter.numberStyle = .decimal
        formatter.maximumFractionDigits = 0
        return Mutex(formatter)
    }()

    public static func grouped(_ value: Double) -> String {
        guard value.isFinite else { return "—" }
        return groupingFormatter.withLock {
            $0.string(from: NSNumber(value: value)) ?? String(format: "%.0f", value)
        }
    }
}

/// Words for observed agent facts, shared by the visible row and VoiceOver.
public enum SessionFactWords {
    public static func detail(_ activity: CoreClaudeActivity?) -> String? {
        guard let activity else { return nil }
        var parts: [String] = []
        if let tasks = activity.tasks, tasks.observedTotal > 0, tasks.observedTotal <= 256,
           tasks.completed >= 0, tasks.completed <= tasks.observedTotal {
            parts.append("\(tasks.completed) of \(tasks.observedTotal) observed tasks complete")
        }
        if let model = activity.model?.trimmingCharacters(in: .whitespacesAndNewlines), !model.isEmpty,
           model.unicodeScalars.allSatisfy({ !CharacterSet.controlCharacters.contains($0) }) {
            parts.append("Model \(String(model.prefix(96)))")
        }
        if let idle = activity.idleTeammates, idle > 0, idle <= 256 {
            parts.append(idle == 1 ? "1 teammate reported idle" : "\(idle) teammates reported idle")
        }
        switch activity.quotaAutoResume {
        case "fired": parts.append("Resumed")
        case "stale": parts.append("Press Enter to resume")
        case "disabled": parts.append("Automatic resume ended")
        default: break
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    public static func providerHealth(_ health: JSONValue?, provider: String, now: Double) -> String? {
        guard provider == "claude", let notice = health?["provider_local"]?["claude"],
              notice["reason"]?.stringValue == "server_error",
              let count = notice["sessions"]?.intValue, count >= 3,
              let expiry = notice["expires_at"]?.doubleValue, expiry.isFinite, expiry > now else { return nil }
        return "Claude looks unwell here · server errors in \(count) sessions"
    }
}
