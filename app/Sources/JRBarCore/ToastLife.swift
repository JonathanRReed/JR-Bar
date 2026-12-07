import Foundation

/// How long a panel toast stays. A toast is the only report of an answer, a
/// refusal or a failed clear, so a message a person has to read and act on
/// stays long enough to read, and a simple confirmation stays brief.
public enum ToastLife {
    public enum Kind: Equatable, Sendable {
        /// "Cleared 3", "Copied": the person already knows what happened.
        case confirmation
        /// A sentence to read.
        case message
        /// Something did not happen, and the cause is the point.
        case refusal
    }

    /// The least any toast stays.
    public static let floor: TimeInterval = 2.2
    /// Reading time added per character.
    public static let perCharacter: TimeInterval = 0.06
    /// A refusal's cause is not gone before it can be read.
    public static let refusalFloor: TimeInterval = 4
    /// A toast that carries a button waits long enough to be clicked.
    public static let actionFloor: TimeInterval = 6
    /// Even the longest sentence leaves in the end.
    public static let ceiling: TimeInterval = 12
    /// A confirmation this short stays brief; a longer one is read like a message.
    public static let confirmationLength = 32
    /// How long a toast lingers after the pointer or keyboard focus leaves it.
    public static let afterHold: TimeInterval = 2

    public static func seconds(_ text: String, kind: Kind = .message, hasAction: Bool = false) -> TimeInterval {
        let reading = floor + perCharacter * Double(text.count)
        var life: TimeInterval
        switch kind {
        case .confirmation: life = text.count <= confirmationLength ? floor : reading
        case .message: life = reading
        case .refusal: life = max(refusalFloor, reading)
        }
        if hasAction { life = max(actionFloor, life) }
        return min(ceiling, life)
    }

    /// Whether the toast is one to read, and so one that waits for the
    /// pointer or focus that is on it.
    public static func waitsForReader(_ text: String, kind: Kind, hasAction: Bool) -> Bool {
        hasAction || seconds(text, kind: kind) > floor
    }
}
