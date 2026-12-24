import Foundation

/// What to change, worked out from macOS's list, our record and the apps
/// the person wants hidden. Pure, so a test covers every case.
struct MenuBarSwitchPlan: Equatable {
    /// Why an app the person picked is not hidden.
    enum Obstacle: Equatable {
        /// macOS lists it nowhere yet, or under several apps at once.
        case noSwitch
        /// The person switched it off themselves: not ours to touch.
        case alreadyOff
        /// Its switch also covers an icon of Apple's or ours.
        case shared
    }

    /// App to its new switch position.
    var flips: [String: Bool] = [:]
    /// The record to save before writing, and the one that is true after.
    var before = MenuBarSwitchRecord()
    var after = MenuBarSwitchRecord()
    /// Apps we had switched off that the person switched back on.
    var chosenOn: Set<String> = []
    /// Apps macOS switched back on by itself, switched off once more.
    var reapplied: Set<String> = []
    var obstacles: [String: Obstacle] = [:]

    /// - Parameters:
    ///   - personMayHaveFlipped: System Settings was open, or JR-Bar was not
    ///     running, so a switch that came back on is the person's choice.
    ///   - alreadyReapplied: apps switched off a second time already in this
    ///     run. A switch that keeps coming back on is left on.
    init(list: MenuBarSwitchList, record: MenuBarSwitchRecord, wanted: Set<String>,
         personMayHaveFlipped: Bool, alreadyReapplied: Set<String> = []) {
        before = record
        after = record
        for (app, state) in record.apps {
            guard let entry = list.entries[app] else {
                note(app, .gone)
                if wanted.contains(app) { obstacles[app] = .noSwitch }
                continue
            }
            guard entry.changeable else {
                if wanted.contains(app) { obstacles[app] = .shared }
                continue
            }
            switch (entry.allowed, wanted.contains(app)) {
            case (false, true):
                note(app, .off)
            case (false, false):
                flip(app, on: true)
            case (true, let hide):
                // Only an app whose switch we saw off can have been switched
                // back on. The other states mean our own write never landed
                // or macOS made the entry again.
                if state == .off, personMayHaveFlipped || alreadyReapplied.contains(app) {
                    chosenOn.insert(app)
                    note(app, nil)
                } else if hide {
                    if state == .off { reapplied.insert(app) }
                    flip(app, on: false)
                } else {
                    note(app, nil)
                }
            }
        }
        for app in wanted where record.apps[app] == nil {
            guard let entry = list.entries[app] else { obstacles[app] = .noSwitch; continue }
            if !entry.changeable {
                obstacles[app] = .shared
            } else if !entry.allowed {
                obstacles[app] = .alreadyOff
            } else {
                flip(app, on: false)
            }
        }
    }

    private mutating func flip(_ app: String, on: Bool) {
        flips[app] = on
        before.apps[app] = on ? .switchingOn : .switchingOff
        after.apps[app] = on ? nil : .off
    }

    private mutating func note(_ app: String, _ state: MenuBarSwitchRecord.State?) {
        before.apps[app] = state
        after.apps[app] = state
    }
}
