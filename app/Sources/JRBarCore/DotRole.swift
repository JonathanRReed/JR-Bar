import Foundation

/// What the linked Dot is for (`dot_role` in the settings document, echoed
/// as `lights.surfaces.dot.role`; `docs/CORE-PROTOCOL.md`, "The Dot's
/// role"). An unknown value reads as `extend`, exactly as the daemon does.
public enum DotRole: String, CaseIterable, Codable, Hashable, Sendable, Identifiable {
    /// The strip's own program, phase-locked, rendered for two LEDs.
    case extend
    /// A designated attention beacon: dark until something needs the person.
    case asks
    /// A busylight: steady red while the person is on a call
    /// (`state.presence`, fed by the app's mic and camera reading), and
    /// exactly the `asks` beacon the rest of the time. The daemon also
    /// holds it red for a report's `meeting_until`, which the app does not
    /// send yet.
    case call
    /// The Dot renders its own two-LED semantic display; nothing drives it
    /// but the Dot, so `lights.surfaces.dot.role` is absent.
    case status

    public var id: String { rawValue }

    public static func parse(_ raw: String?) -> DotRole {
        guard let raw, let role = DotRole(rawValue: raw) else { return .extend }
        return role
    }

    public var label: String {
        switch self {
        case .extend: return "Extend the strip"
        case .asks: return "Alert beacon"
        case .call: return "Call light"
        case .status: return "On its own"
        }
    }

    /// One sentence under the picker: what this role actually does, not
    /// what it is called.
    public var explanation: String {
        switch self {
        case .extend:
            return "Carries the strip's light onto the Dot, timed to the strip's own start and the Dot's measured clock. The Look below says how: moving light runs on through the Dot, or the strip folds into its two LEDs."
        case .asks:
            return "Dark until something needs you: amber for a permission request, red for a blocked error. A glance at the Dot alone answers \"do they need me?\"."
        case .call:
            return "Steady red while a call has the mic or camera. Held, never breathed, since it sits in view of the camera. Between calls it is the alert beacon."
        case .status:
            return "Its own two-LED status code, the way an unlinked Dot has always rendered. Nothing else drives it."
        }
    }

    /// Whether `dot_role_include_completions` means anything for this role:
    /// the beacon, and the call light between calls (it is the beacon then).
    public var usesCompletions: Bool { self == .asks || self == .call }
}
