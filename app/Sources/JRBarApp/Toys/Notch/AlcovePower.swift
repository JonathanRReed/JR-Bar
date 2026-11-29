import AppKit
import IOKit.ps
import JRBarCore
import JRBarUI

/// The island, card and Screen Bar share a battery reading. While any
/// surface listens, updates arrive from the app's IOKit power notification.
@MainActor
final class AlcovePowerFeed {
    static let shared = AlcovePowerFeed()

    private(set) var latest: AlcovePowerState?
    typealias Watch = @MainActor (@escaping @MainActor (CFTypeRef?) -> Void) -> (@MainActor () -> Void)

    private let watch: Watch
    private let read: @MainActor (CFTypeRef?) -> AlcovePowerState
    private let snapshot: @MainActor () -> CFTypeRef?
    private var subscribers: [UUID: @MainActor (AlcovePowerState?, AlcovePowerState) -> Void] = [:]
    private var unwatch: (@MainActor () -> Void)?

    init(
        watch: @escaping Watch = { handler in
            let power = PowerConditions.shared
            let token = power.observePowerSource(handler)
            return { power.removePowerSourceObserver(token) }
        },
        read: @escaping @MainActor (CFTypeRef?) -> AlcovePowerState = { AlcovePowerMonitor.read($0) },
        snapshot: @escaping @MainActor () -> CFTypeRef? = { IOPSCopyPowerSourcesInfo()?.takeRetainedValue() }
    ) {
        self.watch = watch
        self.read = read
        self.snapshot = snapshot
    }

    var subscriberCount: Int { subscribers.count }
    var current: AlcovePowerState { latest ?? read(snapshot()) }

    /// The first reading is silent. A late subscriber can read that
    /// baseline without announcing a transition it did not witness.
    func subscribe(_ handler: @escaping @MainActor (AlcovePowerState?, AlcovePowerState) -> Void) -> UUID {
        let token = UUID()
        subscribers[token] = handler
        if unwatch == nil {
            unwatch = watch { [weak self] snapshot in self?.update(from: snapshot) }
            update(from: snapshot())
        }
        return token
    }

    func unsubscribe(_ token: UUID) {
        subscribers[token] = nil
        guard subscribers.isEmpty else { return }
        unwatch?()
        unwatch = nil
        latest = nil
    }

    private func update(from snapshot: CFTypeRef?) {
        let state = read(snapshot)
        guard state != latest else { return }
        let old = latest
        latest = state
        for handler in Array(subscribers.values) { handler(old, state) }
    }
}

/// Shares battery transitions with a surface for as long as it is visible.
@MainActor
final class AlcovePowerMonitor {
    /// (old, new) on a real change — old is never nil (the baseline
    /// stays silent) and the two never equal.
    var onTransition: (@MainActor (AlcovePowerState, AlcovePowerState) -> Void)?

    private let feed: AlcovePowerFeed
    private var token: UUID?

    var running: Bool { token != nil }

    init(feed: AlcovePowerFeed? = nil) {
        self.feed = feed ?? AlcovePowerFeed.shared
    }

    func start() {
        guard token == nil else { return }
        token = feed.subscribe { [weak self] old, new in
            // The baseline never speaks: a capsule for the state the
            // machine was already in isn't a transition.
            guard let old else { return }
            self?.onTransition?(old, new)
        }
    }

    func stop() {
        guard let token else { return }
        self.token = nil
        feed.unsubscribe(token)
    }

    var current: AlcovePowerState { feed.current }

    /// The connected charger's rating in watts
    /// (`IOPSCopyExternalPowerAdapterDetails`); nil with none, or when
    /// the adapter does not report one.
    static func adapterWatts() -> Int? {
        guard let details = IOPSCopyExternalPowerAdapterDetails()?.takeRetainedValue() as? [String: Any],
              let watts = details[kIOPSPowerAdapterWattsKey] as? Int, watts > 0 else { return nil }
        return watts
    }

    /// The internal battery's slice of `IOPSCopyPowerSourcesInfo` —
    /// `Type == "InternalBattery"`, AC vs battery from `Power Source
    /// State`, charge state from `Is Charging`, percent from `Current
    /// Capacity` (a 0–100 reading for internal batteries), full from
    /// `Is Charged` or 100% on AC. No battery → `hasBattery` false.
    static func read(_ snapshot: CFTypeRef? = IOPSCopyPowerSourcesInfo()?.takeRetainedValue()) -> AlcovePowerState {
        let empty = AlcovePowerState(hasBattery: false, onAC: false,
                                     charging: false, percent: nil, fullyCharged: false)
        guard let info = snapshot,
              let list = IOPSCopyPowerSourcesList(info)?.takeRetainedValue() as? [CFTypeRef] else {
            return empty
        }
        for source in list {
            guard let description = IOPSGetPowerSourceDescription(info, source)?
                .takeUnretainedValue() as? [String: Any],
                  (description[kIOPSTypeKey] as? String) == kIOPSInternalBatteryType else { continue }
            let onAC = (description[kIOPSPowerSourceStateKey] as? String) == kIOPSACPowerValue
            let charging = (description[kIOPSIsChargingKey] as? Bool) ?? false
            let percent = description[kIOPSCurrentCapacityKey] as? Int
            let charged = (description[kIOPSIsChargedKey] as? Bool) ?? false
            // The system's estimate: minutes to full while charging (-1
            // while it is still measuring), seconds to empty on battery
            // (negative for "unknown" and "unlimited").
            var minutes: Int?
            if charging {
                minutes = (description[kIOPSTimeToFullChargeKey] as? Int).flatMap { $0 > 0 ? $0 : nil }
            } else if !onAC {
                let seconds = IOPSGetTimeRemainingEstimate()
                minutes = seconds > 0 ? Int(seconds / 60) : nil
            }
            return AlcovePowerState(hasBattery: true, onAC: onAC, charging: charging,
                                    percent: percent,
                                    fullyCharged: charged || (onAC && (percent ?? 0) >= 100),
                                    minutesRemaining: minutes)
        }
        return empty
    }
}

extension AlcovePower {
    /// The card's battery line with the charger's rating when one is
    /// plugged in — "84% · Charging · full in 40m · 96 W adapter". On
    /// battery the line already says the time to empty ("~3h 10m
    /// left", the system's own estimate).
    static func batteryLine(_ state: AlcovePowerState, adapterWatts: Int?, working: Int,
                            heldAwake: Bool) -> String {
        guard state.onAC, let watts = adapterWatts, watts > 0 else {
            return batteryLine(state, working: working, heldAwake: heldAwake)
        }
        // The charger belongs with the charge, before the runs on it.
        var parts = [batteryLine(state, working: 0, heldAwake: false), "\(watts) W adapter"]
        if working > 0 { parts.append(working == 1 ? "1 agent working" : "\(working) agents working") }
        if heldAwake { parts.append("held awake") }
        return parts.joined(separator: " · ")
    }
}
