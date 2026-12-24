import Foundation
import JRBarCore
import SwiftUI

/// A window's display at the caller's clock. Expired numbers never become current.
public struct UsageGaugeReading: Equatable, Sendable {
    public let id: String
    public let title: String
    public let percentUsed: Double?
    public let stale: Bool
    public let elapsed: Bool
    public let readingAge: String
    public let footnote: String
    public let resetFootnote: String
    public let forecast: UsageForecast?
    public enum CaptionTone: Equatable, Sendable {
        case secondary, attention, failure
        public var tone: Tone {
            switch self {
            case .secondary: .neutral
            case .attention: .warning
            case .failure: .failure
            }
        }
    }
    public var captionTone: CaptionTone {
        guard let forecast else { return .secondary }
        switch forecast.status.tone {
        case .warning: return .attention
        case .failure: return .failure
        default: return .secondary
        }
    }
    public var footnoteForms: [String] {
        guard case .runsOut(let at) = forecast?.verdict else { return [footnote] }
        return UsageTime.runOutForms(at: at, now: timestamp, locale: locale,
                                    timeZone: timeZone, style: forecast?.runOutStyle ?? .timeLeft, captionStyle: captionStyle)
    }
    /// True when the caption is a reset time, the one wording that windows
    /// sharing a row keep in step ("Resets in 40m" beside "Resets Tue 9:13 AM",
    /// or "in 40m" beside "Tue 9:13 AM"). A warning stands alone. A stale window keeps
    /// its last reset time here; that the reading is stale is said in words by
    /// `staleLine`, beside the provider's name.
    public var captionIsReset: Bool { footnote == resetFootnote }

    /// The caption from its fullest wording to its shortest. A reset caption
    /// gives its named form, or with `compact` its short forms; any other
    /// caption gives every form it has either way.
    public func captionForms(compact: Bool) -> [String] {
        var forms: [String]
        if stale && footnote.isEmpty {
            // Nothing to say about a reset: say what is true, in the caption's room.
            forms = ["Stale"]
        } else if case .runsOut(let at) = forecast?.verdict {
            let style = forecast?.runOutStyle ?? .timeLeft
            forms = footnoteForms + UsageTime.runOutForms(at: at, now: timestamp, locale: locale,
                                                          timeZone: timeZone, style: style, captionStyle: .compact)
        } else if !captionIsReset || !compact {
            forms = [footnote]
        } else {
            forms = Array(resetForms.dropFirst())
        }
        var unique: [String] = []
        for form in forms where !form.isEmpty && !unique.contains(form) { unique.append(form) }
        return unique.isEmpty ? [footnote] : unique
    }

    /// The reset line from its named wording to the day alone: "Resets Tue
    /// 9:13 AM", "Tue 9:13 AM", "Tue"; a passed reset drops "Reset".
    public var resetForms: [String] {
        guard let resetAt else {
            return resetFootnote == "Waiting for a new reading"
                ? [resetFootnote, "Awaiting reading", "Waiting"] : [resetFootnote]
        }
        let short = UsageTime.resetLine(resetAt, now: timestamp, locale: locale, timeZone: timeZone, captionStyle: .compact)
        var forms = [resetFootnote, short]
        if short.hasPrefix("Reset ") { forms.append(String(short.dropFirst("Reset ".count))) }
        if let day = UsageTime.resetDay(resetAt, now: timestamp, locale: locale, timeZone: timeZone) { forms.append(day) }
        var unique: [String] = []
        for form in forms where !form.isEmpty && !unique.contains(form) { unique.append(form) }
        return unique
    }
    /// The last line of a window's card: how the window ends at this pace, from
    /// its fullest wording to its shortest. Empty until there is a pace.
    public var forecastForms: [String] {
        switch forecast?.verdict {
        case .runsOut?: footnoteForms
        case .exhausted?: [UsageStatus.usedUp.word]
        case .comfortable?:
            forecast?.status == .resetsFirst
                ? ["Resets before it runs out", UsageStatus.resetsFirst.word] : [forecast?.status.word ?? ""]
        default: []
        }
    }
    /// The panel's reset caption, one wording for its whole list; the exact
    /// time is in the tooltip. Any other caption keeps its forms.
    public func panelForms(compact: Bool) -> [String] {
        guard captionIsReset, let resetAt, resetAt.isFinite else { return captionForms(compact: compact) }
        let line = UsageTime.resetWhen(resetAt, now: timestamp, locale: locale, timeZone: timeZone)
        return [compact ? String(line.drop { $0 != " " }.dropFirst()) : line]
    }
    public var forecastHelp: String {
        [forecast?.headline(now: Date(timeIntervalSince1970: timestamp), timeZone: timeZone, locale: locale),
         forecast.flatMap { SessionAwarePace.roomText($0, now: timestamp) },
         resetFootnote.isEmpty ? nil : resetFootnote].compactMap { $0 }.joined(separator: ". ")
    }
    private let captionStyle: UsageTime.QuotaCaptionStyle
    public let spokenTitle: String
    private let resetAt: Double?
    private let timestamp: Double
    private let locale: Locale
    private let timeZone: TimeZone

    public init(window: CoreUsageWindow, provider: CoreProviderUsage, now: Double, connected: Bool = true,
                locale: Locale = .current, timeZone: TimeZone = .current, forecast: UsageForecast? = nil,
                abbreviatesMinutes: Bool = false, captionStyle: UsageTime.QuotaCaptionStyle = .named, snapshotReceivedAt: Double? = nil) {
        self.captionStyle = captionStyle
        readingAge = Self.age(provider: provider, now: now, snapshotReceivedAt: snapshotReceivedAt ?? now).replacingOccurrences(of: "Read ", with: "")
        resetAt = window.resetsAt
        timestamp = now
        self.locale = locale
        self.timeZone = timeZone
        id = window.id
        title = window.name
        spokenTitle = window.longName
        elapsed = window.elapsed || (window.resetsAt.map { $0 <= now } ?? false)
        stale = !connected || provider.isStale || ["missing_recent", "source_idle", "failing"].contains(provider.availability)
        let suppressed = ["absent", "not_found"].contains(provider.availability) || provider.usageIsOff || !provider.quotaSource
        let measured = window.usedPct.flatMap { $0.isFinite ? min(100, max(0, $0)) : nil }
        percentUsed = elapsed || suppressed ? nil : measured
        resetFootnote = window.resetsAt.map { UsageTime.resetLine($0, now: now, locale: locale, timeZone: timeZone, captionStyle: captionStyle) }
            ?? (elapsed ? "Waiting for a new reading" : "")
        let unavailable = stale || elapsed || suppressed || provider.isSignedOut
            || ["disabled", "off", "needs_consent", "error", "unavailable", "source_not_found"].contains(provider.state ?? "")
        self.forecast = unavailable || percentUsed == nil ? nil : forecast
        switch self.forecast?.verdict {
        case .exhausted?: footnote = UsageStatus.usedUp.word
        case .runsOut(let at)?:
            footnote = UsageTime.runsOut(at: at, now: now, locale: locale, timeZone: timeZone, style: forecast?.runOutStyle ?? .timeLeft, captionStyle: captionStyle)
        default: footnote = resetFootnote
        }
    }

    public static func resetTime(_ reset: Double, now: Double, locale: Locale, timeZone: TimeZone) -> String {
        UsageTime.resetLine(reset, now: now, locale: locale, timeZone: timeZone)
    }

    public static func age(provider: CoreProviderUsage, now: Double, snapshotReceivedAt: Double) -> String {
        let seconds = provider.readingAt.map { now - $0 }
            ?? provider.lastGoodAgeSeconds.map { $0 + max(0, now - snapshotReceivedAt) }
        guard let seconds, seconds.isFinite else { return "Reading age unknown" }
        return "Read \(UsageTime.ago(seconds >= 60 ? floor(seconds / 60) * 60 : seconds))"
    }

    /// "Stale · read 1m ago": a kept reading, marked in words, with its age.
    /// The one wording the panel's rows and Usage Center share.
    public static func staleLine(provider: CoreProviderUsage, now: Double, snapshotReceivedAt: Double) -> String {
        let age = age(provider: provider, now: now, snapshotReceivedAt: snapshotReceivedAt)
        guard age.hasPrefix("Read ") else { return "\(UsageStatus.stale.word) · reading age unknown" }
        return "\(UsageStatus.stale.word) · " + age.prefix(1).lowercased() + age.dropFirst()
    }

    /// "Stale · 1m ago", for a column too narrow for `staleLine`.
    public static func staleShortLine(provider: CoreProviderUsage, now: Double, snapshotReceivedAt: Double) -> String {
        let age = age(provider: provider, now: now, snapshotReceivedAt: snapshotReceivedAt)
        guard age.hasPrefix("Read ") else { return UsageStatus.stale.word }
        return "\(UsageStatus.stale.word) · " + age.dropFirst("Read ".count)
    }

    public static func spokenAge(provider: CoreProviderUsage, now: Double, snapshotReceivedAt: Double) -> String {
        let seconds = provider.readingAt.map { now - $0 }
            ?? provider.lastGoodAgeSeconds.map { $0 + max(0, now - snapshotReceivedAt) }
        guard let seconds, seconds.isFinite else { return "Reading age unknown" }
        return "Read \(UsageTime.spokenAge(seconds)) ago"
    }

    public var accessibilityLabel: String {
        let amount = percentUsed.map { UsageWindowLabel.spoken($0) }
            ?? (elapsed ? UsageStatus.reset.word : UsageStatus.noReading.word)
        var parts = [spokenTitle, amount]
        if stale { parts.append(UsageStatus.stale.word) }
        if let resetAt, resetAt.isFinite, resetAt > 0,
           resetAt <= Date.distantFuture.timeIntervalSince1970 {
            let remaining = resetAt - timestamp
            if remaining > 0 {
                parts.append("Resets in \(UsageTime.spokenMinutes(Int(saturating: ceil(remaining / 60))))")
            } else {
                parts.append("Reset \(UsageTime.spokenAge(-remaining)) ago")
            }
        }
        switch forecast?.verdict {
        case .runsOut(let at)?:
            if forecast?.runOutStyle == .clock {
                let when = UsageTime.runOutWhen(at: at, now: timestamp, locale: locale, timeZone: timeZone, style: .clock)
                parts.append("Runs out \(when) at this pace")
            } else {
                let minutes = Int(saturating: max(1, ceil((at - timestamp) / 60)))
                parts.append("Runs out in \(UsageTime.spokenMinutes(minutes)) at this pace")
            }
        case .exhausted?: parts.append(UsageStatus.usedUp.word)
        default: break
        }
        return parts.joined(separator: ". ")
    }

    static func interval(_ seconds: Double) -> String {
        UsageTime.duration(seconds)
    }
}

/// Render this once above compact rows. Pass the same windowNames to every row.
public struct UsageGaugeHeader: View {
    @Environment(\.jrbarInk) private var neutralInk
    public let windowNames: [String]
    public init(windowNames: [String]) { self.windowNames = UsageGaugeRow.orderedWindowNames(windowNames) }

    public var body: some View {
        HStack(spacing: 10) {
            Color.clear.frame(width: UsageGaugeRow.compactIdentityWidth)
            ForEach(windowNames, id: \.self) { name in
                Text("\(name) used").font(JRBarTokens.TypeStyle.caption.font)
                    .foregroundStyle(neutralInk.secondary).lineLimit(1).truncationMode(.tail)
                    .frame(minWidth: UsageGaugeRow.columnWidth, maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(.horizontal, 12).padding(.bottom, 2)
    }
}

/// A provider's independent quota windows. This view starts no polling or clock.
public struct UsageGaugeRow: View {
    @Environment(\.jrbarInk) private var neutralInk
    public enum Style: Sendable { case compact, panel, detail }
    public static let columnWidth: CGFloat = 76
    public static let compactRowHeight: CGFloat = 36
    /// A signed-out account in the panel, with nothing current to show.
    public static let signedOutRowHeight: CGFloat = 44
    fileprivate static let compactIdentityWidth: CGFloat = 116
    fileprivate static let compactPercentWidth: CGFloat = 66
    public let provider: CoreProviderUsage
    public let includeAbsent: Bool
    public let name: String
    public let now: Double
    public let connected: Bool
    public let accent: Color
    private let tileAccent: Color?
    public let style: Style
    public let windowNames: [String]
    public let compactColumnWidth: CGFloat
    public let suppressDisconnectedStatus: Bool
    /// The shared headline for a service that is not live.
    public var service: String = MonitorWords.label
    public let snapshotReceivedAt: Double?
    public let locale: Locale
    public let timeZone: TimeZone
    public let fix: String?
    public let onAction: (() -> Void)?
    public let onEditAccount: (() -> Void)?
    public let onRetry: (() -> Void)?
    /// What the panel's Sign in button runs, for its tooltip.
    private let signInHelp: String?
    public let forecasts: [String: UsageForecast]
    public let onInspect: ((CoreUsageWindow) -> Void)?
    public let onOpen: (() -> Void)?
    public let pace: [String: Double]
    @UIState private var fallbackSnapshotAt: Double
    @UIState private var hovering = false

    public init(provider: CoreProviderUsage, name: String, now: Double, connected: Bool = true,
                accent: Color? = nil, style: Style = .detail, windowNames: [String]? = nil,
                snapshotReceivedAt: Double? = nil, suppressDisconnectedStatus: Bool = false, locale: Locale = .current, timeZone: TimeZone = .current,
                pace: [String: Double] = [:], forecasts: [String: UsageForecast] = [:],
                onInspect: ((CoreUsageWindow) -> Void)? = nil, onOpen: (() -> Void)? = nil, fix: String? = nil,
                onAction: (() -> Void)? = nil, onRetry: (() -> Void)? = nil,
                compactColumnWidth: CGFloat = UsageGaugeRow.columnWidth, includeAbsent: Bool = false, signInHelp: String? = nil, onEditAccount: (() -> Void)? = nil) {
        self.signInHelp = signInHelp
        self.onEditAccount = onEditAccount
        self.includeAbsent = includeAbsent
        self.compactColumnWidth = compactColumnWidth
        self.provider = provider
        self.name = name
        self.now = now
        self.connected = connected
        self.accent = accent ?? ProviderPalette.color(for: provider.id)
        self.tileAccent = accent
        self.style = style
        self.windowNames = Self.orderedWindowNames(windowNames ?? provider.windows.map(\.name))
        self.snapshotReceivedAt = snapshotReceivedAt
        self.suppressDisconnectedStatus = suppressDisconnectedStatus
        self.locale = locale
        self.timeZone = timeZone
        self.forecasts = forecasts
        self.onInspect = onInspect
        self.onOpen = onOpen
        self.pace = pace
        self.fix = fix
        self.onAction = onAction
        self.onRetry = onRetry
        self._fallbackSnapshotAt = UIState(initialValue: now)
    }

    nonisolated public static func orderedWindowNames(_ names: [String]) -> [String] {
        var unique: [String] = []
        for name in names where !unique.contains(name) { unique.append(name) }
        return ["5h", "7d"].filter(unique.contains) + unique.filter { !["5h", "7d"].contains($0) }
    }

    /// Expired stale windows remain in detail without adding columns to the overview.
    nonisolated public static func compactWindowNames(providers: [CoreProviderUsage], now: Double,
                                                       connected: Bool) -> [String] {
        let names = providers.flatMap { provider in
            guard provider.quotaSource, !provider.usageIsOff,
                  !["absent", "not_found"].contains(provider.availability) else { return [String]() }
            return provider.windows.compactMap { window -> String? in
                let reading = UsageGaugeReading(window: window, provider: provider, now: now, connected: connected)
                return reading.stale && reading.elapsed ? nil : window.overviewColumn
            }
        }
        return orderedWindowNames(names)
    }

    private var showsWindows: Bool {
        !["absent", "not_found"].contains(provider.availability) && provider.quotaSource && !provider.usageIsOff && !provider.windows.isEmpty
    }
    private var isStale: Bool {
        !connected || provider.isStale || ["missing_recent", "source_idle", "failing"].contains(provider.availability)
    }
    private var status: String? {
        if !connected && !suppressDisconnectedStatus { return service }
        if provider.availability == "not_found" { return provider.statusText ?? "Not found on this Mac" }
        if provider.usageIsOff { return UsageStatus.off.word }
        let recovery = UsageStatus.provider(provider)
        if recovery == .needsSignIn || recovery == .needsConsent {
            return provider.statusText ?? recovery.word
        }
        if !provider.quotaSource { return UsageStatus.noQuotaSource.word }
        if let status = provider.statusText { return status }
        if isStale && showsWindows { return UsageStatus.stale.word }
        let hasReading = showsWindows && provider.windows.contains { reading(for: $0).percentUsed != nil || reading(for: $0).elapsed }
        return hasReading ? nil : UsageStatus.noReading.word
    }

    public var body: some View {
        if provider.availability != "absent" || includeAbsent {
            Group {
                if style != .detail { compact } else { detail }
            }
            .foregroundStyle(neutralInk.label)
            .onChange(of: provider) { _, _ in fallbackSnapshotAt = now }
        }
    }

    private var identity: some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(name).font((style != .detail ? JRBarTokens.TypeStyle.callout : .headline).font).lineLimit(1).truncationMode(.tail)
                .layoutPriority(1)
            if let status {
                HStack(spacing: 3) {
                    if provider.quotaSource && provider.availability == "failing" {
                        Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(JRBarTokens.Ink.failureText)
                    }
                    Text(status).foregroundStyle(provider.quotaSource && provider.availability == "failing" ? neutralInk.label : neutralInk.secondary)
                }
                .font(JRBarTokens.TypeStyle.caption.font).lineLimit(1).truncationMode(.tail)
                .help(status)
            }
            if let incident = provider.incident, !incident.isEmpty {
                Label("Incident", systemImage: "exclamationmark.triangle")
                    .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(Tone.failure.textColor)
                    .help(incident)
            }
            if isStale && showsWindows {
                HStack(spacing: 3) {
                    Image(systemName: "clock")
                    Text(staleLine)
                }
                .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(neutralInk.stale).lineLimit(1)
                .accessibilityLabel(spokenReadingAge)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// Signed out with no kept number still inside its window: one line says it.
    public static func isSignedOutRow(_ provider: CoreProviderUsage, now: Double) -> Bool {
        provider.signsInWithOneClick && !provider.windows.contains { window in
            window.usedPct != nil && !window.elapsed && (window.resetsAt.map { $0 > now } ?? true)
        }
    }

    private var signedOutRow: some View {
        HStack(spacing: 10) {
            let identity = HStack(spacing: 10) {
                ProviderLogoTile(provider: provider.id, accent: tileAccent)
                compactIdentity.frame(width: Self.compactIdentityWidth - 30)
            }
            if let onOpen, !hasAccountEditor {
                Button(action: onOpen) { identity.contentShape(Rectangle()) }
                    .buttonStyle(.plain).accessibilityLabel(name).accessibilityHint("Show provider usage")
            } else {
                identity
            }
            signedOutLine
        }
        .frame(height: Self.signedOutRowHeight)
        .padding(.horizontal, JRBarTokens.Space.md)
    }

    /// The same words and the same button wherever the panel has to say it.
    private var signedOutLine: some View {
        HStack(spacing: JRBarTokens.Space.sm) {
            Text("Signed out").font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(neutralInk.secondary)
                .help(provider.statusText ?? "Signed out")
            Spacer(minLength: 0)
            if let onAction {
                ActionButton("Sign in", action: onAction)
                    .help(signInHelp ?? provider.action ?? "Sign in to \(name)").accessibilityLabel("Sign in to \(name)")
            }
        }
    }

    private var hasAccountEditor: Bool { provider.instanceLabel == nil && onEditAccount != nil }

    private var gaugeRow: some View {
        VStack(alignment: .leading, spacing: 6) {
            if provider.availability == "not_found" {
                HStack(spacing: 10) {
                    ProviderLogoTile(provider: provider.id, accent: tileAccent, dim: true)
                    Text(name).font(JRBarTokens.TypeStyle.callout.font).lineLimit(1)
                    Text(status ?? "Not found on this Mac").font(JRBarTokens.TypeStyle.caption.font)
                        .foregroundStyle(neutralInk.secondary).lineLimit(1).truncationMode(.tail)
                        .help(status ?? "Not found on this Mac")
                    Spacer(minLength: 0)
                    if let onAction, let title = provider.action, !title.isEmpty {
                        ActionButton(title, action: onAction)
                    }
                }
            } else {
                if let onOpen, !hasAccountEditor {
                    Button(action: onOpen) {
                        compactContent
                            .frame(minHeight: Self.compactRowHeight - JRBarTokens.Space.xs)
                            .contentShape(Rectangle())
                    }
                        .buttonStyle(.plain)
                        .accessibilityLabel(name)
                        .accessibilityValue(accessibilityValue)
                        .accessibilityHint("Show provider usage")
                } else {
                    compactContent
                }
                if style == .panel && provider.signsInWithOneClick {
                    signedOutLine.padding(.leading, 30)
                } else {
                    if status != nil && status != UsageStatus.noReading.word && status != UsageStatus.stale.word
                        && !(provider.statusText == nil && provider.action?.isEmpty == false) {
                        compactReadingStatus.padding(.leading, 30)
                    }
                    actions.padding(.leading, 30)
                }
            }
        }
        .padding(.vertical, JRBarTokens.Space.xs / 2).padding(.horizontal, JRBarTokens.Space.md)
        .frame(minHeight: Self.compactRowHeight)
        .background(hovering ? neutralInk.hover : .clear, in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.control))
        .onHover { hovering = $0 }
    }

    @ViewBuilder private var compact: some View {
        if style == .panel && Self.isSignedOutRow(provider, now: now) { signedOutRow } else { gaugeRow }
    }

    @ViewBuilder private var compactContent: some View {
        if style == .panel && showsWindows {
            panelWindows
        } else {
            compactWindows
        }
    }

    /// Inline window labels keep both single-window and paired rows self-contained.
    /// The cells give way by rule rather than overflow: the word "used" moves
    /// from the numbers up into every window label, then reset captions go short
    /// together, and only when a label cannot hold "used" does the row drop it.
    private var panelWindows: some View {
        HStack(alignment: .top, spacing: 10) {
            ProviderLogoTile(provider: provider.id, accent: tileAccent)
            compactIdentity.frame(width: Self.compactIdentityWidth - 30)
            ViewThatFits(in: .horizontal) {
                panelCells(.named, compactCaptions: false)
                panelCells(.labelled, compactCaptions: false)
                panelCells(.named, compactCaptions: true)
                panelCells(.labelled, compactCaptions: true)
                panelCells(.bare, compactCaptions: true)
                panelCells(.bare, compactCaptions: true, overflow: true)
            }
        }
    }

    private func panelCells(_ form: PanelUsageCell.NumberForm, compactCaptions: Bool, overflow: Bool = false) -> some View {
        PanelEqualColumns(spacing: 10) {
            ForEach(provider.panelColumns, id: \.rawValue) { column in
                if let window = provider.panelWindow(in: column) {
                    PanelUsageCell(reading: reading(for: window), title: UsageWindowLabel.column(window.name),
                                   accent: accent, form: form, compactCaption: compactCaptions,
                                   overflow: overflow, help: accessibilityValue)
                        .preference(key: UsageGaugeCellEvidence.self, value: [column.rawValue: cellState(window)])
                }
            }
        }
        .preference(key: UsagePanelFormEvidence.self,
                    value: [provider.identity: overflow ? "overflow" : form.rawValue + (compactCaptions ? " compact" : "")])
    }

    /// A column with room for "100% used" and a bar this long beside it.
    public static func compactColumnWidth(bar: CGFloat) -> CGFloat {
        compactPercentWidth + JRBarTokens.Space.xs + bar
    }

    public static func compactWidth(windowCount: Int, columnWidth: CGFloat) -> CGFloat {
        compactIdentityWidth + 24 + CGFloat(max(1, windowCount)) * (columnWidth + 10)
    }

    public static func panelAdditionalHeight(_ provider: CoreProviderUsage) -> CGFloat {
        guard provider.quotaSource, !provider.usageIsOff, !provider.windows.isEmpty,
              !["absent", "not_found"].contains(provider.availability) else { return 0 }
        return PanelUsageCell.labelHeight + 2
    }

    @ViewBuilder private var compactWindows: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 10) {
                ProviderLogoTile(provider: provider.id, accent: tileAccent, dim: ["not_found", "absent"].contains(provider.availability))
                compactIdentity.frame(width: Self.compactIdentityWidth - 30)
                if status == UsageStatus.noReading.word && !showsWindows {
                    Text(UsageStatus.noReading.word).font(JRBarTokens.TypeStyle.caption.font)
                        .foregroundStyle(neutralInk.secondary).frame(maxWidth: .infinity, alignment: .leading)
                } else if !windowNames.isEmpty {
                    ForEach(windowNames, id: \.self) { column($0, compact: true) }
                }
            }
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 10) {
                    ProviderLogoTile(provider: provider.id, accent: tileAccent, dim: ["not_found", "absent"].contains(provider.availability))
                    compactIdentity
                }
                if showsWindows {
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: compactColumnWidth, maximum: compactColumnWidth), spacing: 10)], alignment: .trailing, spacing: 8) {
                        ForEach(windowNames, id: \.self) { name in
                            VStack(alignment: .trailing, spacing: 4) {
                                Text(name).font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(neutralInk.secondary)
                                column(name, compact: true)
                            }
                        }
                    }
                }
            }
        }
    }

    private var compactIdentity: some View {
        let parts = name.components(separatedBy: " · ")
        return VStack(alignment: .leading, spacing: 1) {
            HStack(spacing: 3) {
                if hasAccountEditor, let onOpen {
                    Button(parts[0], action: onOpen).buttonStyle(.plain)
                        .font(JRBarTokens.TypeStyle.callout.font).lineLimit(1)
                        .help("Show provider usage").accessibilityLabel(name).accessibilityValue(accessibilityValue)
                } else {
                    Text(parts[0]).font(JRBarTokens.TypeStyle.callout.font).lineLimit(1)
                }
                if let incident = provider.incident, !incident.isEmpty {
                    Image(systemName: "exclamationmark.triangle")
                        .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(Tone.failure.textColor)
                        .accessibilityLabel("Incident").help(incident)
                }
            }
            if style == .panel && isStale && showsWindows && !Self.isSignedOutRow(provider, now: now) {
                // The reading is kept and dimmed; this says so in words, so a
                // reset time under the bar never has to carry the age.
                ViewThatFits(in: .horizontal) {
                    Text(staleLine)
                    Text(UsageGaugeReading.staleShortLine(provider: provider, now: now,
                                                          snapshotReceivedAt: snapshotReceivedAt ?? fallbackSnapshotAt))
                    Text(UsageStatus.stale.word)
                }
                .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(neutralInk.stale)
                .lineLimit(1).help(staleLine).accessibilityLabel(spokenReadingAge)
            }
            if parts.count > 1 {
                HStack(spacing: JRBarTokens.Space.xs) {
                    Text(parts.dropFirst().joined(separator: " · "))
                        .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(neutralInk.secondary)
                        .lineLimit(1).truncationMode(.middle)
                    if provider.instanceLabel == nil, let onEditAccount {
                        Button("Edit", action: onEditAccount).buttonStyle(.plain).foregroundStyle(Color.accentColor)
                            .font(JRBarTokens.TypeStyle.caption.font)
                            .fixedSize().help("Name this account").accessibilityLabel("Name \(name)")
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .help(style == .panel && showsWindows ? accessibilityValue : name)
    }

    private var staleLine: String {
        UsageGaugeReading.staleLine(provider: provider, now: now, snapshotReceivedAt: snapshotReceivedAt ?? fallbackSnapshotAt)
    }

    private var spokenReadingAge: String {
        UsageGaugeReading.spokenAge(provider: provider, now: now, snapshotReceivedAt: snapshotReceivedAt ?? fallbackSnapshotAt)
    }

    public var accessibilityValue: String {
        var parts = [String]()
        if let status { parts.append(status) }
        if showsWindows {
            parts += provider.windows.map { reading(for: $0).accessibilityLabel }
        }
        if isStale && showsWindows { parts.append(spokenReadingAge) }
        if let incident = provider.incident, !incident.isEmpty { parts.append(incident) }
        return parts.joined(separator: ". ")
    }

    /// The narrowest a cause may be squeezed to sit beside the reading's age.
    private static let causeRoom: CGFloat = 130

    private var compactReadingStatus: some View {
        // Side by side while the cause keeps room to be read; in a narrow
        // window the age goes under it rather than breaking its words.
        ViewThatFits(in: .horizontal) {
            HStack(spacing: JRBarTokens.Space.sm) {
                if let status { readingCause(status).frame(idealWidth: Self.causeRoom, alignment: .leading) }
                staleAge
                Spacer(minLength: 0)
            }
            VStack(alignment: .leading, spacing: 2) {
                if let status { readingCause(status) }
                staleAge
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .font(JRBarTokens.TypeStyle.caption.font)
    }

    private func readingCause(_ status: String) -> some View {
        HStack(spacing: 3) {
            if provider.quotaSource && provider.availability == "failing" {
                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(JRBarTokens.Ink.failureText)
            }
            Text(status).foregroundStyle(provider.quotaSource && provider.availability == "failing" ? neutralInk.label : neutralInk.secondary)
                // Two lines fit the row's room; the full sentence is in the tooltip.
                .lineLimit(2).truncationMode(.tail)
        }
        .fixedSize(horizontal: false, vertical: true).help(status)
    }

    @ViewBuilder private var staleAge: some View {
        if style != .panel && isStale && showsWindows {
            Label(staleLine, systemImage: "clock").foregroundStyle(neutralInk.stale)
                .fixedSize().help(staleLine).accessibilityLabel(spokenReadingAge)
        }
    }

    private var detail: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
            HStack(spacing: 10) {
                ProviderLogoTile(provider: provider.id, accent: tileAccent, dim: ["not_found", "absent"].contains(provider.availability))
                identity
            }
            actions.padding(.leading, 30)
            if showsWindows {
                HStack(alignment: .top, spacing: JRBarTokens.Space.md) {
                    ForEach(windowNames, id: \.self) { column($0, compact: false) }
                }
            }
        }
        .padding(JRBarTokens.Space.md)
    }

    @ViewBuilder private var actions: some View {
        if (onAction != nil && provider.action?.isEmpty == false) || onRetry != nil || fix?.isEmpty == false {
            HStack(spacing: 8) {
                if style == .panel && isStale { Spacer(minLength: 0) }
                if let fix { Text(fix).font(JRBarTokens.TypeStyle.caption.font).fixedSize(horizontal: false, vertical: true) }
                if let onAction, let title = provider.action, !title.isEmpty {
                    ActionButton(title, action: onAction)
                }
                if let onRetry { ActionButton("Retry", action: onRetry) }
            }
        }
    }

    public func reading(for window: CoreUsageWindow) -> UsageGaugeReading {
        UsageGaugeReading(window: window, provider: provider, now: now, connected: connected,
                          locale: locale, timeZone: timeZone, forecast: forecasts[window.id],
                          snapshotReceivedAt: snapshotReceivedAt ?? fallbackSnapshotAt)
    }

    private func cellState(_ window: CoreUsageWindow) -> UsageGaugeCellState {
        let value = reading(for: window)
        return value.percentUsed == nil && !value.elapsed ? .dash : .reading
    }

    private var unknownCell: some View {
        Text(UsageStatus.noReading.word)
            .font(JRBarTokens.TypeStyle.body.font).foregroundStyle(neutralInk.secondary)
            .frame(width: Self.compactPercentWidth, alignment: .trailing)
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityLabel(UsageStatus.noReading.word)
    }

    @ViewBuilder private func compactGauge(_ window: CoreUsageWindow) -> some View {
        let value = reading(for: window)
        if cellState(window) == .dash && value.footnote.isEmpty {
            unknownCell
                .preference(key: UsageGaugeEvidence.self, value: [window.id: value])
        } else {
            CompactUsageGaugeColumn(reading: value, accent: accent)
        }
    }

    @ViewBuilder private func column(_ name: String, compact: Bool) -> some View {
        if let window = provider.windows.first(where: { $0.name == name || $0.overviewColumn == name }),
           !compact || (showsWindows && !(reading(for: window).stale && reading(for: window).elapsed)) {
            let reading = reading(for: window)
            Group {
                if compact {
                    compactGauge(window)
                } else {
                    if let onInspect {
                        Button { onInspect(window) } label: {
                            UsageGaugeColumn(reading: reading, accent: accent, compact: false, pace: pace[name])
                        }
                        .buttonStyle(.plain)
                        .help("Inspect \(window.longName) window")
                        .accessibilityLabel(reading.accessibilityLabel)
                        .accessibilityHint("Inspect usage window")
                    } else {
                        UsageGaugeColumn(reading: reading, accent: accent, compact: false, pace: pace[name])
                    }
                }
            }
            .frame(minWidth: compact ? compactColumnWidth : nil, idealWidth: compact ? compactColumnWidth : nil, maxWidth: .infinity)
            .preference(key: UsageGaugeCellEvidence.self, value: [name: cellState(window)])
        } else {
            Color.clear
                .frame(minWidth: compact ? compactColumnWidth : nil, maxWidth: .infinity)
                .frame(height: 0)
                .accessibilityHidden(true)
                .preference(key: UsageGaugeCellEvidence.self, value: [name: .empty])
        }
    }
}

/// One window in a panel usage row: its label, its number beside a bar, and a
/// caption. A row offers its cells a few forms in order and keeps the first
/// in which every cell fits whole: the bar never drops under
/// `minimumBarWidth`, a caption shows its longest wording that fits, and no
/// text is cut. `overflow` is the last resort for strings nobody planned for;
/// tests prove no real reading reaches it.
struct PanelUsageCell: View {
    /// "42% used" under "5h"; "42%" under "5h used"; "42%" under "5h".
    enum NumberForm: String, Sendable { case named, labelled, bare }
    static let minimumBarWidth: CGFloat = 28
    static let labelHeight: CGFloat = 14
    private static let cellHeight: CGFloat = 32

    @Environment(\.jrbarInk) private var neutralInk
    @Environment(\.quotaAlertThreshold) private var quotaAlertThreshold
    let reading: UsageGaugeReading
    let title: String
    let accent: Color
    let form: NumberForm
    let compactCaption: Bool
    var overflow = false
    let help: String

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            label
                .font(JRBarTokens.TypeStyle.caption.font)
                .foregroundStyle(neutralInk.secondary)
                .frame(height: Self.labelHeight, alignment: .leading)
                .help(help)
            // Under a bar the caption ends with it; under a dash it starts with it.
            let captionEdge: Alignment = reading.percentUsed == nil ? .leading : .trailing
            VStack(alignment: .trailing, spacing: 0) {
                amount
                FittingText(forms: reading.panelForms(compact: compactCaption), alignment: captionEdge,
                            truncates: overflow, evidence: reading.id)
                    .font(JRBarTokens.TypeStyle.caption.font)
                    .foregroundStyle(captionColor)
                    .preference(key: UsageGaugeEvidence.self, value: [reading.id: reading])
            }
            .frame(height: Self.cellHeight)
            .help(reading.forecastHelp)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(reading.accessibilityLabel)
        }
    }

    /// Only the labelled form asks for its labels' width, so that every
    /// window in the row says "used" or none does. Otherwise a long pool name
    /// ("Standard Monthly") never decides the form: it truncates, with the
    /// row's words in its tooltip.
    @ViewBuilder private var label: some View {
        if form == .labelled && reading.percentUsed != nil && !overflow {
            FittingText(forms: ["\(title) used"], alignment: .leading)
        } else {
            Text(title).lineLimit(1).truncationMode(.tail)
                .frame(minWidth: 0, idealWidth: 0, maxWidth: .infinity, alignment: .leading)
        }
    }

    private func quotaColor(_ used: Double) -> Color {
        switch UsageNumber.quotaTone(used, threshold: quotaAlertThreshold) {
        case .normal: accent
        case .attention: Tone.warning.color
        case .failure: Tone.failure.color
        }
    }

    @ViewBuilder private var amount: some View {
        if let used = reading.percentUsed {
            let normal = UsageNumber.quotaTone(used, threshold: quotaAlertThreshold) == .normal
            let words = form == .named ? UsageNumber.used(used) : UsageNumber.percent(used)
            HStack(spacing: JRBarTokens.Space.xs) {
                Text(words)
                    .font((normal ? JRBarTokens.TypeStyle.body : .headline).font).monospacedDigit()
                    .foregroundStyle(reading.stale ? neutralInk.stale : neutralInk.label)
                    .lineLimit(1)
                    .fixedSize(horizontal: !overflow, vertical: false)
                JRBarGauge(value: used, tint: quotaColor(used), stale: reading.stale, height: 4)
                    .frame(minWidth: overflow ? 0 : Self.minimumBarWidth, idealWidth: Self.minimumBarWidth, maxWidth: .infinity)
            }
        } else {
            Text(UsageWindowLabel.unknownPercent)
                .font(JRBarTokens.TypeStyle.body.font)
                .foregroundStyle(neutralInk.secondary)
                .lineLimit(1)
                .fixedSize(horizontal: !overflow, vertical: false)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var captionColor: Color {
        switch reading.captionTone {
        case .secondary: neutralInk.secondary
        case .attention: Tone.warning.textColor
        case .failure: Tone.failure.textColor
        }
    }
}

/// Text that asks for the width of its shortest wording and shows the longest
/// wording that fits the width it is given. With `truncates` it shows the
/// shortest wording and lets it truncate.
struct FittingText: View {
    let forms: [String]
    let alignment: Alignment
    var truncates = false
    var evidence: String?

    var body: some View {
        let shortest = forms.last ?? ""
        if truncates {
            Text(shortest).lineLimit(1).truncationMode(.tail)
                .frame(maxWidth: .infinity, alignment: alignment)
                .preference(key: UsagePanelCaptionEvidence.self, value: fit(shortest, form: forms.count, truncated: true))
        } else {
            ZStack(alignment: alignment) {
                Text(shortest).fixedSize().hidden().accessibilityHidden(true)
                ViewThatFits(in: .horizontal) {
                    ForEach(Array(forms.enumerated()), id: \.offset) { index, form in
                        Text(form).fixedSize()
                            .preference(key: UsagePanelCaptionEvidence.self, value: fit(form, form: index, truncated: false))
                    }
                }
                .frame(minWidth: 0, idealWidth: 0, maxWidth: .infinity, alignment: alignment)
            }
            .frame(maxWidth: .infinity, alignment: alignment)
        }
    }

    private func fit(_ text: String, form: Int, truncated: Bool) -> [String: UsagePanelCaptionFit] {
        guard let evidence else { return [:] }
        return [evidence: UsagePanelCaptionFit(text: text, form: form, truncated: truncated)]
    }
}

/// Columns of one width that report the width their widest member needs, so
/// a row only takes a form when every column fits in an equal share.
struct PanelEqualColumns: Layout {
    var spacing: CGFloat

    private func columnWidth(_ total: CGFloat, count: Int) -> CGFloat {
        max(0, (total - spacing * CGFloat(count - 1)) / CGFloat(count))
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard !subviews.isEmpty else { return .zero }
        let count = subviews.count
        let total: CGFloat
        if let width = proposal.width, width.isFinite {
            total = width
        } else {
            let widest = subviews.map { $0.sizeThatFits(.unspecified).width }.max() ?? 0
            total = widest * CGFloat(count) + spacing * CGFloat(count - 1)
        }
        let column = ProposedViewSize(width: columnWidth(total, count: count), height: proposal.height)
        let height = subviews.map { $0.sizeThatFits(column).height }.max() ?? 0
        return CGSize(width: total, height: height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        guard !subviews.isEmpty else { return }
        let width = columnWidth(bounds.width, count: subviews.count)
        for (index, subview) in subviews.enumerated() {
            let x = bounds.minX + CGFloat(index) * (width + spacing)
            subview.place(at: CGPoint(x: x, y: bounds.minY), anchor: .topLeading,
                          proposal: ProposedViewSize(width: width, height: bounds.height))
        }
    }
}

private struct CompactUsageGaugeColumn: View {
    @Environment(\.jrbarInk) private var neutralInk
    @Environment(\.quotaAlertThreshold) private var quotaAlertThreshold
    let reading: UsageGaugeReading
    let accent: Color

    private func quotaColor(_ used: Double) -> Color {
        switch UsageNumber.quotaTone(used, threshold: quotaAlertThreshold) {
        case .normal: accent
        case .attention: Tone.warning.color
        case .failure: Tone.failure.color
        }
    }

    var body: some View {
        VStack(alignment: .trailing, spacing: 0) {
            if let used = reading.percentUsed {
                HStack(spacing: JRBarTokens.Space.xs) {
                    Text(UsageNumber.used(used))
                        .font((UsageNumber.quotaTone(used, threshold: quotaAlertThreshold) == .normal ? JRBarTokens.TypeStyle.body : .headline).font).monospacedDigit()
                        .foregroundStyle(reading.stale ? neutralInk.stale : neutralInk.label)
                        .fixedSize(horizontal: true, vertical: false)
                        .frame(width: UsageGaugeRow.compactPercentWidth, alignment: .trailing)
                    JRBarGauge(value: used, tint: quotaColor(used), stale: reading.stale, height: 4)
                }
            } else {
                Text(reading.elapsed ? UsageStatus.reset.word : UsageWindowLabel.unknownPercent)
                    .font((reading.elapsed ? JRBarTokens.TypeStyle.headline : .body).font).lineLimit(1)
                    .foregroundStyle(reading.elapsed ? JRBarTokens.Ink.resetText : neutralInk.secondary)
                    .frame(width: reading.elapsed ? nil : UsageGaugeRow.compactPercentWidth, alignment: .trailing)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            Text(reading.stale ? reading.readingAge : (reading.footnoteForms.last ?? reading.footnote))
                .frame(width: 0)
                .frame(maxWidth: .infinity, alignment: .trailing)
                .hidden().accessibilityHidden(true)
                .overlay(alignment: .trailing) {
                    ViewThatFits(in: .horizontal) {
                        ForEach(Array(captionForms.enumerated()), id: \.offset) { _, form in
                            Text(form).fixedSize(horizontal: true, vertical: false)
                        }
                        Text(captionForms.last ?? reading.footnote).lineLimit(1).truncationMode(.tail)
                    }
                }
                .font(JRBarTokens.TypeStyle.caption.font)
                .preference(key: UsageGaugeEvidence.self, value: [reading.id: reading])
                .foregroundStyle(captionColor).lineLimit(1)
                .help(reading.forecastHelp)
        }
        .frame(maxWidth: .infinity)
        .help(reading.forecastHelp)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(reading.accessibilityLabel)
    }

    /// The named caption first, then the short reset wordings the panel uses,
    /// so a narrow table cell says "Dec 19 10:55 PM" or "Dec 19", never "Resets Dec 19 at 1…".
    private var captionForms: [String] {
        var forms: [String] = []
        for form in reading.captionForms(compact: false) + reading.captionForms(compact: true) where !forms.contains(form) {
            forms.append(form)
        }
        return forms
    }

    private var captionColor: Color {
        switch reading.captionTone {
        case .secondary: neutralInk.secondary
        case .attention: Tone.warning.textColor
        case .failure: Tone.failure.textColor
        }
    }
}

private struct UsageGaugeColumn: View {
    @Environment(\.jrbarInk) private var neutralInk
    @Environment(\.quotaAlertThreshold) private var quotaAlertThreshold
    let reading: UsageGaugeReading
    let accent: Color
    let compact: Bool
    let pace: Double?

    /// Six windows side by side keep whole words: "Resets Feb 4 at 2:00 AM"
    /// gives way to "Feb 4 2:00 AM", then "Feb 4".
    private var resetForms: [String] { reading.resetForms.isEmpty ? [""] : reading.resetForms }

    private func quotaColor(_ used: Double) -> Color {
        switch UsageNumber.quotaTone(used, threshold: quotaAlertThreshold) {
        case .normal: accent
        case .attention: Tone.warning.color
        case .failure: Tone.failure.color
        }
    }

    var body: some View {
        VStack(alignment: compact ? .trailing : .leading, spacing: 4) {
            if !compact {
                FittingText(forms: [reading.spokenTitle, reading.title], alignment: .leading)
                    .font(JRBarTokens.TypeStyle.callout.font)
                    .foregroundStyle(neutralInk.secondary)
            }
            if let used = reading.percentUsed {
                Text(UsageNumber.used(used))
                    .font((compact ? JRBarTokens.TypeStyle.headline : .title1).font).monospacedDigit()
                    .foregroundStyle(reading.stale ? neutralInk.stale : neutralInk.label)
                JRBarGauge(value: used, tint: quotaColor(used), stale: reading.stale, height: compact ? 4 : 6, pace: compact ? nil : pace)
            } else {
                Text(reading.elapsed ? UsageStatus.reset.word : UsageStatus.noReading.word)
                    .font((reading.elapsed ? JRBarTokens.TypeStyle.headline : .caption).font).lineLimit(1)
                    .foregroundStyle(reading.elapsed ? JRBarTokens.Ink.resetText : neutralInk.secondary)
            }
            FittingText(forms: resetForms, alignment: compact ? .trailing : .leading)
                .font(JRBarTokens.TypeStyle.caption.font)
                .foregroundStyle(neutralInk.secondary)
            if !compact, let forecast = reading.forecast, !reading.forecastForms.isEmpty {
                FittingText(forms: reading.forecastForms, alignment: .leading)
                    .font(JRBarTokens.TypeStyle.caption.font)
                    .foregroundStyle(reading.captionTone == .secondary ? neutralInk.secondary : reading.captionTone.tone.textColor)
                    .preference(key: UsageForecastEvidence.self, value: [reading.id: forecast])
            }
        }
        .frame(maxWidth: .infinity, alignment: compact ? .trailing : .leading)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(reading.accessibilityLabel)
    }
}

private struct QuotaAlertThresholdKey: EnvironmentKey {
    static let defaultValue = 90.0
}

extension EnvironmentValues {
    public var quotaAlertThreshold: Double {
        get { self[QuotaAlertThresholdKey.self] }
        set { self[QuotaAlertThresholdKey.self] = newValue }
    }
}
