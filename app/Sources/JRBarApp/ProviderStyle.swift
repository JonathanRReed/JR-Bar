import AppKit
import JRBarCore
import JRBarUI
import SwiftUI
import Synchronization

/// How a provider looks everywhere in the app: its name, the accent the
/// Python app assigns it today (`sidepulse.colors.default_agent_color`),
/// and its mark.
struct ProviderStyle: Hashable, Sendable {
    enum Glyph: Hashable, Sendable {
        case symbol(String)
        /// One or two characters drawn in the accent.
        case text(String)
        /// The provider's real mark: a `ProviderLogo` id ("openai" for
        /// Codex, since the mark is what it depicts).
        case logo(String)
    }

    let id: String
    let name: String
    let accentHex: String
    let glyph: Glyph
    /// The glyph the provider wore before it had its mark, drawn only if
    /// the mark ever fails to load (a test keeps that from happening for
    /// every provider in the table).
    var fallback: Glyph = .symbol(ProviderStyle.unknownSymbol)

    /// An unknown provider's symbol, and the fallback of last resort.
    static let unknownSymbol = "questionmark"

    /// What a surface draws for this provider, resolved: the mark itself
    /// when it loads, else the symbol or letters it falls back to.
    enum Mark {
        case logo(ProviderLogo)
        case symbol(String)
        case text(String)
    }

    var mark: Mark {
        switch glyph {
        case .logo(let id):
            if let logo = ProviderLogo.named(id) { return .logo(logo) }
            switch fallback {
            case .symbol(let name): return .symbol(name)
            case .text(let text): return .text(text)
            case .logo: return .symbol(Self.unknownSymbol)
            }
        case .symbol(let name): return .symbol(name)
        case .text(let text): return .text(text)
        }
    }

    var accent: Color { Color(nsColor: nsAccent) }

    var nsAccent: NSColor { NSColor(hex: accentHex) ?? .secondaryLabelColor }

    /// The accent as a mark's ink on `surface`: the accent itself where it
    /// reads, lifted or deepened to 3:1 where it would vanish (Grok's grey
    /// on a dark tile, Cursor's yellow on a light one). The contrast
    /// bisection is a pure function of (accent, surface), so the answer is
    /// kept — the Overview graph asks for it per node per drawn frame.
    func markInk(on surface: ProviderMarkInk.Surface) -> Color {
        // An unparseable hex falls back to a dynamic colour whose sRGB is
        // bound to the current appearance — compute it fresh rather than
        // bake one appearance's read under the hex key.
        guard let accent = NSColor(hex: accentHex) else {
            return Color(nsColor: ProviderMarkInk.ink(for: nsAccent, on: surface))
        }
        let key = "\(accentHex)|\(surface)"
        let color = Self.inkCache.withLock { cache in
            if let hit = cache[key] { return hit }
            let made = ProviderMarkInk.ink(for: accent, on: surface)
            cache[key] = made
            return made
        }
        return Color(nsColor: color)
    }

    private static let inkCache = Mutex<[String: NSColor]>([:])

    /// A tile's ink in the given colour scheme.
    func markInk(dark: Bool) -> Color { markInk(on: dark ? .darkPlate : .lightPlate) }

    /// Accent colours from `src/sidepulse/colors.py` (brand table plus the
    /// pinned palette slots), captured 2026-09-09. Marks from
    /// `ProviderLogoData` (sources in `app/Resources/ProviderLogos`); the
    /// data also carries the Codex app mark (`codex`), xAI's letter mark
    /// (`xai`), the full OpenClaw mascot (`openclaw.molty`) and the rounded
    /// Gemini sparkle (`gemini.lobe`), so a mark below can be swapped for one.
    static let table: [String: ProviderStyle] = Dictionary(uniqueKeysWithValues: [
        ProviderStyle(id: "claude", name: "Claude", accentHex: ProviderPalette.hex(for: "claude"), glyph: .logo("claude"),
                      fallback: .symbol("asterisk")),
        // The OpenAI blossom, the ChatGPT mark people know Codex by.
        ProviderStyle(id: "codex", name: "Codex", accentHex: ProviderPalette.hex(for: "codex"), glyph: .logo("openai"),
                      fallback: .symbol("chevron.left.forwardslash.chevron.right")),
        ProviderStyle(id: "gemini", name: "Gemini", accentHex: ProviderPalette.hex(for: "gemini"), glyph: .logo("gemini"),
                      fallback: .symbol("sparkle")),
        ProviderStyle(id: "pi", name: "Pi", accentHex: ProviderPalette.hex(for: "pi"), glyph: .logo("pi"), fallback: .text("π")),
        ProviderStyle(id: "grok", name: "Grok", accentHex: ProviderPalette.hex(for: "grok"), glyph: .logo("grok"), fallback: .symbol("bolt.fill")),
        ProviderStyle(id: "devin", name: "Devin", accentHex: ProviderPalette.hex(for: "devin"), glyph: .logo("devin"),
                      fallback: .symbol("diamond.fill")),
        ProviderStyle(id: "opencode", name: "OpenCode", accentHex: ProviderPalette.hex(for: "opencode"), glyph: .logo("opencode"),
                      fallback: .symbol("terminal.fill")),
        // OpenClaw's own menu-bar critter: it reads at every size, where
        // the full mascot blurs below 16 pt.
        ProviderStyle(id: "openclaw", name: "OpenClaw", accentHex: ProviderPalette.hex(for: "openclaw"), glyph: .logo("openclaw"),
                      fallback: .symbol("pawprint.fill")),
        ProviderStyle(id: "antigravity", name: "Antigravity", accentHex: ProviderPalette.hex(for: "antigravity"), glyph: .logo("antigravity"),
                      fallback: .symbol("arrow.up.to.line")),
        ProviderStyle(id: "cursor", name: "Cursor", accentHex: ProviderPalette.hex(for: "cursor"), glyph: .logo("cursor"),
                      fallback: .symbol("cursorarrow")),
        ProviderStyle(id: "hermes", name: "Hermes Agent", accentHex: ProviderPalette.hex(for: "hermes"), glyph: .logo("hermes"),
                      fallback: .symbol("paperplane.fill")),
        ProviderStyle(id: "kiro", name: "Kiro", accentHex: ProviderPalette.hex(for: "kiro"), glyph: .logo("kiro"), fallback: .text("K")),
        // A usage source rather than an agent: the daemon reports it in
        // `state.usage.providers` (`provider_usage_cli.py`), so the Usage
        // Center needs a name for it that is not "Openai-api". The same
        // blossom as Codex; the colour and the name tell them apart.
        ProviderStyle(id: "kimi", name: "Kimi Code", accentHex: ProviderPalette.hex(for: "kimi"), glyph: .logo("kimi"), fallback: .text("K")),
        ProviderStyle(id: "kilo", name: "Kilo", accentHex: ProviderPalette.hex(for: "kilo"), glyph: .logo("kilo"), fallback: .symbol("bolt.horizontal.fill")),
        ProviderStyle(id: "factory", name: "Factory", accentHex: ProviderPalette.hex(for: "factory"), glyph: .logo("factory"), fallback: .symbol("f.square")),
        ProviderStyle(id: "openai-api", name: "OpenAI API", accentHex: ProviderPalette.hex(for: "openai-api"), glyph: .logo("openai"),
                      fallback: .symbol("key.horizontal.fill")),
        // A usage source the daemon appends to the usage graph when its
        // T3 coverage exists — matches the daemon's own "T3 Code" label.
        ProviderStyle(id: "t3code", name: "T3 Code", accentHex: ProviderPalette.hex(for: "t3code"), glyph: .logo("t3code"),
                      fallback: .symbol("cube")),
        // JR-Bar's own rows: the daemon bundles orphaned workers of mixed
        // providers into one "Background agents" row under this id
        // (`mailbox._candidate_for_orphan_workers`). JR-Bar's notch-cap mark.
        ProviderStyle(id: "jrbar", name: "JR-Bar", accentHex: ProviderPalette.hex(for: "jrbar"), glyph: .logo("jrbar"),
                      fallback: .symbol("square.stack.3d.up.fill")),
    ].map { ($0.id, $0) })

    static func style(for provider: String) -> ProviderStyle {
        let key = ProviderID.canonical(provider)
        if let known = table[key] { return known }
        // Unknown providers get a neutral tile and a readable name, never a blank.
        let name = key.isEmpty ? "Agent" : key.prefix(1).uppercased() + key.dropFirst()
        return ProviderStyle(id: key, name: name, accentHex: ProviderPalette.hex(for: key), glyph: .symbol(unknownSymbol))
    }

    /// The default style with a configured `colors.agent_colors.<id>`
    /// applied over `accentHex` when the stored hex validates; the
    /// default unchanged when it does not.
    static func style(for provider: String, document: SettingsDocument?) -> ProviderStyle {
        let style = style(for: provider)
        guard let hex = document?.agentColorHex(style.id) else { return style }
        return ProviderStyle(id: style.id, name: style.name, accentHex: hex, glyph: style.glyph,
                             fallback: style.fallback)
    }

}

/// What colour a state is, everywhere in the app. One place, because the
/// alternative is what shipped: `Tone.neutral.color` and `Tone.failure.color` written out
/// at each call site, some rows colouring a failure and some not, and the
/// hardware meanwhile painting failures in the Ask colour.
///
/// These are the system's semantic colours rather than the hardware hexes
/// (`colors.MODE_*`) on purpose -- a menu is not a strip and should follow
/// the user's accent and contrast settings -- but the vocabulary is the
/// same one, and the split that matters is the same split: waiting is
/// amber, failed is red, and they are never each other.
extension SessionActivity {
    var tint: Color {
        switch self {
        case .working: return .accentColor
        case .waiting: return Tone.ask.color
        case .done: return Tone.done.color
        case .failed: return Tone.failure.color
        case .ended, .idle: return .secondary
        }
    }

    /// `tint` as words or a glyph on a plate. `tint` stays the bright hue for
    /// dots, rings and fills (and the notch card, which draws on black).
    var textTint: Color {
        switch self {
        case .working: return JRBarTokens.Ink.workingText
        case .waiting: return Tone.ask.textColor
        case .done: return Tone.done.textColor
        case .failed: return Tone.failure.textColor
        case .ended, .idle: return JRBarTokens.Ink.secondary
        }
    }

    /// Whether the state word is worth shouting. Waiting shouts because it
    /// is costing you time; failed shouts because it is over and you do not
    /// know it. Everything else is quiet.
    var wordIsLoud: Bool { self == .waiting || self == .failed }

    /// The colour the state WORD takes in a row, on a plate that follows
    /// the window's look. The notch card draws `wordColor` on black.
    var wordTextColor: Color {
        if wordIsLoud { return textTint }
        return self == .ended ? JRBarTokens.Ink.tertiary : JRBarTokens.Ink.secondary
    }

    /// The state word on the notch card's black plate.
    var wordColor: Color {
        if wordIsLoud { return tint }
        return self == .ended ? Color.secondary.opacity(0.65) : .secondary
    }
}
