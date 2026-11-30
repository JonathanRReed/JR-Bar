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
    public var forecastHelp: String {
        [forecast?.headline(now: Date(timeIntervalSince1970: timestamp), timeZone: timeZone, locale: locale),
         forecast.flatMap { SessionAwarePace.roomText($0, now: timestamp) },
         resetFootnote.isEmpty ? nil : resetFootnote].compactMap { $0 }.joined(separator: ". ")
    }
    private let captionStyle: UsageTime.QuotaCaptionStyle
    private let spokenTitle: String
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
        return seconds.map { "Read \(UsageTime.ago($0 >= 60 ? floor($0 / 60) * 60 : $0))" } ?? "Reading age unknown"
    }

    public static func spokenAge(provider: CoreProviderUsage, now: Double, snapshotReceivedAt: Double) -> String {
        let seconds = provider.readingAt.map { now - $0 }
            ?? provider.lastGoodAgeSeconds.map { $0 + max(0, now - snapshotReceivedAt) }
        return seconds.map { "Read \(UsageTime.spokenAge($0)) ago" } ?? "Reading age unknown"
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
    fileprivate static let compactIdentityWidth: CGFloat = 116
    fileprivate static let compactPercentWidth: CGFloat = 66
    private static let panelCellHeight: CGFloat = 32
    private static let panelPoolLabelHeight: CGFloat = 14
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
    public let snapshotReceivedAt: Double?
    public let locale: Locale
    public let timeZone: TimeZone
    public let fix: String?
    public let onAction: (() -> Void)?
    public let onEditAccount: (() -> Void)?
    public let onRetry: (() -> Void)?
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
                compactColumnWidth: CGFloat = UsageGaugeRow.columnWidth, includeAbsent: Bool = false, onEditAccount: (() -> Void)? = nil) {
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
        if !connected && !suppressDisconnectedStatus { return MonitorWords.label }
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
                        Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(JRBarTokens.Ink.failure)
                    }
                    Text(status).foregroundStyle(provider.quotaSource && provider.availability == "failing" ? neutralInk.label : neutralInk.secondary)
                }
                .font(JRBarTokens.TypeStyle.caption.font).lineLimit(1).truncationMode(.tail)
                .help(status)
            }
            if let incident = provider.incident, !incident.isEmpty {
                Label("Incident", systemImage: "exclamationmark.triangle")
                    .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(Tone.failure.color)
                    .help(incident)
            }
            if isStale && showsWindows {
                HStack(spacing: 3) {
                    Image(systemName: "clock")
                    Text(UsageGaugeReading.age(provider: provider, now: now, snapshotReceivedAt: snapshotReceivedAt ?? fallbackSnapshotAt))
                }
                .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(neutralInk.stale).lineLimit(1)
                .accessibilityLabel(spokenReadingAge)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var hasAccountEditor: Bool { provider.instanceLabel == nil && onEditAccount != nil }

    private var compact: some View {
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
                if status != nil && status != UsageStatus.noReading.word && status != UsageStatus.stale.word
                    && !(provider.statusText == nil && provider.action?.isEmpty == false) {
                    compactReadingStatus.padding(.leading, 30)
                }
                actions.padding(.leading, 30)
            }
        }
        .padding(.vertical, JRBarTokens.Space.xs / 2).padding(.horizontal, JRBarTokens.Space.md)
        .frame(minHeight: Self.compactRowHeight)
        .background(hovering ? neutralInk.hover : .clear, in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.control))
        .onHover { hovering = $0 }
    }

    @ViewBuilder private var compactContent: some View {
        if style == .panel && showsWindows {
            panelWindows
        } else {
            compactWindows
        }
    }

    /// Inline window labels keep both single-window and paired rows self-contained.
    private var panelWindows: some View {
        HStack(alignment: .top, spacing: 10) {
            ProviderLogoTile(provider: provider.id, accent: tileAccent)
            compactIdentity.frame(width: Self.compactIdentityWidth - 30)
            ForEach(provider.panelColumns, id: \.rawValue) { column in
                if let window = provider.panelWindow(in: column) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(UsageWindowLabel.column(window.name))
                            .font(JRBarTokens.TypeStyle.caption.font)
                            .foregroundStyle(neutralInk.secondary).lineLimit(1)
                            .frame(height: Self.panelPoolLabelHeight, alignment: .leading)
                            .help(accessibilityValue)
                        compactGauge(window)
                            .frame(height: Self.panelCellHeight)
                    }
                    .frame(minWidth: compactColumnWidth, maxWidth: .infinity)
                    .preference(key: UsageGaugeCellEvidence.self,
                                value: [column.rawValue: cellState(window)])
                }
            }
        }
    }

    public static func compactWidth(windowCount: Int, columnWidth: CGFloat) -> CGFloat {
        compactIdentityWidth + 24 + CGFloat(max(1, windowCount)) * (columnWidth + 10)
    }

    public static func panelAdditionalHeight(_ provider: CoreProviderUsage) -> CGFloat {
        guard provider.quotaSource, !provider.usageIsOff, !provider.windows.isEmpty,
              !["absent", "not_found"].contains(provider.availability) else { return 0 }
        return panelPoolLabelHeight + 2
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
                        .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(Tone.failure.color)
                        .accessibilityLabel("Incident").help(incident)
                }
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

    private var compactReadingStatus: some View {
        let age = UsageGaugeReading.age(provider: provider, now: now, snapshotReceivedAt: snapshotReceivedAt ?? fallbackSnapshotAt)
        return HStack(spacing: JRBarTokens.Space.sm) {
            if let status {
                HStack(spacing: 3) {
                    if provider.quotaSource && provider.availability == "failing" {
                        Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(JRBarTokens.Ink.failure)
                    }
                    Text(status).foregroundStyle(provider.quotaSource && provider.availability == "failing" ? neutralInk.label : neutralInk.secondary)
                        // Two lines fit the row's room; the full sentence is in the tooltip.
                        .lineLimit(2).truncationMode(.tail)
                }
                .fixedSize(horizontal: false, vertical: true).help(status)
            }
            if style != .panel && isStale && showsWindows {
                Label(age, systemImage: "clock").foregroundStyle(neutralInk.stale)
                    .fixedSize().help(age).accessibilityLabel(spokenReadingAge)
            }
            Spacer(minLength: 0)
        }
        .font(JRBarTokens.TypeStyle.caption.font)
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
            .frame(minWidth: compact ? compactColumnWidth : nil, maxWidth: .infinity)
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
                    .foregroundStyle(reading.elapsed ? JRBarTokens.Ink.reset : neutralInk.secondary)
                    .frame(width: reading.elapsed ? nil : UsageGaugeRow.compactPercentWidth, alignment: .trailing)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            Text(reading.stale ? reading.readingAge : (reading.footnoteForms.last ?? reading.footnote))
                .fixedSize(horizontal: reading.forecast != nil, vertical: false)
                .frame(width: reading.forecast == nil ? 0 : nil)
                .frame(maxWidth: .infinity, alignment: .trailing)
                .hidden().accessibilityHidden(true)
                .overlay(alignment: .trailing) {
                    ViewThatFits(in: .horizontal) {
                        ForEach(Array((reading.stale ? [reading.readingAge] : reading.footnoteForms).enumerated()), id: \.offset) { _, form in
                            Text(form).fixedSize(horizontal: true, vertical: false)
                        }
                        Text(reading.footnote).lineLimit(1).truncationMode(.tail)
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

    private var captionColor: Color {
        switch reading.captionTone {
        case .secondary: neutralInk.secondary
        case .attention: Tone.warning.color
        case .failure: Tone.failure.color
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
                Text("\(reading.title) used").font(JRBarTokens.TypeStyle.callout.font)
                    .foregroundStyle(neutralInk.secondary).lineLimit(1)
            }
            if let used = reading.percentUsed {
                Text(UsageNumber.used(used))
                    .font((compact ? JRBarTokens.TypeStyle.headline : .title1).font).monospacedDigit()
                    .foregroundStyle(reading.stale ? neutralInk.stale : neutralInk.label)
                JRBarGauge(value: used, tint: quotaColor(used), stale: reading.stale, height: compact ? 4 : 6, pace: compact ? nil : pace)
            } else {
                Text(reading.elapsed ? UsageStatus.reset.word : UsageStatus.noReading.word)
                    .font((reading.elapsed ? JRBarTokens.TypeStyle.headline : .caption).font).lineLimit(1)
                    .foregroundStyle(reading.elapsed ? JRBarTokens.Ink.reset : neutralInk.secondary)
            }
            Text(reading.resetFootnote).font(JRBarTokens.TypeStyle.caption.font)
                .foregroundStyle(neutralInk.secondary).lineLimit(1)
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
