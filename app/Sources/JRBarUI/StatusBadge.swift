import JRBarCore
import SwiftUI

/// Orange is reserved for an ask or a quota warning.
public enum Tone: CaseIterable, Hashable, Sendable {
    case ask, warning, failure, stale, reset, done, live, working, neutral

    public var color: Color {
        switch self {
        case .ask, .warning: JRBarTokens.Ink.attention
        case .failure: JRBarTokens.Ink.failure
        case .stale: JRBarTokens.Ink.stale
        case .reset: JRBarTokens.Ink.reset
        case .done: JRBarTokens.Ink.done
        case .live: JRBarTokens.Ink.live
        case .working: JRBarTokens.Ink.working
        case .neutral: JRBarTokens.Ink.secondary
        }
    }

    /// The same status as words. `color` is for dots, bars and fills and
    /// stays the bright hue; words in it read on a light plate only in the
    /// darker text tone.
    public var textColor: Color {
        switch self {
        case .ask, .warning: JRBarTokens.Ink.attentionText
        case .failure: JRBarTokens.Ink.failureText
        case .stale: JRBarTokens.Ink.stale
        case .reset: JRBarTokens.Ink.resetText
        case .done: JRBarTokens.Ink.doneText
        case .live: JRBarTokens.Ink.liveText
        case .working: JRBarTokens.Ink.workingText
        case .neutral: JRBarTokens.Ink.secondary
        }
    }

    /// The text colour for a tint that is one of the tones' bright colours.
    public static func textColor(matching tint: Color) -> Color? {
        allCases.first { $0.color == tint }?.textColor
    }
}

/// A state has one badge layout, regardless of the page that reports it.
public struct StatusBadge: View {
    public let text: String
    private let tint: Color
    private let ink: Color
    private let symbol: String?

    public init(_ text: String, tone: Tone = .neutral, symbol: String? = nil) {
        self.init(text, tint: tone.color, ink: tone.textColor, symbol: symbol)
    }

    /// `ink` is the colour of the words. Left out, a tone's own colour gets
    /// that tone's text colour and any other tint gets secondary ink, so the
    /// bright hue is never what the words are set in.
    public init(_ text: String, tint: Color, ink: Color? = nil, symbol: String? = nil) {
        self.text = text
        self.tint = tint
        self.ink = ink ?? Tone.textColor(matching: tint) ?? JRBarTokens.Ink.secondary
        self.symbol = symbol
    }

    public var body: some View {
        HStack(spacing: 5) {
            if let symbol {
                Image(systemName: symbol)
            } else {
                Circle().fill(tint).frame(width: 6, height: 6)
            }
            Text(text).lineLimit(1).truncationMode(.tail)
        }
        .jrbarType(.caption).fontWeight(.medium)
        .foregroundStyle(ink)
        .padding(.horizontal, 7).padding(.vertical, 2.5)
        .background(tint.opacity(0.13), in: Capsule())
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
    }
}
