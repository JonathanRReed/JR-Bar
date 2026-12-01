import Foundation

/// One new thing, as the What's New window shows it: a mark, a short
/// title, one sentence, and — where a click can show it — a Try it that
/// opens the surface.
struct WhatsNewEntry: Identifiable, Equatable, Sendable {
    /// Stable across releases; the tests key off it.
    let id: String
    /// An SF Symbol.
    let symbol: String
    /// Five words at most.
    let title: String
    /// One sentence.
    let detail: String
    /// What Try it runs through `AppCommandRouter`, on a click and only
    /// then; nil where there is nothing to open.
    var tryIt: AppCommand? = nil
    /// What Try it opens, in a few words: its tooltip and its VoiceOver
    /// hint.
    var opens: String? = nil
    /// A key chord shown as a chip: beside the title when the row also
    /// has Try it, on the right when it doesn't.
    var keys: String? = nil
}

/// What this release brings, in the order the window lists it.
///
/// The words are written last, from what actually merged: an entry whose
/// work didn't land comes out, and a row whose behaviour is still on the
/// morning's hand-check list says what it aims for rather than promising
/// it. No entry answers an agent or sends anything off the Mac; every
/// Try it is a command a link could run.
enum WhatsNewCatalog {
    /// `setup.json`'s `whatsNewSeen` is compared with this. A new
    /// release gets a new id, and the window comes back once.
    static let releaseID = "0.11.0"

    /// The header's one line.
    static let headline = "A calmer menu bar, a thinner Screen Bar, and less work for your Mac."

    /// The window has room for this many rows and no more: the lead and
    /// four cards. The view draws exactly this many.
    static let maximumRows = 5

    static let entries: [WhatsNewEntry] = [
        WhatsNewEntry(id: "mark", symbol: "sparkle", title: "One small mark",
            detail: "The menu bar icon is one mark that breathes while agents work and adds words only when something needs you.",
            tryIt: .settings(page: "general"), opens: "Opens General"),
        WhatsNewEntry(id: "hidden-stay-hidden", symbol: "eye.slash", title: "Hidden items stay hidden",
            detail: "The Menu Bar utility measures the bar each time it looks, so the pills macOS 27.3 adds beside the notch no longer bring hidden icons back.",
            tryIt: .settings(page: "notch-and-tools"), opens: "Opens Notch & Tools"),
        WhatsNewEntry(id: "screen-bar-line", symbol: "minus", title: "A thinner Screen Bar",
            detail: "It sits flush with the menu bar while its light is off, and lit it is a line two points high that runs out under each mark beside the notch.",
            tryIt: .settings(page: "lights"), opens: "Opens Lights"),
        WhatsNewEntry(id: "settings-six", symbol: "gearshape", title: "Settings in six pages",
            detail: "General, Agents, Alerts, Lights, Notch & Tools and Toys hold every control, and search finds each one where it now lives.",
            tryIt: .settings(page: "agents"), opens: "Opens Agents"),
        WhatsNewEntry(id: "lighter-again", symbol: "gauge.with.dots.needle.33percent", title: "Lighter again",
            detail: "The download is 30 MB where it was 37, the installed app 60 MB where it was 99, and the background service does less for every tool call."),
    ]
}

/// When the window comes up on its own: once per release, after Setup
/// has run to its end and never in the launch that shows Setup, at the
/// first moment the monitor is live, the session is unlocked and nothing
/// is full screen in front. Opening it by hand is never gated.
enum WhatsNewGate {
    /// Whether this launch owes the window.
    static func isArmed(setupFinished: Bool, setupShownThisLaunch: Bool, seen: String?,
                        release: String = WhatsNewCatalog.releaseID) -> Bool {
        setupFinished && !setupShownThisLaunch && seen != release
    }

    /// The facts a moment is judged by.
    struct Moment: Equatable, Sendable {
        var coreLive: Bool
        var locked: Bool
        var fullScreenInFront: Bool
        var asksWaiting = false
    }

    /// Whether now is a moment the window may take: the monitor has
    /// something to show, someone is at the Mac, and no film or
    /// full-screen work is in front.
    static func isRight(_ moment: Moment) -> Bool {
        moment.coreLive && !moment.locked && !moment.fullScreenInFront && !moment.asksWaiting
    }
}
