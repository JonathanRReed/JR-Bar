import JRBarCore
import SwiftUI

/// Rendered usage models let tests catch a view that drops a forecast component.
public struct UsageGaugeEvidence: PreferenceKey {
    public static let defaultValue: [String: UsageGaugeReading] = [:]
    public static func reduce(value: inout [String: UsageGaugeReading], nextValue: () -> [String: UsageGaugeReading]) {
        value.merge(nextValue(), uniquingKeysWith: { _, last in last })
    }
}

public enum UsageGaugeCellState: String, Decodable, Sendable {
    case empty, dash, reading
}

/// Column evidence distinguishes a missing window from a missing reading.
public struct UsageGaugeCellEvidence: PreferenceKey {
    public static let defaultValue: [String: UsageGaugeCellState] = [:]
    public static func reduce(value: inout [String: UsageGaugeCellState], nextValue: () -> [String: UsageGaugeCellState]) {
        value.merge(nextValue(), uniquingKeysWith: { _, last in last })
    }
}

public struct UsageForecastEvidence: PreferenceKey {
    public static let defaultValue: [String: UsageForecast] = [:]
    public static func reduce(value: inout [String: UsageForecast], nextValue: () -> [String: UsageForecast]) {
        value.merge(nextValue(), uniquingKeysWith: { _, last in last })
    }
}

/// The form a panel usage row chose: "named" ("42% used"), "labelled" ("42%"
/// under "5h used") or "bare", each with " compact" when its reset captions
/// went short, or "overflow".
public struct UsagePanelFormEvidence: PreferenceKey {
    public static let defaultValue: [String: String] = [:]
    public static func reduce(value: inout [String: String], nextValue: () -> [String: String]) {
        value.merge(nextValue(), uniquingKeysWith: { _, last in last })
    }
}

/// The caption wording a panel usage cell showed, and whether it had to truncate.
public struct UsagePanelCaptionFit: Equatable, Sendable {
    public let text: String
    public let form: Int
    public let truncated: Bool
}

public struct UsagePanelCaptionEvidence: PreferenceKey {
    public static let defaultValue: [String: UsagePanelCaptionFit] = [:]
    public static func reduce(value: inout [String: UsagePanelCaptionFit], nextValue: () -> [String: UsagePanelCaptionFit]) {
        value.merge(nextValue(), uniquingKeysWith: { _, last in last })
    }
}
