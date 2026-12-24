import Foundation
import Testing
@testable import JRBarApp

@Suite struct MenuBarSwitchListTests {
    private func list(_ root: [Any]) throws -> MenuBarSwitchList { try MenuBarSwitchList(SwitchFixture.data(root)) }

    @Test func onlyTheAskedSwitchMovesAndEverythingElseGoesBackAsRead() throws {
        let program: [Any] = [SwitchFixture.program("/opt/tool"),
                              ["menuItemLocations": [SwitchFixture.program("/opt/tool")], "isAllowed": true]]
        let root = SwitchFixture.bar + program
        let written = try list(root).setting(["net.example.chat": false])
        let back = try #require(PropertyListSerialization.propertyList(from: written, format: nil) as? [Any])
        let expected = SwitchFixture.setting(root, "net.example.chat", false)
        #expect((back as NSArray).isEqual(to: expected))
        #expect(!(back as NSArray).isEqual(to: root))
        #expect(written.starts(with: Data("bplist00".utf8)), "the format it was read in")
        #expect(try MenuBarSwitchList(written).entries["net.example.chat"]?.allowed == false,
                "still a real true or false")
    }

    @Test func appleAndOursAndAnythingThatCoversThemCannotBeChanged() throws {
        let f = SwitchFixture.self
        let root = f.bar
            + f.entry("net.example.wraps-apple", places: [f.app("com.apple.menuextra.wifi")])
            + f.entry("net.example.wraps-us", places: [f.app("com.jonathanreed.jrbar.core")])
            + f.entry("net.example.dev-copy", places: [f.program("/private/tmp/JR-Bar-dev.app/Contents/MacOS/JR-Bar")])
            + f.entry("net.example.odd-place", places: [["somewhereNew": ["_0": "x"]]])
        let parsed = try list(root)
        let fixed = ["com.apple.Passwords", "com.jonathanreed.jrbar", "net.example.wraps-apple",
                     "net.example.wraps-us", "net.example.dev-copy", "net.example.odd-place"]
        for app in fixed { #expect(parsed.entries[app]?.changeable == false, "\(app)") }
        let asked = Dictionary(uniqueKeysWithValues: fixed.map { ($0, false) })
        let same = try MenuBarSwitchList(parsed.setting(asked))
        #expect(same == parsed)
    }

    @Test func anUnknownFormatIsRefusedWhole() {
        let f = SwitchFixture.self
        let good = f.entry("net.example.chat")
        var number = good, noSwitch = good, noPlaces = good
        number[1] = ["isAllowed": 1, "menuItemLocations": [f.app("net.example.chat")]] as [String: Any]
        noSwitch[1] = ["menuItemLocations": [f.app("net.example.chat")]]
        noPlaces[1] = ["isAllowed": true]
        let roots: [[Any]] = [[f.app("net.example.chat")], ["text", "text"], f.bar + number, f.bar + noSwitch, f.bar + noPlaces]
        for root in roots {
            #expect(throws: MenuBarSwitchList.UnknownFormat.self) { try MenuBarSwitchList(f.data(root)) }
        }
        #expect(throws: MenuBarSwitchList.UnknownFormat.self) { try MenuBarSwitchList(Data()) }
        #expect(throws: MenuBarSwitchList.UnknownFormat.self) {
            try MenuBarSwitchList(PropertyListSerialization.data(fromPropertyList: ["a": 1], format: .binary, options: 0))
        }
    }

    @Test func anAppIsFoundByItsOwnSwitchOrTheOnlyOneThatCoversIt() throws {
        let f = SwitchFixture.self
        let parsed = try list(f.entry("net.example.suite", places: [f.app("net.example.a"), f.app("net.example.b")])
            + f.entry("net.example.one", places: [f.app("net.example.both")])
            + f.entry("net.example.two", places: [f.app("net.example.both")]))
        #expect(parsed.entry(for: "net.example.suite")?.owner == "net.example.suite")
        #expect(parsed.entry(for: "net.example.a")?.owner == "net.example.suite")
        #expect(parsed.entry(for: "net.example.b")?.owner == "net.example.suite")
        #expect(parsed.entry(for: "net.example.both") == nil, "two switches: no way to pick one")
        #expect(parsed.entry(for: "net.example.none") == nil)
    }

    @Test func anAppListedTwiceMovesAsOne() throws {
        let f = SwitchFixture.self
        let parsed = try list(f.entry("net.example.chat") + f.entry("net.example.chat", allowed: false))
        #expect(parsed.entries["net.example.chat"]?.allowed == false, "allowed only when every copy is")
        let on = try MenuBarSwitchList(parsed.setting(["net.example.chat": true]))
        #expect(on.entries["net.example.chat"]?.allowed == true)
    }
}
