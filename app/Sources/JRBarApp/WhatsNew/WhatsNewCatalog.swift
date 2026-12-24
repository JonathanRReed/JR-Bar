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

/// What this release brings, in the order the window lists it. The first
/// entry gets the large card: lead with something a person can do. A fix
/// belongs in the release notes.
///
/// The words are written last, from what actually merged: an entry whose
/// work didn't land comes out, and a row whose behaviour is still on the
/// morning's hand-check list says what it aims for rather than promising
/// it. No entry answers an agent or sends anything off the Mac; every
/// Try it is a command a link could run.
enum WhatsNewCatalog {
    /// `setup.json`'s `whatsNewSeen` is compared with this. A new
    /// release gets a new id, and the window comes back once.
    static let releaseID = "0.16.0"

    /// The header's one line.
    static let headline = "A calmer menu bar, new lights and a clear view of what your agents cost."

    /// The window has room for this many rows and no more: the lead and
    /// four cards. The view draws exactly this many.
    static let maximumRows = 5

    static let entries: [WhatsNewEntry] = [
        WhatsNewEntry(id: "usage-trends", symbol: "chart.line.uptrend.xyaxis", title: "See your usage trends",
            detail: "The Usage Center shows tokens and estimated cost by day or by project.",
            tryIt: .window(.usage), opens: "Opens the Usage Center"),
        WhatsNewEntry(id: "studio-look", symbol: "lightspectrum.horizontal", title: "Pick lights by looking",
            detail: "Every effect moves in your agent's colour, one click uses it, and Undo puts the old one back.",
            tryIt: .window(.effects), opens: "Opens Studio"),
        WhatsNewEntry(id: "new-lights", symbol: "drop", title: "Water and Falling Blocks",
            detail: "Water fills while an agent works and moves with the lid, and pieces fall until the row is full."),
        WhatsNewEntry(id: "calm-menu-bar", symbol: "menubar.rectangle", title: "A calmer menu bar",
            detail: "JR-Bar holds still while icons come and go, and a tight bar gets slimmer meters."),
        WhatsNewEntry(id: "quiet-lights", symbol: "moon", title: "Quiet means dark",
            detail: "Quiet turns off every light, the Dot included, until a time you choose or until a Focus ends.",
            tryIt: .panel(toggle: false), opens: "Opens the panel"),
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
