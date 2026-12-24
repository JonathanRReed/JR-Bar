import AppKit
import ApplicationServices
import JRBarCore

/// A developer's one-off check of the switches on a real Mac, on one named
/// app only:
///
///     open -n -W JR-Bar.app --args --menu-bar-switch-trial <bundle id> [--press]
///
/// Started with `open`, so it has JR-Bar's own permissions and not the
/// terminal's. It uses the code the app uses, with its own folder for the
/// permission, the note and a backup of the list. It switches the app off,
/// looks, switches it back on and compares the list with the backup.
/// Nothing else of JR-Bar starts. If it is killed half way, running it
/// again first puts the app back.
@MainActor
final class MenuBarSwitchTrial {
    private let app: String
    private let press: Bool
    private let folder = FileManager.default.homeDirectoryForCurrentUser
        .appending(path: "Library/Logs/JR-Bar/switch-trial")
    private var lines: [String] = []

    init?(arguments: [String]) {
        guard let flag = arguments.firstIndex(of: "--menu-bar-switch-trial") else { return nil }
        app = arguments.indices.contains(flag + 1) ? arguments[flag + 1] : ""
        press = arguments.contains("--press")
    }

    func run() -> Never {
        NSApplication.shared.setActivationPolicy(.accessory)
        NSApplication.shared.finishLaunching()
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        // Quitting it early must not leave the app switched off.
        for number in [SIGINT, SIGTERM, SIGHUP] { signal(number, SIG_IGN) }
        attempt()
        let text = lines.joined(separator: "\n")
        try? Data((text + "\n").utf8).write(to: folder.appending(path: "result.log"), options: .atomic)
        let alert = NSAlert()
        alert.messageText = "Menu bar switch trial"
        alert.informativeText = text
        WindowPresenter.automatic.perform { NSApp.activate() }
        _ = WindowPresenter.automatic.runModal(alert)
        exit(0)
    }

    private func attempt() {
        let file = MenuBarSwitchFile(bookmark: folder.appending(path: "grant.bookmark"))
        let engine = MenuBarSwitches(store: file, records: MenuBarSwitchRecordFile(url: folder.appending(path: "record.json")))
        say("app \(app), macOS \(ProcessInfo.processInfo.operatingSystemVersionString)")
        say("first read: \(words(file.read()))")
        if case .noAccess = file.read() {
            say("Open panel allowed: \(file.askForAccess())")
            say("read after the panel: \(words(file.read()))")
        }
        if engine.hasRecord { say("put back after an earlier run: \(engine.restoreAll().off.isEmpty)") }
        guard case .list(let backup) = file.read(), let before = try? MenuBarSwitchList(backup) else { return }
        guard let entry = before.entries[app], entry.changeable, entry.allowed else {
            return say("stopped: no switch for this app that is on and may be changed. Nothing was written.")
        }
        do { try backup.write(to: folder.appending(path: "backup.plist"), options: .atomic) } catch {
            return say("stopped: the backup could not be saved. Nothing was written.")
        }
        look("before")
        let off = engine.sync(wanted: [app])
        say("switched off: \(off.off == [app]), problem: \(off.problem.map { "\($0)" } ?? "none")")
        wait(2)
        look("while off")
        if press, let item = items().first {
            let opened = MenuBarAX.press(item)
            say("pressed while off: \(opened). Did its menu open?")
            wait(4)
        }
        for _ in 0..<3 where !engine.restoreAll().off.isEmpty { wait(1) }
        wait(2)
        look("after")
        guard case .list(let data) = file.read(), let after = try? MenuBarSwitchList(data) else {
            return say("the list could not be read at the end. Check \(app) in System Settings > Menu Bar.")
        }
        say("back on: \(after.entries[app]?.allowed == true), list same as the backup: \(after == before)")
    }

    /// Whether MenuBarAgent has a place for the app, and what the app itself
    /// still offers for the hidden items list.
    private func look(_ when: String) {
        let own = items().map { "\(Int($0.bounds.minX)),\(Int($0.bounds.minY)) \(Int($0.bounds.width)) wide" }
        say("\(when): place on the bar \(hasPlace()), items the app lists \(own)")
    }

    private func items() -> [MenuBarItem] {
        guard let running = NSRunningApplication.runningApplications(withBundleIdentifier: app).first else { return [] }
        let target = MenuBarAX.Target(pid: running.processIdentifier, name: running.localizedName ?? app,
                                      bundleID: app, timeout: MenuBarAX.messagingTimeout)
        return MenuBarAX.scan(targets: [target], rows: MenuBarItemLister.menuBarRows()).items
    }

    private func hasPlace() -> Bool {
        guard let pid = NSRunningApplication.runningApplications(withBundleIdentifier: app).first?.processIdentifier,
              let agent = NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.MenuBarAgent").first
        else { return false }
        func holds(_ element: AXUIElement, _ depth: Int) -> Bool {
            var owner: pid_t = 0
            AXUIElementGetPid(element, &owner)
            if owner == pid { return true }
            var children: CFTypeRef?
            guard depth < 6, AXUIElementCopyAttributeValue(element, kAXChildrenAttribute as CFString, &children) == .success
            else { return false }
            return (children as? [AXUIElement] ?? []).contains { holds($0, depth + 1) }
        }
        return holds(AXUIElementCreateApplication(agent.processIdentifier), 0)
    }

    private func words(_ reading: MenuBarSwitchReading) -> String {
        guard case .list(let data) = reading else { return "\(reading)" }
        guard let list = try? MenuBarSwitchList(data) else { return "a format JR-Bar does not know" }
        return "\(list.entries.count) apps"
    }

    private func wait(_ seconds: TimeInterval) { RunLoop.main.run(until: Date().addingTimeInterval(seconds)) }

    private func say(_ line: String) {
        lines.append(line)
        print(line)
    }
}
