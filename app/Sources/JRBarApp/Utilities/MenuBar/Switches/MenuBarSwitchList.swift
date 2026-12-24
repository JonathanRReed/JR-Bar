import Foundation

/// The list behind System Settings > Menu Bar, as MenuBarAgent keeps it: a
/// property list whose array alternates a key (the app System Settings
/// names) and an entry (`isAllowed`, and the places its icons come from).
///
/// Only `isAllowed` of an entry that already exists is ever changed; every
/// other value goes back as it was read. Anything this does not recognise
/// fails the whole decode, so an unknown format is never written.
struct MenuBarSwitchList: Equatable {
    struct UnknownFormat: Error {}

    /// Where an entry's icons come from: an app by its identifier, or a
    /// program macOS only knows by its path.
    enum Member: Hashable {
        case app(String)
        case program(String)
    }

    struct Entry: Equatable {
        var owner: String
        var members: [Member]
        var allowed: Bool
        /// False for an entry of Apple's or ours, and for one that also
        /// covers an icon of Apple's or ours, or one we cannot name.
        var changeable: Bool

        func covers(_ bundleID: String) -> Bool {
            owner == bundleID || members.contains(.app(bundleID))
        }
    }

    /// One entry per app. An app listed twice is allowed only when every
    /// copy is, and changing it changes every copy.
    let entries: [String: Entry]
    private let root: [Any]
    private let format: PropertyListSerialization.PropertyListFormat

    static func == (a: Self, b: Self) -> Bool {
        a.entries == b.entries && (a.root as NSArray).isEqual(to: b.root)
    }

    init(_ data: Data, isOurs: (Member) -> Bool = MenuBarSwitchList.isJRBar) throws {
        var format = PropertyListSerialization.PropertyListFormat.binary
        guard let root = try? PropertyListSerialization.propertyList(from: data, format: &format) as? [Any],
              root.count.isMultiple(of: 2) else { throw UnknownFormat() }
        var entries: [String: Entry] = [:]
        for index in stride(from: 0, to: root.count, by: 2) {
            guard let key = root[index] as? [String: Any],
                  let value = root[index + 1] as? [String: Any],
                  let allowed = Self.boolean(value["isAllowed"]),
                  let places = value["menuItemLocations"] as? [[String: Any]] else { throw UnknownFormat() }
            // A key that is not an app (a bare program) has no switch we offer.
            guard case .app(let owner)? = Self.member(key), !owner.isEmpty else { continue }
            let members = places.compactMap(Self.member)
            let all = [.app(owner)] + members
            let changeable = members.count == places.count
                && !all.contains { Self.isApple($0) || isOurs($0) }
            if var twin = entries[owner] {
                twin.members += members.filter { !twin.members.contains($0) }
                twin.allowed = twin.allowed && allowed
                twin.changeable = twin.changeable && changeable
                entries[owner] = twin
            } else {
                entries[owner] = Entry(owner: owner, members: members, allowed: allowed, changeable: changeable)
            }
        }
        self.entries = entries
        self.root = root
        self.format = format
    }

    /// The same list with some switches set. Entries that are missing or
    /// not ours to change are left alone, whatever was asked.
    func setting(_ switches: [String: Bool]) throws -> Data {
        var out = root
        for index in stride(from: 0, to: out.count, by: 2) {
            guard let key = out[index] as? [String: Any], case .app(let owner)? = Self.member(key),
                  let allowed = switches[owner], entries[owner]?.changeable == true,
                  var value = out[index + 1] as? [String: Any] else { continue }
            value["isAllowed"] = allowed
            out[index + 1] = value
        }
        return try PropertyListSerialization.data(fromPropertyList: out, format: format, options: 0)
    }

    /// The entry whose switch governs an app's icons: its own, else the only
    /// one that lists it. nil when macOS lists it nowhere or under several.
    func entry(for bundleID: String) -> Entry? {
        if let own = entries[bundleID] { return own }
        let owners = entries.values.filter { $0.covers(bundleID) }
        return owners.count == 1 ? owners[0] : nil
    }

    // MARK: Reading one place

    private static func member(_ place: [String: Any]) -> Member? {
        if let app = (place["bundle"] as? [String: Any])?["_0"] as? String { return .app(app) }
        if let binary = (place["adhocBinary"] as? [String: Any])?["_0"] as? [String: Any],
           let file = binary["relative"] as? String {
            return .program(URL(string: file)?.path(percentEncoded: false) ?? file)
        }
        return nil
    }

    /// A real true or false: a number in its place is a format we don't know.
    private static func boolean(_ value: Any?) -> Bool? {
        guard let value = value as? NSNumber, CFGetTypeID(value) == CFBooleanGetTypeID() else { return nil }
        return value.boolValue
    }

    static func isApple(_ member: Member) -> Bool {
        switch member {
        case .app(let id): return id.lowercased().hasPrefix("com.apple.")
        case .program(let path): return path.hasPrefix("/System/")
        }
    }

    /// Our own app in any copy: the installed one, a development build, or
    /// the running bundle whatever it is called.
    static func isJRBar(_ member: Member) -> Bool {
        switch member {
        case .app(let id):
            return [Bundle.main.bundleIdentifier, "com.jonathanreed.jrbar"].compactMap { $0 }
                .contains { id == $0 || id.hasPrefix($0 + ".") }
        case .program(let path):
            return path.hasSuffix("/JR-Bar") || path.hasPrefix(Bundle.main.bundlePath + "/")
        }
    }
}
