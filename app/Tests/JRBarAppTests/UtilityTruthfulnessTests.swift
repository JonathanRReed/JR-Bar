import JRBarTestSupport
import AppKit
import Foundation
import SwiftUI
import Testing
@testable import JRBarApp

@MainActor
@Suite("Utility state truthfulness", .renderProofAppearance)
struct UtilityTruthfulnessTests {
    @Test("folder summaries distinguish blocked and failed reads from ready counts")
    func folderSummaries() {
        #expect(DockPreviewView.folderSubtitle(state: .loading, count: 0) == "Folder")
        #expect(DockPreviewView.folderSubtitle(state: .denied, count: 0) == "No access")
        #expect(DockPreviewView.folderSubtitle(state: .failed, count: 0) == "Read failed")
        #expect(DockPreviewView.folderSubtitle(state: .ready, count: 0) == "0 items")
        #expect(DockPreviewView.folderSubtitle(state: .ready, count: 1) == "1 item")
        #expect(DockPreviewView.folderSubtitle(state: .ready, count: 3) == "3 items")
    }

    @Test("external provider notes require both installation and a running app")
    func externalProviderNotes() {
        for name in ["Alcove", "Boring Notch"] {
            for running in [false, true] {
                #expect(NotchExternalProviderNote.text(installed: false, running: running, name: name)
                        == "\(name) isn't installed.")
            }
            #expect(NotchExternalProviderNote.text(installed: true, running: false, name: name)
                    == "\(name) isn't running. Open it to draw the island.")
            #expect(NotchExternalProviderNote.text(installed: true, running: true, name: name)
                    == "\(name) is running and draws the island.")
        }
    }

    @Test(arguments: ["Alcove", "Boring Notch"])
    func stoppedProviderOpenButtonRunsTheExplicitAction(_ name: String) throws {
        var opens = 0
        let url = try #require(URL(string: "https://example.invalid"))
        let note = NotchExternalProviderNote(installed: true, running: false, name: name,
                                            link: url, open: { opens += 1 })
        try Self.pressButton(named: "Open \(name)", in: note)
        #expect(opens == 1)
    }

    @Test(arguments: [false, true])
    func blockedFolderRetryButtonCallsTheReader(permissionDenied: Bool) throws {
        let state: DockFolderState = permissionDenied ? .denied : .failed
        let content = Self.folder(state)
        var retries = 0
        let actions = DockPreviewActions(content: content)
        actions.onRetryFolder = { retries += 1 }
        let name = permissionDenied ? "Retry" : "Retry loading Documents"
        try Self.pressButton(named: name, in: DockPreviewView(content: content, actions: actions))
        #expect(retries == 1)
    }

    private static func pressButton(named name: String, in view: some View) throws {
        let app = NSApplication.shared
        let attribute = NSAccessibility.Attribute(rawValue: "AXEnhancedUserInterface")
        let previous = app.accessibilityAttributeValue(attribute)
        app.accessibilitySetValue(true, forAttribute: attribute)
        defer { app.accessibilitySetValue(previous ?? false, forAttribute: attribute) }

        let host = NSHostingView(rootView: view.frame(width: 560))
        host.frame.size = host.fittingSize
        host.layoutSubtreeIfNeeded()
        let element = try #require(PolishRound2Tests.elements(host).first { element in
            PolishRound2Tests.accessibilityValue(element, "accessibilityRole") as? String == "AXButton"
                && PolishRound2Tests.accessibilityValue(element, "accessibilityLabel") as? String == name
        })
        let selector = NSSelectorFromString("accessibilityPerformPress")
        try #require(element.responds(to: selector), "\(name) has no accessibility press action")
        typealias Press = @convention(c) (AnyObject, Selector) -> Bool
        let press = unsafeBitCast(element.method(for: selector), to: Press.self)
        let accepted = press(element, selector)
        #expect(accepted, "\(name) did not accept its accessibility press")
    }

    private static func folder(_ state: DockFolderState) -> DockPreviewContent {
        let content = DockPreviewContent()
        content.appName = "Documents"
        content.folderURL = URL(fileURLWithPath: "/synthetic/Documents")
        content.folderState = state
        return content
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func stoppedProviderNotesKeepAnExplicitOpenButton() throws {
        for name in ["Alcove", "Boring Notch"] {
            try WindowsRenderProofTests.write("utility-stopped-\(name.lowercased().replacingOccurrences(of: " ", with: "-"))",
                                              size: CGSize(width: 560, height: 130)) {
                NotchExternalProviderNote(installed: true, running: false, name: name,
                                          link: URL(string: "https://example.invalid")!, open: {})
                    .padding(24)
            }
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func blockedFolderSummariesWithRecoveryControls() throws {
        for state in [DockFolderState.denied, .failed] {
            let content = Self.folder(state)
            let actions = DockPreviewActions(content: content)
            actions.onRetryFolder = {}
            let label = DockPreviewView.folderSubtitle(state: state, count: 0)
            try WindowsRenderProofTests.write("utility-folder-\(label.lowercased().replacingOccurrences(of: " ", with: "-"))",
                                              size: CGSize(width: 560, height: 250)) {
                DockPreviewView(content: content, actions: actions)
                    .padding(12)
            }
        }
    }
}
