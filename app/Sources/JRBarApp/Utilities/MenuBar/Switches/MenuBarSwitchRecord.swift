import Foundation
import JRBarCore

/// Which apps JR-Bar switched off, so it can switch exactly those back on.
/// Saved before every write to macOS's list, so a crash between the two
/// leaves a note that says what was about to happen.
struct MenuBarSwitchRecord: Codable, Equatable {
    enum State: String, Codable {
        /// About to be switched off; the write may not have happened.
        case switchingOff
        case off
        /// About to be switched back on; the write may not have happened.
        case switchingOn
        /// Switched off by us, and macOS has dropped its entry since.
        case gone
    }

    var version = 1
    var apps: [String: State] = [:]
}

@MainActor
protocol MenuBarSwitchRecording: AnyObject {
    /// An empty record when there is none; throws when there is one that
    /// cannot be read.
    func load() throws -> MenuBarSwitchRecord
    /// True once the record is on disk.
    func save(_ record: MenuBarSwitchRecord) -> Bool
}

/// The record beside `app-state.json`, on its own because that file is
/// written late and this one must land before the switch does.
@MainActor
final class MenuBarSwitchRecordFile: MenuBarSwitchRecording {
    private struct UnknownVersion: Error {}
    let url: URL

    init(url: URL = MenuBarSwitchRecordFile.defaultURL) { self.url = url }

    nonisolated static var defaultURL: URL {
        AppStateFile.defaultURL().deletingLastPathComponent().appending(path: "menubar-switches.json")
    }

    func load() throws -> MenuBarSwitchRecord {
        guard FileManager.default.fileExists(atPath: url.path) else { return MenuBarSwitchRecord() }
        let record = try JSONDecoder().decode(MenuBarSwitchRecord.self, from: Data(contentsOf: url))
        guard record.version == 1 else { throw UnknownVersion() }
        return record
    }

    func save(_ record: MenuBarSwitchRecord) -> Bool {
        do {
            if record.apps.isEmpty {
                if FileManager.default.fileExists(atPath: url.path) { try FileManager.default.removeItem(at: url) }
                return true
            }
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
            try JSONEncoder().encode(record).write(to: url, options: .atomic)
            // On the disk, not only in its cache, before macOS's list changes.
            let handle = try FileHandle(forUpdating: url)
            defer { try? handle.close() }
            try handle.synchronize()
            return true
        } catch {
            return false
        }
    }
}
