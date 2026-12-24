import CoreGraphics
import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

/// What the card says about the switches, state by state.
@Suite struct MenuBarSwitchContentTests {
    private let on = MenuBarSwitchSettings(enabled: true, confirmed: true, apps: ["net.example.chat"])

    static func name(_ id: String) -> String {
        (id.split(separator: ".").last.map(String.init) ?? id).capitalized
    }

    static func item(_ app: String, _ id: String? = nil) -> MenuBarItem {
        MenuBarItem(id: id ?? app, ownerPID: 7, ownerName: app, bounds: CGRect(x: 900, y: 4, width: 24, height: 24),
                    title: nil, windowID: 0, bundleID: app)
    }

    private func content(_ settings: MenuBarSwitchSettings, _ outcome: MenuBarSwitches.Outcome?,
                         chosenOn: Set<String> = [], items: [MenuBarItem] = []) -> MenuBarSwitchContent {
        .make(settings: settings, outcome: outcome, chosenOn: chosenOn, items: items, name: Self.name)
    }

    private func list(_ extra: [Any] = []) throws -> MenuBarSwitchList {
        try MenuBarSwitchList(SwitchFixture.data(SwitchFixture.bar + extra))
    }

    @Test func theOptionStartsOffAndSaysWhatACrashDoes() throws {
        #expect(!MenuBarCuration().switches.enabled)
        let older = try JSONDecoder().decode(MenuBarCuration.self, from: Data("{}".utf8))
        #expect(older.switches == MenuBarSwitchSettings())
        #expect(content(.init(), nil) == .off)
        #expect(MenuBarSwitchContent.subtitle.contains("If JR-Bar crashes, those apps stay hidden"))
    }

    @Test func settingsSurviveTheFile() throws {
        var curation = MenuBarCuration()
        curation.switches = on
        let back = try JSONDecoder().decode(MenuBarCuration.self, from: JSONEncoder().encode(curation))
        #expect(back.switches == on)
    }

    @Test func everyProblemSaysNothingWasDoneAndOffersAWayOn() throws {
        let problems: [MenuBarSwitches.Problem] = [.noAccess, .noList, .unknownFormat, .recordUnreadable,
                                                   .recordNotSaved, .listKeepsChanging, .unsupported]
        for problem in problems {
            guard case .notice(let text, _, let actions, _) = content(on, .init(problem: problem, off: ["net.example.chat"]))
            else { Issue.record("\(problem) shows no notice"); continue }
            #expect(!actions.isEmpty, "\(problem)")
            if problem != .recordUnreadable { #expect(text.contains("Chat is still switched off."), "\(problem)") }
        }
        guard case .notice(_, let warning, let actions, _) = content(on, .init(problem: .noAccess)) else { return }
        #expect(!warning && actions == [.allow])
    }

    @Test func aFailedRestoreIsSaidEvenWithTheOptionOff() {
        let shown = content(.init(), .init(problem: .noAccess, off: ["net.example.chat"]))
        guard case .notice(let text, let warning, _, _) = shown else { Issue.record("no notice"); return }
        #expect(warning && text.contains("Chat is still switched off."))
    }

    @Test func theListIsShownBeforeAnythingIsHidden() throws {
        var draft = on
        draft.confirmed = false
        let shown = content(draft, .init(list: try list()), items: [Self.item("net.example.clip")])
        guard case .notice(let text, _, let actions, let rows) = shown else { Issue.record("no list"); return }
        #expect(text.hasPrefix("Nothing is hidden yet.") && actions == [.confirm])
        #expect(rows.map(\.name) == ["Chat", "Clip"] && rows.map(\.hidden) == [true, false])
        draft.apps = []
        guard case .notice(_, _, let none, _) = content(draft, .init(list: try list())) else { return }
        #expect(none.isEmpty, "nothing to confirm")
    }

    @Test func rowsSayWhatEachSwitchCanDo() throws {
        let f = SwitchFixture.self
        let list = try list(f.entry("net.example.suite", places: [f.app("net.example.alpha"), f.app("net.example.beta")])
            + f.entry("net.example.shared", places: [f.app("com.jonathanreed.jrbar")]))
        let items = [Self.item("net.example.alpha"), Self.item("net.example.beta"), Self.item("net.example.vpn"),
                     Self.item("net.example.new"), Self.item("net.example.shared"), Self.item("com.apple.controlcenter"),
                     Self.item("com.jonathanreed.jrbar")]
        let rows = MenuBarSwitchContent.rows(list: list, picked: [], obstacles: [:], items: items, name: Self.name)
        let byName = Dictionary(uniqueKeysWithValues: rows.map { ($0.name, $0) })
        #expect(Set(byName.keys) == ["Suite", "Vpn", "New", "Shared"], "never an Apple icon or ours")
        #expect(byName["Suite"]?.note == "Hides both of its icons together. Its switch also covers Alpha and Beta.")
        #expect(byName["Vpn"]?.enabled == false && byName["Vpn"]?.note?.contains("You turned this app off") == true)
        #expect(byName["New"]?.enabled == false && byName["New"]?.note?.contains("no switch") == true)
        #expect(byName["Shared"]?.enabled == false)
    }

    @Test func aSwitchTurnedBackOnIsAcknowledged() throws {
        let one = content(on, .init(list: try list()), chosenOn: ["net.example.clip"])
        guard case .working(let note, _) = one else { Issue.record("not working"); return }
        #expect(note == "You turned Clip back on in System Settings, so JR-Bar stopped hiding it.")
    }
}
