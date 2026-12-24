import Foundation

/// The one way every surface says that an agent waits for the person.
public enum NeedsYou {
    public static let word = "Needs you"
    /// "Claude parser needs you".
    public static func sentence(_ who: String) -> String { "\(who) needs you" }
    /// "1 needs you", "2 need you".
    public static func count(_ count: Int) -> String { count == 1 ? "1 needs you" : "\(count) need you" }
}

/// The words every surface uses for the monitor's connection. The client's
/// own reasons ("core closed the socket", a strerror) belong in the log and
/// Diagnostics; a person reads these instead.
///
/// - `connection(_:hasState:)` is the short status: a row value, a menu
///   line, a banner title.
/// - `reason(_:)` is the plain sentence for why it dropped, from the
///   client's raw reason or from an error a command threw.
/// - `restarting(failures:delay:)` and `crashed(failures:)` are the
///   supervisor's two bad states.
public enum MonitorWords {
    public static let externalDaemon = "Another process is using JR-Bar's background service socket."
    public static let label = "Background service stopped"
    public static let sentence = "The \(SurfaceWords.backgroundService) is not connected."
    public static let unavailable = "Background service unavailable"
    public static let reconnecting = "Reconnecting…"
    public static let startingSlowly = "Still waiting for the \(SurfaceWords.backgroundService)"
    public static let starting = "Starting the \(SurfaceWords.backgroundService)…"
    public static let connected = "Connected"
    public static let waiting = "Connected, waiting for the first update"
    public static let notConnected = "Not connected"
    public static let notRunning = "The \(SurfaceWords.backgroundService) is not running."
    public static let notStarted = "Not started"
    /// What a refused action says: nothing here reconnects by hand, so it
    /// does not ask the person to.
    public static let tryAgainLater = "\(sentence) Try again once it is running."

    /// The connection as a short status. `hasState` is whether the first
    /// state document has arrived on this connection. A supervised child
    /// waiting for its first state reads as starting.
    public static func connection(_ connection: CoreModel.Connection, hasState: Bool = true,
                                  supervisor: CoreSupervisor.State? = nil,
                                  startup: CoreModel.SupervisedStartup? = nil) -> String {
        if let words = startingWords(connection, hasState: hasState, supervisor: supervisor, startup: startup) {
            return words
        }
        switch connection {
        case .connected: return hasState ? self.connected : self.waiting
        case .connecting(let attempt): return attempt <= 1 && startup != .receivedState ? self.starting : self.reconnecting
        case .disconnected: return self.notConnected
        case .idle: return self.notStarted
        }
    }

    /// The words while the service JR-Bar started has not sent its first
    /// update, or nil once that is not what is happening.
    static func startingWords(_ connection: CoreModel.Connection, hasState: Bool, supervisor: CoreSupervisor.State?,
                              startup: CoreModel.SupervisedStartup?) -> String? {
        if startup == .waitingLonger { return startingSlowly }
        guard case .running? = supervisor, !hasState, startup != .receivedState else { return nil }
        if case .disconnected(let raw) = connection, reason(raw) != notRunning { return nil }
        return starting
    }

    /// A plain sentence for the client's raw disconnect reason. Unknown
    /// reasons read as `sentence`, never as the raw text.
    public static func reason(_ raw: String) -> String {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        for (needle, words) in reasonWords where text.contains(needle) { return words }
        return sentence
    }

    /// A plain sentence for an error a monitor command threw: the error's
    /// own description when it has one, else `sentence`.
    public static func reason(_ error: Error) -> String {
        if let described = (error as? LocalizedError)?.errorDescription, !described.isEmpty { return described }
        return sentence
    }

    /// The supervisor restarts a monitor that exited. Nothing redraws this
    /// line as the wait runs down, so it does not count.
    public static func restarting(failures: Int, delay: TimeInterval) -> String {
        "The background service stopped. A restart is scheduled."
    }

    /// The supervisor gave up after too many exits in a short time. The
    /// restart action sits beside this sentence on every surface, so it does
    /// not name a place to find it.
    public static func crashed(failures: Int) -> String {
        let times = failures == 1 ? "once" : "\(failures) times"
        return "The background service crashed \(times)."
    }

    // MARK: The one offline state

    /// The action every surface offers while the background service is
    /// stopped. One verb, one object, so a person who learned it on the panel
    /// finds the same button in Settings, Usage Center, Setup and the menu.
    public static let restartAction = "Restart background service"

    /// What the person is told after pressing the action.
    public static let restartingNow = "Restarting the \(SurfaceWords.backgroundService)…"

    /// Whether the connection is a service that has stopped, as opposed to one
    /// that is still coming up. The first couple of attempts and a connection
    /// that is waiting for its first update are progress, not an outage;
    /// every other state that is not live offers the restart.
    public static func isOffline(_ connection: CoreModel.Connection, supervisor: CoreSupervisor.State? = nil,
                                 hasState: Bool = false, startup: CoreModel.SupervisedStartup? = nil) -> Bool {
        switch supervisor {
        case .crashed?, .backingOff?, .stopped?, .externalDaemon?: return true
        default: break
        }
        if startingWords(connection, hasState: hasState, supervisor: supervisor, startup: startup) != nil { return false }
        switch connection {
        case .connected: return false
        case .connecting(let attempt): return attempt > 2
        case .disconnected, .idle: return true
        }
    }

    /// Where the service is: serving, coming up, or stopped.
    public enum Phase: Equatable, Sendable { case live, starting, offline }

    public static func phase(_ connection: CoreModel.Connection, hasState: Bool,
                             supervisor: CoreSupervisor.State? = nil,
                             startup: CoreModel.SupervisedStartup? = nil) -> Phase {
        if isOffline(connection, supervisor: supervisor, hasState: hasState, startup: startup) { return .offline }
        return connection == .connected && hasState ? .live : .starting
    }

    /// The one-line cause under the headline, from what the connection and
    /// the supervisor say. The same sentence on every surface.
    public static func offlineCause(_ connection: CoreModel.Connection, supervisor: CoreSupervisor.State? = nil) -> String {
        switch supervisor {
        case .externalDaemon?: return externalDaemon
        case .crashed(let failures)?: return crashed(failures: failures)
        case .backingOff(let failures, let delay)?: return restarting(failures: failures, delay: delay)
        case .stopped?: return notRunning
        default: break
        }
        switch connection {
        case .disconnected(let reason): return self.reason(reason)
        case .connecting: return "The connection dropped. JR-Bar is trying to reconnect."
        case .connected, .idle: return sentence
        }
    }

    /// The one headline for a service that is not live. It says "stopped" only
    /// on evidence: the supervisor saw the process go, or nothing it runs
    /// answers. A process that is running, or a socket that is there and will
    /// not let JR-Bar in, is "unavailable".
    public static func headline(_ connection: CoreModel.Connection, supervisor: CoreSupervisor.State? = nil,
                                hasState: Bool = false, startup: CoreModel.SupervisedStartup? = nil) -> String {
        var processRunning = false
        switch supervisor {
        case .externalDaemon?: return unavailable
        case .crashed?, .backingOff?, .stopped?: return label
        case .running?: processRunning = true
        default: break
        }
        if let words = startingWords(connection, hasState: hasState, supervisor: supervisor, startup: startup) {
            return words
        }
        switch connection {
        case .connecting(let attempt): return attempt <= 1 && startup != .receivedState ? starting : reconnecting
        case .connected: return hasState ? connected : waiting
        case .idle: return processRunning ? starting : unavailable
        case .disconnected(let raw):
            return !processRunning && reason(raw) == notRunning ? label : unavailable
        }
    }

    /// What a surface says while the service is stopped: the headline, the
    /// cause, the action. `kept` is what the surface still shows from before
    /// ("Showing the last readings."), when it shows anything.
    public struct OfflineNotice: Equatable, Sendable {
        public let title: String
        public let detail: String
        public let actionTitle: String

        /// The same notice with what this surface adds after the cause.
        public func adding(_ line: String) -> OfflineNotice {
            OfflineNotice(title: title, detail: detail + " " + line, actionTitle: actionTitle)
        }
    }

    public static func offlineNotice(_ connection: CoreModel.Connection = .idle, supervisor: CoreSupervisor.State? = nil,
                                     hasState: Bool = false, startup: CoreModel.SupervisedStartup? = nil,
                                     kept: String? = nil) -> OfflineNotice {
        let cause = offlineCause(connection, supervisor: supervisor)
        let title = headline(connection, supervisor: supervisor, hasState: hasState, startup: startup)
        return OfflineNotice(title: title, detail: kept.map { cause + " " + $0 } ?? cause, actionTitle: restartAction)
    }

    /// The panel's shorter card for the same moment: what stopped, that the
    /// agents did not, and the way back. The cause is its tooltip, unless the
    /// cause is something the button cannot fix.
    public static func panelNotice(supervisor: CoreSupervisor.State? = nil) -> OfflineNotice {
        var detail = "Your agents are still running."
        if case .externalDaemon? = supervisor { detail = externalDaemon }
        return OfflineNotice(title: "JR-Bar has stopped watching", detail: detail, actionTitle: "Start again")
    }

    /// The status item's tooltip line while the service is stopped: what is
    /// wrong, and where the action is.
    public static func menuHint(_ connection: CoreModel.Connection = .idle, supervisor: CoreSupervisor.State? = nil,
                                hasState: Bool = false, startup: CoreModel.SupervisedStartup? = nil) -> String {
        let title = headline(connection, supervisor: supervisor, hasState: hasState, startup: startup)
        let cause = offlineCause(connection, supervisor: supervisor)
        return "\(title). \(cause) Choose \(restartAction) in this menu."
    }

    /// "Showing the last readings it reported." The old figures stay on the
    /// screen, marked, rather than being erased.
    public static func keptLine(_ what: String) -> String { "Showing the last \(what) it reported." }

    /// What an empty window says while there is nothing to read: what is
    /// missing and what brings it back. The headline and the action are the
    /// banner's, so they are not said twice.
    public static func waitingFor(_ what: String) -> String { "\(what) will show here once the \(SurfaceWords.backgroundService) is running." }

    /// Lowercased fragments of the client's reasons and strerror texts,
    /// each with its sentence. Checked in order.
    private static let reasonWords: [(String, String)] = [
        ("closed the socket", "The background service closed the connection."),
        ("connection reset", "The background service closed the connection."),
        ("broken pipe", "The background service closed the connection."),
        ("no hello", "The background service started but did not answer."),
        ("connection refused", notRunning),
        ("no such file", notRunning),
        ("timed out", "The background service did not answer in time."),
        ("did not reply", "The background service did not answer in time."),
        ("owned by uid", "The background service's connection belongs to another user."),
        ("permission denied", "JR-Bar may not open the background service's connection."),
        ("frame over", "The background service sent an update too large to read."),
        ("stopped", "The connection was closed."),
    ]
}

extension CoreModel {
    /// The headline every surface prints while the service is not live, so no
    /// two of them can call the same moment by different names.
    public var serviceHeadline: String {
        if connection == .connected, stateRejected != nil, supervisedStartup != .waitingLonger {
            return MonitorWords.unavailable
        }
        return MonitorWords.headline(connection, supervisor: supervisorState, hasState: state != nil,
                                     startup: supervisedStartup)
    }

    public var serviceIsOffline: Bool {
        MonitorWords.isOffline(connection, supervisor: supervisorState, hasState: state != nil, startup: supervisedStartup)
    }

    public func offlineNotice(kept: String? = nil) -> MonitorWords.OfflineNotice {
        MonitorWords.offlineNotice(connection, supervisor: supervisorState, hasState: state != nil,
                                   startup: supervisedStartup, kept: kept)
    }
}

public enum HookStatus: String, CaseIterable, Sendable {
    case live, quiet, notInstalled, off, notReported

    public init(_ raw: String?) {
        switch raw {
        case "ok": self = .live
        case "stale": self = .quiet
        case "missing": self = .notInstalled
        case "disabled": self = .off
        default: self = .notReported
        }
    }

    public var word: String {
        switch self {
        case .live: "Live"
        case .quiet: "Connected, nothing yet"
        case .notInstalled: "Not installed"
        case .off: "Off"
        case .notReported: "Not reported"
        }
    }
}

public enum UsageStatus: String, CaseIterable, Sendable {
    case stale, usedUp, runsOut, noReading, noQuotaSource, noPace, reset, holding, paused, comfortable, notBurning, resetsFirst, incident
    case off, needsConsent, needsSignIn, unavailable, ready

    public static func sourceState(_ raw: String?) -> Self {
        switch raw {
        case "ready": .ready
        case "stale", "source_idle", "missing_recent", "failing": .stale
        case "disabled", "off": .off
        case "needs_consent": .needsConsent
        case "needs_sign_in": .needsSignIn
        case "no_quota_source": .noQuotaSource
        default: .unavailable
        }
    }

    public static func provider(_ provider: CoreProviderUsage) -> Self {
        if provider.incident?.isEmpty == false { return .incident }
        if provider.usageIsOff || ["disabled", "off"].contains(provider.state) { return .off }
        if provider.isSignedOut || ["sign_in", "resign_in"].contains(provider.actionKind ?? "") { return .needsSignIn }
        if provider.actionKind == "manage" {
            let consentReasons = ["usage_consent_required", "browser_consent_required", "browser_refresh_consent_required"]
            return consentReasons.contains(provider.reason ?? "") ? .needsConsent : .needsSignIn
        }
        // The daemon's answer that this account has no quota ("no Go
        // subscription", "this plan reports none") is neutral, whatever
        // state carried it.
        if !provider.quotaSource, provider.availability == "available",
           !["needs_consent", "needs_sign_in"].contains(provider.state ?? "") { return .noQuotaSource }
        switch provider.state {
        case "needs_consent": return .needsConsent
        case "needs_sign_in": return .needsSignIn
        case "error", "failed", "unavailable", "source_not_found": return .unavailable
        default: break
        }
        if provider.isStale || ["source_idle", "missing_recent", "failing"].contains(provider.availability) { return .stale }
        if !provider.quotaSource { return .noQuotaSource }
        return provider.windows.isEmpty && provider.creditsRemaining == nil ? .noReading : .ready
    }

    public var word: String {
        switch self {
        case .off: "Off"
        case .needsConsent: "Needs consent"
        case .needsSignIn: "Needs sign in"
        case .unavailable: "Unavailable"
        case .ready: "Ready"
        case .stale: "Stale"
        case .usedUp: "Used up"
        case .runsOut: "Runs out"
        case .noReading: "No reading"
        case .noQuotaSource: "No quota source"
        case .noPace: "No pace yet"
        case .reset: "Reset"
        case .holding: "Holding"
        case .paused: "Paused"
        case .comfortable: "Comfortable"
        case .notBurning: "Not burning"
        case .resetsFirst: "Resets first"
        case .incident: "Incident"
        }
    }
}
