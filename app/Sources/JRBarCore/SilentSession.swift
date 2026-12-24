import Foundation

/// A working session that has gone silent: the agent is listed as running,
/// its process still vouches for it, and it has said nothing for a while.
/// The daemon decides that (`CoreSession.quiet`), because only it hears
/// every tool call start and finish; this says for how long.
public enum SilentSession {
    /// Seconds since a quiet row's last signal, else nil. Pure: the clock
    /// comes in as an argument.
    public static func silence(of session: CoreSession, now: Date) -> TimeInterval? {
        guard session.quiet, let signal = session.updatedAt ?? session.since else { return nil }
        return max(0, now.timeIntervalSince1970 - signal)
    }
}

/// Says each silent stretch once. A stretch is one session's quiet since one
/// last signal: it is announced the first time the daemon calls it quiet, and
/// not again until the session speaks (a new last signal) and goes quiet
/// again. Value type with an injected clock; the app feeds it the sessions
/// on every state and on a slow tick.
public struct SilentSessionWatcher: Equatable, Sendable {
    public struct Notice: Equatable, Sendable {
        public var session: String
        public var label: String
        public var seconds: TimeInterval
    }

    /// Session id -> the last-signal time of the stretch already announced.
    private var announced: [String: Double] = [:]

    public init() {}

    /// The stretches that just became worth a word. `muted` names sessions
    /// the person has quieted or is looking at: they are left unannounced
    /// so the word comes if they are still silent when that ends.
    public mutating func observe(_ sessions: [CoreSession], now: Date, muted: (CoreSession) -> Bool = { _ in false }) -> [Notice] {
        var live: Set<String> = []
        var notices: [Notice] = []
        for session in sessions where !session.isChildWorker && !session.isRemote {
            live.insert(session.id)
            let signal = session.updatedAt ?? session.since ?? 0
            guard let seconds = SilentSession.silence(of: session, now: now) else {
                // It spoke, or is no longer silent: the next quiet is a new stretch.
                announced[session.id] = nil
                continue
            }
            if announced[session.id] == signal { continue }
            if muted(session) { continue }
            announced[session.id] = signal
            notices.append(Notice(session: session.id, label: session.displayLabel, seconds: seconds))
        }
        announced = announced.filter { live.contains($0.key) }
        return notices
    }

    /// "jr-bar has been silent for 12m": the banner's words.
    public static func title(_ notice: Notice) -> String {
        "\(notice.label) has been silent for \(FinishBanner.durationWords(notice.seconds) ?? "a while")"
    }

    /// The banner for a notice, after quiet's hold: nil while a Focus or a
    /// quiet mode holds courtesy banners. Silence is a courtesy kind, like a
    /// finish: only the `all` outbound level admits it.
    public static func banner(for notice: Notice, focus: CoreFocus?) -> EventDelivery.Notification? {
        let delivery = EventDelivery(notification: .init(identifier: "silent:\(notice.session)", title: title(notice),
                                                         body: body, session: notice.session))
        let event = CoreEvent(id: "silent:\(notice.session)", kind: "silent_session")
        return EventPolicy.holdingQuiet(delivery, for: event, focus: focus).notification
    }

    public static let body = "It is still running but has sent nothing for a while. Click to open the session."
}
