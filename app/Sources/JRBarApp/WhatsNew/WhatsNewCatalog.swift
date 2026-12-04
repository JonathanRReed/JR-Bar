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
    static let releaseID = "0.12.0"

    /// The header's one line.
    static let headline = "Honest usage switches, quieter asks, and notch marks that come back."

    /// The window has room for this many rows and no more: the lead and
    /// four cards. The view draws exactly this many.
    static let maximumRows = 5

    static let entries: [WhatsNewEntry] = [
        WhatsNewEntry(id: "usage-honest", symbol: "checkmark.shield", title: "Usage switches tell the truth",
            detail: "A Read usage switch is on only when JR-Bar really reads that provider, and a change made outside the app waits beside it for Keep or Discard.",
            tryIt: .settings(page: "agents"), opens: "Opens Agents"),
        WhatsNewEntry(id: "ask-hold", symbol: "bell.badge", title: "Quieter ask alerts",
            detail: "An ask that closes within a second and a half no longer sends a Mac alert, so auto mode stops flashing questions you never had to answer.",
            tryIt: .settings(page: "alerts"), opens: "Opens Alerts"),
        WhatsNewEntry(id: "notch-marks-back", symbol: "arrow.uturn.backward", title: "Notch marks come back",
            detail: "Swipe sideways over the Screen Bar, or choose Show Notch Marks Again in the menu, to bring back marks you dismissed.",
            tryIt: .settings(page: "lights"), opens: "Opens Lights"),
        WhatsNewEntry(id: "provider-limits", symbol: "chart.bar", title: "More from each provider",
            detail: "Codex, Claude, Cursor and Gemini show the monthly limits, spend and credits their accounts report."),
        WhatsNewEntry(id: "pq-peers", symbol: "lock.shield", title: "Post-quantum remote peers",
            detail: "Remote peers prefer a post-quantum SSH key exchange when both Macs support it, and a setting can require one."),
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
