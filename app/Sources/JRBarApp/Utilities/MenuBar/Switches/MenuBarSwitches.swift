import Foundation

/// macOS's list, as the engine reads and writes it. The app uses
/// `MenuBarSwitchFile`; a test always hands in a fake.
@MainActor
protocol MenuBarSwitchStoring: AnyObject {
    func read() -> MenuBarSwitchReading
    /// Replaces the whole list. The engine reads back to see whether it took.
    func write(_ data: Data)
}

enum MenuBarSwitchReading: Equatable {
    case list(Data)
    /// macOS keeps the file from JR-Bar until the person allows it.
    case noAccess
    /// macOS has not made the list yet.
    case noList
    /// This macOS lacks the calls the feature needs.
    case unsupported
}

/// Hides apps' menu bar icons with macOS's own switches, the ones in System
/// Settings > Menu Bar, and always puts them back.
///
/// Every change goes the same way: read the list, work out a plan, save the
/// record, read the list again, write, and read back. Nothing is written
/// when the list cannot be read or understood, or the record cannot be
/// saved. It runs when something happens and keeps no timer.
@MainActor
final class MenuBarSwitches {
    enum Problem: Error, Equatable {
        case noAccess, noList, unsupported, unknownFormat
        /// The record is there and cannot be read: we no longer know which
        /// switches are ours, so none is touched.
        case recordUnreadable
        case recordNotSaved
        /// macOS or another app kept changing the list under us.
        case listKeepsChanging
    }

    struct Outcome: Equatable {
        var problem: Problem?
        /// The list as last read, for the card.
        var list: MenuBarSwitchList?
        /// Apps off right now because of us.
        var off: Set<String> = []
        /// Apps the person switched back on in System Settings. The caller
        /// drops them from the hidden set.
        var chosenOn: Set<String> = []
        var obstacles: [String: MenuBarSwitchPlan.Obstacle] = [:]
    }

    /// How often one change is tried when the list moves under it.
    static let attempts = 3

    private let store: any MenuBarSwitchStoring
    private let records: any MenuBarSwitchRecording
    private var reapplied: Set<String> = []
    /// Until the first good reading, JR-Bar was not watching, so a switch
    /// that is back on was the person's doing.
    private var watching = false

    init(store: any MenuBarSwitchStoring, records: any MenuBarSwitchRecording) {
        self.store = store
        self.records = records
    }

    /// Makes the switches match `wanted`: those apps off, and every other
    /// app JR-Bar switched off back on. `wanted: []` restores everything.
    func sync(wanted: Set<String>, settingsOpen: Bool = false) -> Outcome {
        guard var record = try? records.load() else { return Outcome(problem: .recordUnreadable) }
        var outcome = Outcome(off: Self.off(in: record))
        var wanted = wanted
        for _ in 0..<Self.attempts {
            let data: Data, list: MenuBarSwitchList
            switch Self.decode(store.read()) {
            case .success(let read): (data, list) = read
            case .failure(let problem):
                watching = false
                outcome.problem = problem
                return outcome
            }
            outcome.list = list
            let plan = MenuBarSwitchPlan(list: list, record: record, wanted: wanted,
                                         personMayHaveFlipped: settingsOpen || !watching,
                                         alreadyReapplied: reapplied)
            outcome.obstacles = plan.obstacles
            outcome.chosenOn.formUnion(plan.chosenOn)
            // Their choice holds for the rest of this change too.
            wanted.subtract(plan.chosenOn)

            guard !plan.flips.isEmpty else {
                watching = true
                if plan.after != record { _ = records.save(plan.after) }
                outcome.off = Self.off(in: plan.after)
                return outcome
            }
            // Switching back on needs no new note: the old one already says
            // these are ours. A full disk must not keep icons hidden.
            guard records.save(plan.before) || !plan.flips.values.contains(false) else {
                outcome.problem = .recordNotSaved
                return outcome
            }
            record = plan.before
            outcome.off = Self.off(in: record)
            // Someone else wrote since: plan again on what is there now.
            guard store.read() == .list(data), let changed = try? list.setting(plan.flips) else { continue }
            store.write(changed)
            guard case .list(let back) = store.read(), let landed = try? MenuBarSwitchList(back),
                  plan.flips.allSatisfy({ landed.entries[$0.key]?.allowed == $0.value }) else { continue }
            watching = true
            reapplied.formUnion(plan.reapplied)
            _ = records.save(plan.after)
            outcome.list = landed
            outcome.off = Self.off(in: plan.after)
            return outcome
        }
        outcome.problem = .listKeepsChanging
        return outcome
    }

    /// The list as it is now. Changes nothing.
    func list() -> MenuBarSwitchList? { try? Self.decode(store.read()).get().1 }

    /// Everything JR-Bar switched off, back on.
    func restoreAll() -> Outcome { sync(wanted: []) }

    /// Whether a record is waiting to be put right, from this run or a crash.
    var hasRecord: Bool { (try? records.load())?.apps.isEmpty != true }

    /// Starts over after an unreadable record, on the person's click.
    func forgetUnreadableRecord() {
        if (try? records.load()) == nil { _ = records.save(MenuBarSwitchRecord()) }
    }

    private static func decode(_ reading: MenuBarSwitchReading) -> Result<(Data, MenuBarSwitchList), Problem> {
        switch reading {
        case .noAccess: return .failure(.noAccess)
        case .noList: return .failure(.noList)
        case .unsupported: return .failure(.unsupported)
        case .list(let data):
            guard let list = try? MenuBarSwitchList(data) else { return .failure(.unknownFormat) }
            return .success((data, list))
        }
    }

    private static func off(in record: MenuBarSwitchRecord) -> Set<String> {
        Set(record.apps.filter { $0.value == .off || $0.value == .switchingOn }.keys)
    }
}
