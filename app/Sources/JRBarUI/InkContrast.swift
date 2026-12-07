import AppKit
import SwiftUI

/// The four looks ink takes: light or dark, each with and without Increase
/// Contrast. Every text colour in JR-Bar is a row of this table, so a test
/// can hold each one to the WCAG ratio on every plate it may sit on.
public enum InkLook: CaseIterable, Sendable, Hashable {
    case light, dark, lightIncreased, darkIncreased

    public var isDark: Bool { self == .dark || self == .darkIncreased }
    public var isIncreased: Bool { self == .lightIncreased || self == .darkIncreased }

    public init(dark: Bool, increased: Bool) {
        switch (dark, increased) {
        case (false, false): self = .light
        case (true, false): self = .dark
        case (false, true): self = .lightIncreased
        case (true, true): self = .darkIncreased
        }
    }
}

/// An sRGB colour with alpha, as plain numbers a test can compute with.
public struct InkRGBA: Sendable, Hashable {
    public var red: Double
    public var green: Double
    public var blue: Double
    public var alpha: Double

    public init(red: Double, green: Double, blue: Double, alpha: Double = 1) {
        self.red = red
        self.green = green
        self.blue = blue
        self.alpha = alpha
    }

    public init(hex: UInt32, alpha: Double = 1) {
        self.init(red: Double((hex >> 16) & 0xFF) / 255, green: Double((hex >> 8) & 0xFF) / 255,
                  blue: Double(hex & 0xFF) / 255, alpha: alpha)
    }

    public static func gray(_ level: Double, alpha: Double = 1) -> InkRGBA {
        InkRGBA(red: level, green: level, blue: level, alpha: alpha)
    }

    /// This colour laid over an opaque plate.
    public func composited(over plate: InkRGBA) -> InkRGBA {
        InkRGBA(red: red * alpha + plate.red * (1 - alpha), green: green * alpha + plate.green * (1 - alpha),
                blue: blue * alpha + plate.blue * (1 - alpha))
    }
}

/// The surfaces text sits on. All are opaque stand-ins: `glass` is the panel's
/// material, set a little worse than the proofs draw it so a bright or dark
/// wallpaper behind it still leaves the text readable.
public enum InkPlate: CaseIterable, Sendable, Hashable {
    case content, window, group, glass

    public func color(_ look: InkLook) -> InkRGBA {
        let dark = look.isDark
        switch self {
        case .content: return dark ? InkRGBA(hex: 0x232325) : InkRGBA(hex: 0xFFFFFF)
        case .window: return dark ? InkRGBA(hex: 0x1E1E20) : InkRGBA(hex: 0xF3F3F5)
        case .group:
            // `Ink.group`: white over the window plate.
            return InkRGBA.gray(1, alpha: dark ? 0.055 : 0.90).composited(over: InkPlate.window.color(look))
        case .glass: return .gray(dark ? 0.17 : 0.90)
        }
    }
}

public enum InkContrast {
    /// WCAG AA for body text.
    public static let body = 4.5
    /// WCAG AA for large text and for graphics that carry no words.
    public static let large = 3.0

    public static func luminance(_ colour: InkRGBA) -> Double {
        func linear(_ channel: Double) -> Double {
            channel <= 0.03928 ? channel / 12.92 : pow((channel + 0.055) / 1.055, 2.4)
        }
        return 0.2126 * linear(colour.red) + 0.7152 * linear(colour.green) + 0.0722 * linear(colour.blue)
    }

    /// The WCAG contrast ratio of `foreground` laid over an opaque `plate`.
    public static func ratio(_ foreground: InkRGBA, over plate: InkRGBA) -> Double {
        let top = luminance(foreground.composited(over: plate))
        let bottom = luminance(plate)
        return (max(top, bottom) + 0.05) / (min(top, bottom) + 0.05)
    }
}

/// Every colour JR-Bar sets words in. `label`, `secondary`, `tertiary` and
/// `stale` are the neutral levels; the rest are the status colours as text,
/// darker than their fills in light mode so words in them read on a plate.
/// `decorative` is for marks that carry no words (separators, chevrons).
public enum TextInk: CaseIterable, Sendable, Hashable {
    case label, secondary, tertiary, stale
    case working, done, attention, failure, reset, live
    case decorative

    /// The ratio this ink must reach on every plate.
    public var minimumRatio: Double { self == .decorative ? InkContrast.large : InkContrast.body }

    public var isStatus: Bool {
        switch self {
        case .working, .done, .attention, .failure, .reset, .live: true
        default: false
        }
    }

    public func color(_ look: InkLook) -> InkRGBA {
        if let alphas = neutralAlpha {
            let alpha = look.isIncreased ? alphas.increased : alphas.normal
            return .gray(look.isDark ? 1 : 0, alpha: look.isDark ? alpha.dark : alpha.light)
        }
        let hex = statusHex!
        let value = switch look {
        case .light: hex.light
        case .dark: hex.dark
        case .lightIncreased: hex.lightIncreased
        case .darkIncreased: hex.darkIncreased
        }
        return InkRGBA(hex: value)
    }

    /// The fill this status paints for dots and badges, which stays the bright
    /// colour in every look. Nil for the neutral levels.
    public func fill(_ look: InkLook) -> InkRGBA? {
        guard let fill = fillHex else { return nil }
        return InkRGBA(hex: look.isDark ? fill.dark : fill.light)
    }

    /// Text on that fill: white where it reads, black where it does not.
    public func onFill(_ look: InkLook) -> InkRGBA? {
        guard let fill = fill(look) else { return nil }
        let white = InkRGBA.gray(1)
        return InkContrast.ratio(white, over: fill) >= InkContrast.body ? white : .gray(0)
    }

    private typealias Pair = (light: Double, dark: Double)

    private var neutralAlpha: (normal: Pair, increased: Pair)? {
        switch self {
        case .label: ((0.86, 0.90), (1.0, 1.0))
        case .secondary: ((0.68, 0.70), (0.86, 0.88))
        case .tertiary: ((0.58, 0.52), (0.76, 0.78))
        case .stale: ((0.58, 0.54), (0.76, 0.78))
        case .decorative: ((0.50, 0.42), (0.62, 0.62))
        default: nil
        }
    }

    private var statusHex: (light: UInt32, dark: UInt32, lightIncreased: UInt32, darkIncreased: UInt32)? {
        switch self {
        case .working: (0x0059BA, 0x47A3FF, 0x003E82, 0x96CAFF)
        case .done: (0x1A6D2D, 0x30D158, 0x124D20, 0x83E39B)
        case .attention: (0x8C5200, 0xFF9F0A, 0x633A00, 0xFFC56C)
        case .failure: (0xAC2820, 0xFF7269, 0x791C17, 0xFFB1AC)
        case .reset: (0x4E4CBF, 0x9896FF, 0x373585, 0xC3C2FF)
        case .live: (0x1C6875, 0x40C8E0, 0x144A54, 0x89DDEC)
        default: nil
        }
    }

    private var fillHex: (light: UInt32, dark: UInt32)? {
        switch self {
        case .working: (0x007AFF, 0x0A84FF)
        case .done: (0x28A745, 0x30D158)
        case .attention: (0xFF9500, 0xFF9F0A)
        case .failure: (0xE5352B, 0xFF453A)
        case .reset: (0x5E5CE6, 0x7D7AFF)
        case .live: (0x30B0C7, 0x40C8E0)
        default: nil
        }
    }
}

extension InkLook {
    /// The Increase Contrast state a proof or preview forces; nil follows macOS.
    /// Task-local, so one test's forced look never reaches another's drawing.
    @TaskLocal private static var forcedIncrease: Bool?

    static func forcing<T>(increased: Bool?, _ body: () throws -> T) rethrows -> T {
        try $forcedIncrease.withValue(increased, operation: body)
    }

    /// The look for a drawing appearance. Increase Contrast is on when macOS
    /// says so, when the appearance is a high-contrast one, or when
    /// `increased` asks for it (the environment's `jrbarAccessibility`).
    static func resolve(_ appearance: NSAppearance, increased: Bool = false) -> InkLook {
        let dark = appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
        let high = [NSAppearance.Name.accessibilityHighContrastAqua, .accessibilityHighContrastDarkAqua,
                    .accessibilityHighContrastVibrantLight, .accessibilityHighContrastVibrantDark]
            .contains(appearance.name)
        return InkLook(dark: dark, increased: increased || (forcedIncrease ?? (NSWorkspace.shared.accessibilityDisplayShouldIncreaseContrast || high)))
    }
}

public extension JRBarTokens.Ink {
    /// Runs `body` with Increase Contrast forced on or off for every ink token,
    /// including the static ones, so a render proof or a preview can draw the
    /// look macOS would. Nil follows macOS. Draw synchronously inside it.
    static func withIncreasedContrast<T>(_ increased: Bool?, _ body: () throws -> T) rethrows -> T {
        try InkLook.forcing(increased: increased, body)
    }
}
