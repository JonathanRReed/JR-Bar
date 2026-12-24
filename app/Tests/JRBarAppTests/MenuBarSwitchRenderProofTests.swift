import JRBarTestSupport
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// The switch option in the Menu Bar card, state by state. Made-up apps.
@MainActor
@Suite("Menu bar switch render proof", .renderProofAppearance)
struct MenuBarSwitchRenderProofTests {
    private static let confirmed = MenuBarSwitchSettings(enabled: true, confirmed: true,
                                                         apps: ["net.example.chat", "net.example.suite"])

    private static func content(_ settings: MenuBarSwitchSettings, problem: MenuBarSwitches.Problem? = nil,
                                off: Set<String> = [], chosenOn: Set<String> = []) throws -> MenuBarSwitchContent {
        let f = SwitchFixture.self
        let list = try MenuBarSwitchList(f.data(f.bar
            + f.entry("net.example.suite", places: [f.app("net.example.sync"), f.app("net.example.backup")])))
        let items = ["chat", "clip", "vpn", "sync", "backup", "newcomer"].map {
            MenuBarSwitchContentTests.item("net.example.\($0)")
        }
        return .make(settings: settings, outcome: .init(problem: problem, list: problem == nil ? list : nil, off: off),
                     chosenOn: chosenOn, items: items, name: MenuBarSwitchContentTests.name)
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func everyState() throws {
        var draft = Self.confirmed
        draft.confirmed = false
        let off: Set<String> = ["net.example.chat"]
        let states: [(String, MenuBarSwitchContent, CGFloat)] = [
            ("off", .off, 110),
            ("needs-access", try Self.content(draft, problem: .noAccess), 230),
            ("review", try Self.content(draft), 470),
            ("working", try Self.content(Self.confirmed, off: off, chosenOn: ["net.example.clip"]), 470),
            ("unknown-format", try Self.content(Self.confirmed, problem: .unknownFormat, off: off), 240),
            ("restore-failed", try Self.content(MenuBarSwitchSettings(), problem: .noAccess, off: off), 240),
        ]
        for (name, content, height) in states {
            try WindowsRenderProofTests.write("menubar-switches-\(name)", size: CGSize(width: 560, height: height)) {
                MenuBarSwitchSection(content: content, isOn: .constant(content != .off && name != "restore-failed"),
                                     onPick: { _, _ in }, onAction: { _ in })
                    .cardBodyStyle()
                    .padding(20)
            }
        }
    }
}
