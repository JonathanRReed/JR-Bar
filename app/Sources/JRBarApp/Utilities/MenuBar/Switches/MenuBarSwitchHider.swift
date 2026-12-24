import Foundation
import JRBarCore
import Observation

/// The switch engine as the Menu Bar utility uses it: when to look at
/// macOS's list, which apps should be off, and what the card says.
///
/// It looks when a setting changes, when the list changes on disk, when an
/// app macOS had not listed launches, and when System Settings closes.
@MainActor
@Observable
final class MenuBarSwitchHider {
    @ObservationIgnored private let engine: MenuBarSwitches
    @ObservationIgnored private let askForAccess: @MainActor () -> Bool
    @ObservationIgnored private var watch: MenuBarSwitchWatch?
    /// The saved settings, and the write path for them.
    @ObservationIgnored var settings: @MainActor () -> MenuBarSwitchSettings = { .init() }
    @ObservationIgnored var update: @MainActor ((inout MenuBarSwitchSettings) -> Void) -> Void = { _ in }
    /// "Hide all" or "Show everything", while one stands.
    @ObservationIgnored var overlay: @MainActor () -> MenuBarOverlay.Kind? = { nil }
    @ObservationIgnored var runningApps: @MainActor () -> Set<String> = { RunningApps.shared.bundleIDs }
    /// The apps the older engines' saved list hides, for the first draft.
    @ObservationIgnored var olderChoices: @MainActor () -> Set<String> = { [] }
    /// Something on the bar or the card may have changed.
    @ObservationIgnored var changed: @MainActor () -> Void = {}

    /// The last look at the list. nil while nothing asks for one.
    private(set) var outcome: MenuBarSwitches.Outcome?
    /// Apps the person last switched back on in System Settings.
    private(set) var chosenOn: Set<String> = []
    /// The utility runs and JR-Bar is the menu bar manager.
    @ObservationIgnored private var active = false
    @ObservationIgnored private var finished = false

    nonisolated static let systemSettings = "com.apple.systempreferences"

    init(store: any MenuBarSwitchStoring, records: any MenuBarSwitchRecording, watchPath: String? = nil,
         askForAccess: @escaping @MainActor () -> Bool) {
        engine = MenuBarSwitches(store: store, records: records)
        self.askForAccess = askForAccess
        if let watchPath {
            watch = MenuBarSwitchWatch(path: watchPath) { [weak self] in
                self?.look()
                self?.changed()
            }
        }
    }

    /// The one the app uses, on macOS's real list. Nothing is read or
    /// asked for until the person turns the option on.
    static func live() -> MenuBarSwitchHider {
        let file = MenuBarSwitchFile()
        return MenuBarSwitchHider(store: file, records: MenuBarSwitchRecordFile(),
                                  watchPath: MenuBarSwitchFile.file.path) { file.askForAccess() }
    }

    /// The uninstaller's last step for the switches, after JR-Bar has quit:
    /// what a crash or a kill left off goes back on. It asks for nothing and
    /// touches nothing without a record. True when no app is left off.
    static func putBack(store: (any MenuBarSwitchStoring)? = nil,
                        records: (any MenuBarSwitchRecording)? = nil) -> Bool {
        let engine = MenuBarSwitches(store: store ?? MenuBarSwitchFile(), records: records ?? MenuBarSwitchRecordFile())
        guard engine.hasRecord else { return true }
        let outcome = engine.restoreAll()
        return outcome.problem == nil && outcome.off.isEmpty
    }

    // MARK: What stands

    /// The switches do the hiding, so the spacer folds away.
    var standing: Bool {
        guard active, !finished, settings().enabled, settings().confirmed, let outcome else { return false }
        return outcome.problem == nil || outcome.problem == .listKeepsChanging
    }

    /// Whether an app's icons are gone because of us.
    func hides(_ bundleID: String?) -> Bool {
        guard let bundleID, let outcome else { return false }
        return outcome.off.contains { $0 == bundleID || outcome.list?.entries[$0]?.covers(bundleID) == true }
    }

    /// Whether macOS has a switch for this app that JR-Bar may use.
    func canSwitch(_ bundleID: String?) -> Bool {
        bundleID.flatMap { outcome?.list?.entry(for: $0) }?.changeable == true
    }

    /// Whether macOS lists the app and lets its icons show.
    func isAllowed(_ bundleID: String?) -> Bool {
        bundleID.flatMap { outcome?.list?.entry(for: $0) }?.allowed == true
    }

    // MARK: When to look

    /// The utility started, stopped, or a setting changed.
    func apply(active: Bool) {
        self.active = active
        look()
    }

    func appsChanged(launched: Set<String>, quit: Set<String>) {
        if quit.contains(Self.systemSettings) {
            look(settingsOpen: true)
            changed()
        } else if standing, !launched.isEmpty,
                  overlay() == .hideEverything || outcome?.obstacles.values.contains(.noSwitch) == true {
            look()
            changed()
        }
    }

    /// Quit: everything back on, and nothing switched off again after.
    func finish() {
        guard !finished else { return }
        finished = true
        watch?.stop()
        if engine.hasRecord { outcome = engine.restoreAll() }
    }

    private func look(settingsOpen: Bool = false) {
        guard !finished else { return }
        let current = settings()
        let on = active && current.enabled
        // Off with nothing to put right: the list is not even read.
        guard on || engine.hasRecord else {
            watch?.stop()
            outcome = nil
            return
        }
        let open = settingsOpen || runningApps().contains(Self.systemSettings)
        let result = engine.sync(wanted: on && current.confirmed ? wanted(current) : [], settingsOpen: open)
        if outcome != result { outcome = result }
        if on, result.list != nil { watch?.start() } else { watch?.stop() }
        if on, current.apps == nil, let list = result.list {
            let draft = Set(olderChoices().compactMap { list.entry(for: $0) }
                .filter { $0.changeable && $0.allowed }.map(\.owner))
            update { $0.apps = draft.sorted() }
        }
        if !result.chosenOn.isEmpty {
            chosenOn.formUnion(result.chosenOn)
            update { $0.apps?.removeAll { result.chosenOn.contains($0) } }
        }
    }

    private func wanted(_ current: MenuBarSwitchSettings) -> Set<String> {
        let picked = Set(current.apps ?? [])
        switch overlay() {
        case .showEverything: return []
        case nil: return picked
        case .hideEverything:
            guard let list = outcome?.list ?? engine.list() else { return picked }
            let running = runningApps().compactMap { list.entry(for: $0) }
                .filter { $0.changeable && ($0.allowed || hides($0.owner)) }.map(\.owner)
            return picked.union(running).subtracting(chosenOn)
        }
    }

    // MARK: What the person does

    func setEnabled(_ on: Bool) {
        chosenOn = []
        update {
            $0.enabled = on
            // The list is shown again the next time it is turned on.
            $0.confirmed = false
        }
    }

    /// The person has read the list and wants those apps hidden.
    func confirm() { update { $0.confirmed = true } }

    /// Hide or show an app by the name macOS lists it under, or by an app
    /// its switch covers.
    func setHidden(_ hidden: Bool, app bundleID: String) {
        let owner = outcome?.list?.entry(for: bundleID)?.owner ?? bundleID
        chosenOn = []
        update {
            var apps = Set($0.apps ?? [])
            if hidden { apps.insert(owner) } else { apps.remove(owner) }
            $0.apps = apps.sorted()
        }
    }

    func allowAccess() {
        _ = askForAccess()
        tryAgain()
    }

    /// After an unreadable record, once the person has put the switches
    /// right in System Settings.
    func startAgain() {
        engine.forgetUnreadableRecord()
        tryAgain()
    }

    func tryAgain() {
        look()
        changed()
    }
}
