import Foundation

/// What a usage window is heading for, and the one line that says so.
public struct UsageForecast: Hashable, Sendable {
    public enum Verdict: Hashable, Sendable {
        /// Nothing left; the window has to reset first.
        case exhausted
        /// The pace reaches 100 % before the reset.
        case runsOut(exhaustsAt: Double)
        /// The reset comes first (or nothing is burning).
        case comfortable
        /// Too little information for a pace.
        case unknown
        /// The daemon measured the window and refused the pace, with the
        /// reason (`insufficient_samples`, `reset_boundary`, `stale_samples`,
        /// `clock_regressed`, ...).
        case guarded(reason: String)
        /// The window exists and the provider stated no number at all, so
        /// there is nothing to have a pace about. Distinct from `unknown`,
        /// which is a known percentage with too few samples.
        case unmeasured
    }

    public enum Source: String, Hashable, Sendable {
        case daemon, none
    }

    public var runOutStyle: UsageRunOutStyle = .timeLeft
    public var window: String
    /// Nil when the provider stated no number for this window.
    public var usedPct: Double?
    public var resetsAt: Double?
    public var verdict: Verdict
    /// Percent of the window burned per hour, when known.
    public var ratePctPerHour: Double?
    public var source: Source
    /// The daemon's own word (`ahead`, `on`, `under`, `exhausted`,
    /// `guarded`), passed through.
    public var pace: String?
    /// The daemon's reason a pace was refused, when `pace == "guarded"`.
    public var guardReason: String?
    /// The daemon's `holding`: the pace would run the window out, but no
    /// agent of this provider is working here, so it holds where it is
    /// until one starts.
    public var heldIdle = false
    /// How many of this provider's agents are working here, as the daemon
    /// counted them; nil when nobody counted (a hub account).
    public var workingAgents: Int?

    public init(window: String, usedPct: Double?, resetsAt: Double?, verdict: Verdict, ratePctPerHour: Double?, source: Source, pace: String? = nil, guardReason: String? = nil) {
        self.window = window
        self.usedPct = usedPct
        self.resetsAt = resetsAt
        self.verdict = verdict
        self.ratePctPerHour = ratePctPerHour
        self.source = source
        self.pace = pace
        self.guardReason = guardReason
    }

    /// How much of the window is left — nil when nobody measured it. A
    /// window with no reading has no "left", and 100 would be a promise.
    public var remainingPct: Double? { usedPct.map { max(0, min(100, 100 - $0)) } }

    public var isCritical: Bool {
        switch verdict {
        case .exhausted, .runsOut: return true
        default: return false
        }
    }

    /// A forecast in used percentages and the chosen time style.
    public func headline(now: Date, timeZone: TimeZone = .current, locale: Locale = .autoupdatingCurrent) -> String {
        guard let remainingPct else {
            // Nothing was measured: say so, and say the one thing that IS
            // known -- when the window turns over.
            if let resetsAt {
                return "\(UsageStatus.noReading.word) for the \(window) window · \(Self.resetPhrase(resetsAt, now: now, timeZone: timeZone))"
            }
            return "\(UsageStatus.noReading.word) for the \(window) window"
        }
        let used = UsageNumber.percent(100 - remainingPct)
        switch verdict {
        case .exhausted:
            if let resetsAt {
                return "\(UsageStatus.usedUp.word): the \(window) window \(Self.resetPhrase(resetsAt, now: now, timeZone: timeZone))"
            }
            return "\(UsageStatus.usedUp.word): the \(window) window is exhausted"
        case .runsOut(let at):
            guard at > now.timeIntervalSince1970 else { return "Forecast passed: waiting for a new reading for the \(window) window" }
            let when = UsageTime.runsOut(at: at, now: now.timeIntervalSince1970,
                                        locale: locale, timeZone: timeZone, style: runOutStyle)
            return "\(when) at this pace for the \(window) window"
        case .comfortable:
            if heldIdle {
                return "Holding at \(used) used: no agent is working on it here"
            }
            if let rate = ratePctPerHour, rate <= UsageForecaster.idleRate {
                return "Comfortable: \(used) used, nothing burning right now"
            }
            if resetsAt != nil {
                return "Comfortable: \(used) used, resets before you'd hit it"
            }
            return "Comfortable: \(used) used at this pace"
        case .unknown:
            return "\(used) used · no pace yet"
        case .guarded(let reason):
            return "\(used) used · \(Self.guardText(reason))"
        case .unmeasured:
            // Unreachable: a window with no reading has no `remainingPct`.
            return "\(UsageStatus.noReading.word) for the \(window) window"
        }
    }

    /// The human reading of a daemon guard reason — one short clause that
    /// names why the pace is paused, never a fabricated prediction.
    public static func guardText(_ reason: String) -> String {
        switch reason {
        case "insufficient_samples": return "pace needs more readings"
        case "insufficient_span": return "pace needs about 30 min of readings"
        case "reset_boundary": return "window just reset; pace resumes as readings arrive"
        case "stale_samples": return "readings stopped; pace paused"
        case "clock_regressed": return "clock moved backwards; pace paused"
        case "window_elapsed": return "window reset; waiting for a new reading"
        case "monitor_offline": return "\(MonitorWords.sentence) Pace paused"
        default: return "no pace yet"
        }
    }

    /// "~2.4 %/h" for the card's pace column.
    public var rateText: String? {
        switch verdict {
        case .comfortable, .runsOut: break
        default: return nil
        }
        guard let rate = ratePctPerHour, rate.isFinite, rate > UsageForecaster.idleRate else { return nil }
        return UsageNumber.rate(rate)
    }

    /// The time of day in the reader's own clock: "10:47 PM" on a
    /// 12-hour Mac, "22:47" on a 24-hour one, as the menu bar says it.
    public static func clock(_ epoch: Double, timeZone: TimeZone = .current,
                             locale: Locale = .autoupdatingCurrent) -> String {
        UsageTime.clock(epoch, locale: locale, timeZone: timeZone)
    }

    /// "resets in 1h 12m", or "reset — waiting for a new reading" once the
    /// time has gone by: the figure beside it is the old window's until the
    /// next reading lands, and "resets now" would promise one.
    static func resetPhrase(_ epoch: Double, now: Date, timeZone: TimeZone = .current) -> String {
        let line = UsageTime.resetLine(epoch, now: now.timeIntervalSince1970, timeZone: timeZone)
        if epoch <= now.timeIntervalSince1970 { return line.prefix(1).lowercased() + line.dropFirst() }
        return line.prefix(1).lowercased() + line.dropFirst()
    }

    /// "in 1h 12m", "in 4m", "now", "2 d ago" is never needed: resets are ahead.
    public static func relative(to epoch: Double, now: Date) -> String {
        UsageTime.relative(to: epoch, now: now)
    }
}

/// The daemon's `forecast` as the verdict the surfaces show. The daemon
/// works out the pace and the date; nothing here fits a line of its own.
public enum UsageForecaster {
    /// Below this many percent per hour nothing is burning.
    public static let idleRate: Double = 0.05

    public static func forecast(window: CoreUsageWindow, daemon: CoreUsageForecast?, now: Double) -> UsageForecast {
        let resetsAt = window.resetsAt.flatMap { $0.isFinite ? $0 : nil }
        // The window exists and nobody said how full it is. There is no
        // pace to compute and no comfort to promise: reading nil as 0 is
        // what made an unmeasured window say "plenty left".
        guard let used = window.usedPct, used.isFinite, used >= 0, now.isFinite else {
            return UsageForecast(window: window.name, usedPct: nil, resetsAt: resetsAt, verdict: .unmeasured,
                                 ratePctPerHour: nil, source: .none, pace: daemon?.pace)
        }
        if let resetsAt, resetsAt <= now {
            return UsageForecast(window: window.name, usedPct: used, resetsAt: resetsAt,
                                 verdict: .guarded(reason: "window_elapsed"), ratePctPerHour: nil,
                                 source: .none, pace: "guarded", guardReason: "window_elapsed")
        }
        var forecast = UsageForecast(window: window.name, usedPct: used, resetsAt: resetsAt, verdict: .unknown,
                                     ratePctPerHour: nil, source: daemon == nil ? .none : .daemon,
                                     pace: daemon?.pace, guardReason: daemon?.reason)
        forecast.workingAgents = daemon?.working
        if used >= 99.95 || daemon?.pace == "exhausted" {
            forecast.verdict = .exhausted
            return forecast
        }
        guard let daemon else { return forecast }
        forecast.ratePctPerHour = daemon.ratePctPerHour
        if daemon.pace == "guarded" {
            forecast.verdict = .guarded(reason: daemon.reason ?? "unknown")
        } else if let exhaustsAt = daemon.exhaustsAt {
            let hours = (exhaustsAt - now) / 3600
            guard hours.isFinite, hours > 0, window.resetsAt == nil || resetsAt != nil else {
                forecast.ratePctPerHour = nil
                return forecast
            }
            forecast.verdict = .runsOut(exhaustsAt: exhaustsAt)
            forecast.ratePctPerHour = (100 - used) / hours
        } else if let pace = daemon.pace, ["under", "on", "holding"].contains(pace) {
            // No date: the reset comes first, nothing is burning, or no
            // agent here is spending it.
            forecast.verdict = .comfortable
            forecast.heldIdle = pace == "holding"
        }
        // `ahead` or `exhausted` with no date is a protocol anomaly: an
        // honest unknown, never a date made up here.
        return forecast
    }
}

// MARK: - Where the window lands, in words

extension UsageForecast {
    /// Where the window will stand when it resets if the current rate
    /// holds, in percent — past 100 when it would run out first. Nil
    /// without a reading, a rate, or a reset ahead; a window already used
    /// up stands where it is. The Usage Center's rings draw it as a ghost
    /// arc ahead of the used one.
    public func projectedAtReset(now: Double) -> Double? {
        guard let used = usedPct, let resetsAt, resetsAt > now else { return nil }
        if verdict == .exhausted { return used }
        if heldIdle { return used }
        switch verdict {
        case .comfortable, .runsOut: break
        default: return nil
        }
        guard let rate = ratePctPerHour, rate.isFinite, rate > UsageForecaster.idleRate else { return nil }
        return used + rate * (resetsAt - now) / 3600
    }

    /// The verdict as one or two words for a chip: "Used up", "Runs out
    /// 16:42", "Resets first", "Holding", "No pace yet", "Paused", "No
    /// reading" — the same facts `headline` spells out.
    public var status: UsageStatus {
        switch verdict {
        case .exhausted: .usedUp
        case .runsOut: .runsOut
        case .comfortable:
            if heldIdle { .holding }
            else if let rate = ratePctPerHour, rate <= UsageForecaster.idleRate { .notBurning }
            else { resetsAt != nil ? .resetsFirst : .comfortable }
        case .unknown: .noPace
        case .guarded(let reason):
            ["insufficient_samples", "insufficient_span"].contains(reason) ? .noPace : .paused
        case .unmeasured: .noReading
        }
    }

    public func verdictWord(timeZone: TimeZone = .current, now: Date = Date(),
                            locale: Locale = .autoupdatingCurrent) -> String {
        if case .runsOut(let at) = verdict {
            return UsageTime.runsOut(at: at, now: now.timeIntervalSince1970,
                                    locale: locale, timeZone: timeZone, style: runOutStyle)
        }
        return status.word
    }
}

/// Whether the window has room for another agent, from the daemon's count
/// of this Mac's working agents of the provider.
public enum SessionAwarePace {
    /// Would one more agent, burning what each working one burns now, run
    /// the window out before it resets? Nil when there is nothing to
    /// divide (no agent working, no rate, no reset, no reading).
    public static func roomForOneMore(_ forecast: UsageForecast, now: Double) -> Bool? {
        switch forecast.verdict {
        case .comfortable, .runsOut: break
        default: return nil
        }
        guard let working = forecast.workingAgents, working > 0,
              let used = forecast.usedPct, used < 99.95,
              let rate = forecast.ratePctPerHour, rate.isFinite, rate > UsageForecaster.idleRate,
              let resetsAt = forecast.resetsAt, resetsAt > now else { return nil }
        let withOneMore = rate / Double(working) * Double(working + 1)
        let exhaustsAt = now + (100 - used) / withOneMore * 3600
        return exhaustsAt >= resetsAt
    }

    /// "room for one more" / "one more would run it out" — for a tooltip
    /// or the Usage Center's source line.
    public static func roomText(_ forecast: UsageForecast, now: Double) -> String? {
        switch roomForOneMore(forecast, now: now) {
        case true?: return "Room for one more agent"
        case false?: return "One more agent would run it out before the reset"
        case nil: return nil
        }
    }
}
