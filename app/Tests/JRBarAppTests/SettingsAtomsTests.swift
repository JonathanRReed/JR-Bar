import AppKit
import SwiftUI
import Testing
@testable import JRBarApp

/// `MultiSelectMenu.summary`: the button's one-line answer to "what is
/// selected" — "None", "All", or the first names and "+N" for the rest.
@Suite struct MultiSelectMenuSummaryTests {
    static let providers: [(value: String, label: String)] = [
        ("claude", "Claude"), ("codex", "Codex"), ("gemini", "Gemini"),
        ("pi", "Pi"), ("grok", "Grok"),
    ]

    @Test func theRemainderBecomesPlusN() {
        #expect(MultiSelectMenu.summary(selected: ["claude", "codex", "gemini", "pi"],
                                        options: Self.providers) == "Claude, Codex, +2")
        #expect(MultiSelectMenu.summary(selected: ["pi", "grok", "claude"],
                                        options: Self.providers) == "Claude, Pi, +1")
    }

    @Test func noOptionsReadsNoneNotAll() {
        #expect(MultiSelectMenu.summary(selected: [], options: []) == "None")
    }
}

/// Settings › Agents & Usage: the rows whose CLI the daemon did not find fold
/// under one "CLI not found (N)" disclosure; the rest keep their order.
@Suite struct AgentsPagePartitionTests {
    @Test func missingCLIsGroupAndUnknownsStay() {
        let detected: [String: Bool] = ["claude": true, "gemini": false, "pi": false]
        let split = AgentsPage.partition(["claude", "codex", "gemini", "grok", "pi"]) { detected[$0] }
        #expect(split.found == ["claude", "codex", "grok"], "a daemon that does not say keeps the row up top")
        #expect(split.missing == ["gemini", "pi"])
        let empty = AgentsPage.partition([]) { _ in false }
        #expect(empty.found.isEmpty && empty.missing.isEmpty)
    }
}

/// The Settings window's shared shapes: the sidebar's runs, the page
/// headers, the card hues and the chip row's wrapping.
@MainActor
@Suite struct SettingsVisualSystemTests {
    @Test func everyPageSitsInExactlyOneSidebarRun() {
        let listed = SettingsStore.Page.sidebarPages
        #expect(listed.count == Set(listed).count, "no page listed twice")
        #expect(Set(listed) == Set([.general, .agents, .alerts, .devices, .notch, .toys]), "no page left out of the sidebar")
        #expect(listed.first == .general)
    }

    @Test func aChordReadsAsTheKeysAPersonPresses() {
        #expect(ShortcutRecorderLogic.keycaps("⌃⌥J") == ["⌃", "⌥", "J"])
        #expect(ShortcutRecorderLogic.keycaps("⌥⇧⌘F12") == ["⌥", "⇧", "⌘", "F12"])
        #expect(ShortcutRecorderLogic.keycaps("⌃⌥⌘→") == ["⌃", "⌥", "⌘", "→"])
        #expect(ShortcutRecorderLogic.keycaps("Space") == ["Space"])
        #expect(ShortcutRecorderLogic.keycaps("").isEmpty)
    }

    @Test func chipsWrapOntoANewLineWhenTheRowIsFull() {
        func height(width: CGFloat) -> CGFloat {
            let row = FlowLayout(spacing: 8, lineSpacing: 6) {
                ForEach(0..<5, id: \.self) { _ in Color.clear.frame(width: 60, height: 20) }
            }
            .frame(width: width)
            return NSHostingView(rootView: row).fittingSize.height
        }
        let wide = height(width: 400)
        let narrow = height(width: 140)
        let threeLines: CGFloat = 20 * 3 + 6 * 2
        #expect(wide == 20, "five 60 pt chips fit one 400 pt line")
        #expect(narrow == threeLines, "two to a 140 pt line: three lines")
    }
}
