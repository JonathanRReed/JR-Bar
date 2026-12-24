import Foundation
@testable import JRBarApp

/// macOS's list as a test keeps it. No test touches the real one.
@MainActor
final class FakeSwitchStore: MenuBarSwitchStoring {
    var reading: MenuBarSwitchReading
    private(set) var writes = 0
    private(set) var reads = 0
    /// Someone else's change, made just before the numbered read (from 1).
    var beforeRead: [Int: (FakeSwitchStore) -> Void] = [:]
    /// Someone else's change, made just after our write lands.
    var afterWrite: ((FakeSwitchStore) -> Void)?
    var ignoresWrites = false

    init(_ entries: [Any]) { reading = .list(SwitchFixture.data(entries)) }

    func read() -> MenuBarSwitchReading {
        reads += 1
        beforeRead.removeValue(forKey: reads)?(self)
        return reading
    }

    func write(_ data: Data) {
        writes += 1
        if !ignoresWrites { reading = .list(data) }
        afterWrite?(self)
    }

    var root: [Any] {
        guard case .list(let data) = reading else { return [] }
        return (try? PropertyListSerialization.propertyList(from: data, format: nil) as? [Any]) ?? []
    }

    /// The person or macOS moving a switch.
    func set(_ app: String, _ allowed: Bool) {
        reading = .list(SwitchFixture.data(SwitchFixture.setting(root, app, allowed)))
    }

    func remove(_ app: String) {
        var out = root
        if let index = SwitchFixture.index(of: app, in: out) { out.removeSubrange(index...index + 1) }
        reading = .list(SwitchFixture.data(out))
    }

    func add(_ entry: [Any]) { reading = .list(SwitchFixture.data(root + entry)) }

    func allowed(_ app: String) -> Bool? {
        guard let index = SwitchFixture.index(of: app, in: root) else { return nil }
        return (root[index + 1] as? [String: Any])?["isAllowed"] as? Bool
    }
}

@MainActor
final class FakeSwitchRecords: MenuBarSwitchRecording {
    struct Unreadable: Error {}
    var record = MenuBarSwitchRecord()
    var unreadable = false
    var savesFail = false
    var onSave: ((MenuBarSwitchRecord) -> Void)?

    func load() throws -> MenuBarSwitchRecord {
        if unreadable { throw Unreadable() }
        return record
    }

    func save(_ record: MenuBarSwitchRecord) -> Bool {
        guard !savesFail else { return false }
        unreadable = false
        self.record = record
        onSave?(record)
        return true
    }
}

enum SwitchFixture {
    static func app(_ id: String) -> [String: Any] { ["bundle": ["_0": id]] }
    static func program(_ path: String) -> [String: Any] { ["adhocBinary": ["_0": ["relative": "file://" + path]]] }

    /// One key and its entry, with extra values we do not know about.
    static func entry(_ id: String, allowed: Bool = true, places: [[String: Any]]? = nil) -> [Any] {
        [app(id), ["location": app(id), "menuItemLocations": places ?? [app(id)], "isAllowed": allowed,
                   "somethingNew": ["count": 3, "ratio": 0.5, "blob": Data([1, 2, 3])]] as [String: Any]]
    }

    /// Apple's, ours, two plain apps and one the person switched off.
    static var bar: [Any] {
        entry("com.apple.Passwords", places: [app("com.apple.Passwords.MenuBarExtra")])
            + entry("com.jonathanreed.jrbar") + entry("net.example.chat") + entry("net.example.clip")
            + entry("net.example.vpn", allowed: false)
    }

    static func data(_ root: [Any]) -> Data {
        // Every value above is a property list value.
        try! PropertyListSerialization.data(fromPropertyList: root, format: .binary, options: 0)
    }

    static func index(of id: String, in root: [Any]) -> Int? {
        stride(from: 0, to: root.count, by: 2).first {
            ((root[$0] as? [String: Any])?["bundle"] as? [String: Any])?["_0"] as? String == id
        }
    }

    static func setting(_ root: [Any], _ app: String, _ allowed: Bool) -> [Any] {
        var out = root
        guard let index = index(of: app, in: root), var value = out[index + 1] as? [String: Any] else { return root }
        value["isAllowed"] = allowed
        out[index + 1] = value
        return out
    }
}
