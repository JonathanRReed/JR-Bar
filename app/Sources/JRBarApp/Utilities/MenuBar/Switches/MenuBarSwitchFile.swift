import AppKit
import JRBarCore

/// macOS's own copy of the list, in Control Center's group container.
///
/// macOS keeps that container from other apps. The person allows this one
/// file in an Open panel, and a security-scoped bookmark keeps the
/// permission for the next launch. Nothing else in the container is read.
///
/// Values go through CoreFoundation's container calls. On macOS 27.4 beta
/// (26D5036g) MenuBarAgent followed a change made that way within 0.2 s and
/// ignored the same change made with the public calls (measured
/// 2026-12-23). The calls are private, so each is looked up by name, and a
/// macOS without one reads as `unsupported`.
@MainActor
final class MenuBarSwitchFile: MenuBarSwitchStoring {
    static let domain = "group.com.apple.controlcenter"
    static let key = "trackedApplications"
    static var container: URL {
        FileManager.default.homeDirectoryForCurrentUser.appending(path: "Library/Group Containers/\(domain)")
    }
    static var file: URL { container.appending(path: "Library/Preferences/\(domain).plist") }

    private typealias Copy = @convention(c) (CFString, CFString, CFString, CFString, CFString)
        -> Unmanaged<CFPropertyList>?
    private typealias Put = @convention(c) (CFString, CFPropertyList?, CFString, CFString, CFString, CFString) -> Void
    private typealias Synchronize = @convention(c) (CFString, CFString, CFString, CFString) -> Bool
    private struct Calls { var copy: Copy, put: Put, synchronize: Synchronize }

    private static let calls: Calls? = {
        guard let cf = dlopen("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation", RTLD_NOW),
              let copy = dlsym(cf, "_CFPreferencesCopyValueWithContainer"),
              let put = dlsym(cf, "_CFPreferencesSetValueWithContainer"),
              let synchronize = dlsym(cf, "_CFPreferencesSynchronizeWithContainer") else { return nil }
        return Calls(copy: unsafeBitCast(copy, to: Copy.self), put: unsafeBitCast(put, to: Put.self),
                     synchronize: unsafeBitCast(synchronize, to: Synchronize.self))
    }()

    private let bookmark: URL
    /// The file under the person's permission, held for as long as we run.
    private var allowed: URL?

    init(bookmark: URL = AppStateFile.defaultURL().deletingLastPathComponent()
        .appending(path: "menubar-switches.bookmark")) {
        self.bookmark = bookmark
    }

    // MARK: Reading and writing

    func read() -> MenuBarSwitchReading {
        guard let calls = Self.calls else { return .unsupported }
        renewAccess()
        guard synchronize(calls) else { return .noAccess }
        if let value = calls.copy(Self.key as CFString, Self.domain as CFString, kCFPreferencesCurrentUser,
                                  kCFPreferencesAnyHost, Self.container.path as CFString)?.takeRetainedValue() {
            // Something other than data is a format we don't know: hand on
            // bytes that cannot decode, so it is reported as that.
            return .list(value as? Data ?? Data())
        }
        // Without access the domain reads as empty, the same as a list that
        // was never made. The file itself tells them apart.
        guard FileManager.default.fileExists(atPath: Self.file.path) else { return .noList }
        guard allowed != nil, let data = try? Data(contentsOf: Self.file),
              let root = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
        else { return .noAccess }
        return root[Self.key] == nil ? .noList : .noAccess
    }

    func write(_ data: Data) {
        guard let calls = Self.calls else { return }
        calls.put(Self.key as CFString, data as CFData, Self.domain as CFString, kCFPreferencesCurrentUser,
                  kCFPreferencesAnyHost, Self.container.path as CFString)
        _ = synchronize(calls)
    }

    private func synchronize(_ calls: Calls) -> Bool {
        calls.synchronize(Self.domain as CFString, kCFPreferencesCurrentUser, kCFPreferencesAnyHost,
                          Self.container.path as CFString)
    }

    // MARK: The person's permission

    private func renewAccess() {
        guard allowed == nil, let data = try? Data(contentsOf: bookmark) else { return }
        var stale = false
        guard let url = try? URL(resolvingBookmarkData: data, options: [.withSecurityScope, .withoutUI],
                                 bookmarkDataIsStale: &stale) else { return }
        // A saved bookmark is only ever good for this one file.
        guard Self.isTheList(url), url.startAccessingSecurityScopedResource() else { return }
        allowed = url
        if stale { keep(url) }
    }

    private func keep(_ url: URL) {
        guard let data = try? url.bookmarkData(options: .withSecurityScope) else { return }
        try? FileManager.default.createDirectory(at: bookmark.deletingLastPathComponent(),
                                                 withIntermediateDirectories: true)
        try? data.write(to: bookmark, options: .atomic)
    }

    static func isTheList(_ url: URL, _ list: URL = file) -> Bool {
        url.standardizedFileURL.path == list.standardizedFileURL.path
    }

    /// Asks the person for the list and keeps their permission. True once
    /// they allowed it.
    func askForAccess(to list: URL = MenuBarSwitchFile.file,
                      choose: @MainActor () -> URL? = MenuBarSwitchFile.askInOpenPanel) -> Bool {
        guard let url = choose(), Self.isTheList(url, list) else { return false }
        allowed?.stopAccessingSecurityScopedResource()
        _ = url.startAccessingSecurityScopedResource()
        allowed = url
        keep(url)
        return true
    }

    /// An Open panel that offers nothing but the list.
    static func askInOpenPanel() -> URL? {
        let panel = NSOpenPanel()
        let only = OnlyTheList()
        panel.delegate = only
        panel.directoryURL = Self.file.deletingLastPathComponent()
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.showsHiddenFiles = true
        panel.message = "Choose \(Self.file.lastPathComponent). It is macOS's list of menu bar switches, "
            + "and the only file JR-Bar will use here."
        panel.prompt = "Allow"
        WindowPresenter.automatic.perform { NSApp.activate() }
        return WindowPresenter.automatic.runModal(panel) == .OK ? panel.url : nil
    }

    private final class OnlyTheList: NSObject, NSOpenSavePanelDelegate {
        func panel(_ sender: Any, shouldEnable url: URL) -> Bool {
            MainActor.assumeIsolated { MenuBarSwitchFile.isTheList(url) }
        }
    }
}

/// Says when the list changes on disk. Whoever writes it replaces the
/// file, so the watch moves to the new one before it reports.
@MainActor
final class MenuBarSwitchWatch {
    private let path: String
    private let changed: @MainActor () -> Void
    private var source: DispatchSourceFileSystemObject?

    init(path: String, changed: @escaping @MainActor () -> Void) {
        self.path = path
        self.changed = changed
    }

    isolated deinit { stop() }

    /// Safe to call again: a watch that stands is kept.
    func start() {
        guard source == nil else { return }
        let descriptor = open(path, O_EVTONLY | O_CLOEXEC)
        guard descriptor >= 0 else { return }
        let source = DispatchSource.makeFileSystemObjectSource(
            fileDescriptor: descriptor, eventMask: [.write, .extend, .delete, .rename], queue: .main)
        source.setCancelHandler { close(descriptor) }
        source.setEventHandler { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.stop()
                self.start()
                self.changed()
            }
        }
        self.source = source
        source.resume()
    }

    func stop() {
        source?.cancel()
        source = nil
    }
}
