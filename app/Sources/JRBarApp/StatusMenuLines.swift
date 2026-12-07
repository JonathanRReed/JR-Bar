import Foundation
import JRBarCore
import JRBarUI

struct StatusMarkState: Equatable {
    struct Quota: Equatable {
        var provider: String
        var used: Double
        var estimated = false
        var remaining: String?
        var alerts = false

        var percent: String { StatusMarkWords.quota(provider: provider, used: used, estimated: estimated) }
        var spokenPercent: String { percent }
        var spokenStatus: String {
            guard let remaining else { return spokenPercent }
            return "\(spokenPercent), \(remaining)"
        }
    }

    var working = 0
    var asks = 0
    var failed = 0
    var quota: Quota?

    private var attention: (text: String, cap: StatusIconSpec.MarkCap)? {
        if asks > 0 {
            let text = StatusMarkWords.asks(asks)
            return (text, .attention)
        }
        if failed > 0 {
            return (StatusMarkWords.failed(failed), .failure)
        }
        if let quota, quota.alerts {
            if let remaining = quota.remaining {
                return ("\(quota.provider) \(remaining)", .attention)
            }
            return (quota.percent, .attention)
        }
        return nil
    }

    private var spokenSummary: String {
        var parts = ["\(working) \(working == 1 ? "agent" : "agents") working"]
        if asks > 0 { parts.append(StatusMarkWords.asks(asks)) }
        if failed > 0 { parts.append("\(failed) \(failed == 1 ? "session" : "sessions") failed") }
        if let quota, quota.alerts { parts.append(quota.spokenStatus) }
        return parts.joined(separator: ", ") + "."
    }

    func face(for style: StatusIconStyle) -> (label: String?, description: String, cap: StatusIconSpec.MarkCap) {
        let notice = attention
        if style == .markNumbers {
            var parts = [StatusMarkWords.working(working), StatusMarkWords.asks(asks)]
            if failed > 0 { parts.append(StatusMarkWords.failed(failed)) }
            let description = (parts + [quota?.spokenStatus].compactMap { $0 }).joined(separator: ", ") + "."
            if let quota { parts.append(quota.percent) }
            return (parts.joined(separator: " · "), description, notice?.cap ?? .neutral)
        }
        if let notice { return (notice.text, spokenSummary, notice.cap) }
        return (nil, spokenSummary, .neutral)
    }
}

/// The status item's menu lines in plain words: how the background service is, what
/// the lights are playing, and one line per provider shown in the menu bar.
/// Raw socket reasons and the daemon's `why` codes stay in the log.
enum StatusMenuLines {
    /// "Monitor · Connected", "Monitor · Reconnecting…", "Monitor · Not
    /// connected. The background service is not running.", or the supervisor's own
    /// sentence while it restarts or has given up.
    static func monitor(_ connection: CoreModel.Connection, hasState: Bool,
                        supervisor: CoreSupervisor.State? = nil, startup: CoreModel.SupervisedStartup? = nil) -> String {
        switch supervisor {
        case .crashed(let failures)?: return MonitorWords.crashed(failures: failures)
        case .backingOff(let failures, let delay)?: return MonitorWords.restarting(failures: failures, delay: delay)
        default: break
        }
        let status = MonitorWords.connection(connection, hasState: hasState, supervisor: supervisor, startup: startup)
        if status == MonitorWords.starting || status == MonitorWords.startingSlowly { return status }
        if case .disconnected(let reason) = connection {
            return MonitorWords.reason(reason) == MonitorWords.notRunning
                ? "JR-Bar's background service stopped" : MonitorWords.unavailable
        }
        if case .connecting = connection { return status }
        return "Background service · \(status)"
    }

    /// What the lights play: the background service's explanation while it is live
    /// ("Amber pulse: Claude is waiting on you"), the app's own fallback
    /// while it is not, then why the band holds still or what it follows.
    static func lights(live: Bool, explanation: LightExplanation?, offline: ScreenBarSourceLine.OfflineFeed?,
                       refused: Bool, notes: [String] = []) -> String {
        var parts: [String] = []
        if live {
            parts.append(explanation?.headline ?? "Playing the background service's program")
        } else {
            let playing = (offline ?? .strip).playing
            parts.append(playing.prefix(1).uppercased() + playing.dropFirst())
        }
        if refused { parts.append("refused a program, holding the last safe one") }
        parts.append(contentsOf: notes)
        return "Lights · " + parts.joined(separator: " · ")
    }

    /// The menu's first lights line, before anything has been played.
    static let lightsStarting = "Lights · Waiting for a light program"

    @MainActor
    static func tightestQuota(_ usage: [CoreProviderUsage], core: CoreModel,
                              threshold: Double, now: Date) -> StatusMarkState.Quota? {
        let timestamp = now.timeIntervalSince1970
        let current = usage.flatMap { provider -> [(CoreProviderUsage, CoreUsageWindow, Double)] in
            guard provider.quotaSource, !provider.isStale, !provider.isSignedOut, !provider.usageIsOff else { return [] }
            return provider.windows.compactMap { window in
                guard window.bindable, !window.detail, !window.elapsed,
                      let used = window.usedPct, used.isFinite,
                      window.resetsAt.map({ $0 > timestamp }) ?? true else { return nil }
                return (provider, window, used)
            }
        }
        guard let (provider, window, used) = current.max(by: { $0.2 < $1.2 }) else { return nil }
        let alerts = used >= threshold
        var remaining: String?
        if alerts {
            let forecast = UsageCenterStore.forecast(for: provider, window: window, core: core, now: now)
            if case .runsOut(let until) = forecast.verdict,
               let reset = window.resetsAt, until > timestamp, until < reset {
                remaining = UsageTime.runOutForms(at: until, now: timestamp).last
            }
        }
        return StatusMarkState.Quota(provider: ProviderPalette.displayName(for: provider.id), used: used,
                                     estimated: provider.isDerived, remaining: remaining, alerts: alerts)
    }

    /// One line per provider, for the providers the menu bar meters:
    /// "Claude 5h 42% used · resets 1:17 PM". A reading the background service no
    /// longer vouches for says Stale; a window past its reset says so.
    static func usage(_ providers: [CoreProviderUsage], live: Bool, now: Double,
                      locale: Locale = .autoupdatingCurrent, timeZone: TimeZone = .current) -> [String] {
        providers.compactMap { provider in
            let name = provider.instanceLabel ?? ProviderPalette.displayName(for: provider.id)
            if let kind = provider.actionKind, ["sign_in", "manage", "resign_in"].contains(kind),
               let action = provider.action {
                return "\(name) · \(action)"
            }
            guard let window = provider.headlineWindow else { return nil }
            let lead = "\(name) \(window.placementLabel)"
            let stale = !live || provider.isStale
            let tail = stale ? " · \(UsageStatus.stale.word)" : ""
            if let resets = window.resetsAt, resets <= now {
                return "\(lead) · reset, waiting for a new reading"
            }
            guard let used = window.usedPct else {
                let age = provider.readingAt.map { now - $0 } ?? provider.lastGoodAgeSeconds
                return "\(lead) · \(UsageNumber.missingReading(age: age))"
            }
            var line = "\(lead) \(UsageNumber.used(used))"
            if let resets = window.resetsAt {
                line += " · " + UsageTime.resetLine(resets, now: now, locale: locale, timeZone: timeZone)
            }
            return line + tail
        }
    }
}
