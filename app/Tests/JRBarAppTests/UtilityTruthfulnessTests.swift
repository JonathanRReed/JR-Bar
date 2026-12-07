import JRBarTestSupport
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
}
