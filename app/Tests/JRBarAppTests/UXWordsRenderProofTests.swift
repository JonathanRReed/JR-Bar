import AppKit
import Foundation
import JRBarTestSupport
@testable import JRBarCore
import JRBarUI
import SwiftUI
import Testing
@testable import JRBarApp

/// UX words and states: the surfaces whose words changed, drawn with a fixed
/// clock. Off unless JRBAR_RENDER_PROOF=1; PNGs go to JRBAR_RENDER_PROOF_DIR.
@MainActor
@Suite("UX words render proof", .serialized, .renderProofAppearance)
struct UXWordsRenderProofTests {
    static let t = WindowsRenderProofTests.t

    private static func offline(_ core: CoreModel, reason: String = "core closed the socket") -> CoreModel {
        core.handle(.disconnected(reason: reason))
        return core
    }

    /// The panel with readings kept and the service stopped, then one that never heard from it.
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func offlinePanel() async throws {
        let usage = WindowsRenderProofTests.usage(heavy: false)
        let kept = WindowsRenderProofTests.panelStore(CoreState(now: Self.t, sessions: [
            CoreSession(id: "codex:sample", provider: "codex", label: "Sample check", mode: "working", since: Self.t - 300),
        ], devices: WindowsRenderProofTests.devices, usage: usage))
        kept.core.handle(.disconnected(reason: "core closed the socket"))
        kept.onRestartCore = {}
        await drainMainQueue()
        try WindowsRenderProofTests.write("ux-words-panel-offline-kept", size: WindowsRenderProofTests.panelSize(kept), plate: .glass) {
            WindowsRenderProofTests.panel(kept)
        }
        let never = PanelStore(core: Self.offline(CoreModel(), reason: "connection refused"),
                               draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("ux-words"))!, screenBarShown: false)
        never.onRestartCore = {}
        await drainMainQueue()
        try WindowsRenderProofTests.write("ux-words-panel-offline-never", size: WindowsRenderProofTests.panelSize(never), plate: .glass) {
            WindowsRenderProofTests.panel(never)
        }
        let refused = PanelStore(core: Self.offline(CoreModel(), reason: "permission denied"),
                                 draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("ux-words"))!, screenBarShown: false)
        refused.onRestartCore = {}
        await drainMainQueue()
        try WindowsRenderProofTests.write("ux-words-panel-refused", size: WindowsRenderProofTests.panelSize(refused), plate: .glass) {
            WindowsRenderProofTests.panel(refused)
        }
    }

    /// Two asks on a short screen: the heading says how to choose, one hold
    /// counts down, and a message to read has its own row above the footer.
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func askToast() async throws {
        let held = CoreAsk(session: "claude:one", kind: "permission", summary: "Run the sample check", answerable: true,
                           decision: CoreAskDecision(holdUntil: Self.t + 40, always: false))
        let plain = CoreAsk(session: "codex:two", kind: "permission", summary: "Edit a sample file", answerable: true)
        let sessions = [
            CoreSession(id: "claude:one", provider: "claude", label: "Sample check", mode: "waiting", lifecycle: "active", ask: held),
            CoreSession(id: "codex:two", provider: "codex", label: "Sample edit", mode: "waiting", lifecycle: "active", ask: plain),
        ]
        let store = WindowsRenderProofTests.panelStore(CoreState(now: Self.t, sessions: sessions, asks: [held, plain],
                                                                 devices: WindowsRenderProofTests.devices,
                                                                 usage: WindowsRenderProofTests.usage(heavy: false)))
        store.screenHeight = 640
        store.show(toast: PanelStore.chordAmbiguousLine, actionTitle: "Open session") {}
        await drainMainQueue()
        try WindowsRenderProofTests.write("ux-words-panel-asks-toast", size: WindowsRenderProofTests.panelSize(store), plate: .glass) {
            WindowsRenderProofTests.panel(store)
        }
        store.dismissToast()
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func offlineSetup() throws {
        var model = SetupModel()
        model.monitorLive = { false }
        model.connection = { .disconnected(reason: "connection refused") }
        let store = SetupStore(model: model, load: { SetupState() }, persist: { _ in })
        store.onRestartService = {}
        let size = CGSize(width: SetupWindowController.contentSize.width, height: SetupWindowController.contentSize.height)
        try WindowsRenderProofTests.write("ux-words-setup-offline", size: size, plate: .glass) { SetupView(store: store) }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func offlineSettingsGeneral() async throws {
        let fixture = try SettingsRenderProofTests.fixture()
        defer { fixture.toys.shutdown() }
        fixture.core.handle(.disconnected(reason: "connection refused"))
        fixture.settings.onRestartService = {}
        try WindowsRenderProofTests.write("ux-words-settings-general-offline", size: CGSize(width: 660, height: 760)) {
            SettingsPageContainer(store: fixture.settings, page: .general).padding(16)
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func offlineUsageCenter() async throws {
        let empty = UsageCenterStore(core: Self.offline(CoreModel(), reason: "connection refused"))
        empty.restartService = {}
        try WindowsRenderProofTests.write("ux-words-usage-center-offline-empty", size: CGSize(width: 800, height: 480)) {
            UsageCenterView(store: empty)
        }
        let kept = WindowsRenderProofTests.liveCore(CoreState(now: Self.t, usage: WindowsRenderProofTests.usage(heavy: false)))
        let store = UsageCenterStore(core: kept)
        kept.handle(.disconnected(reason: "core closed the socket"))
        #expect(!store.providers.isEmpty)
        store.restartService = {}
        store.now = Date(timeIntervalSince1970: Self.t)
        try WindowsRenderProofTests.write("ux-words-usage-center-offline-kept", size: CGSize(width: 800, height: 520)) {
            UsageCenterView(store: store)
        }
        let connected = CoreModel()
        connected.handle(.connected)
        let waiting = UsageCenterStore(core: connected)
        try WindowsRenderProofTests.write("ux-words-usage-center-waiting", size: CGSize(width: 800, height: 480)) {
            UsageCenterView(store: waiting)
        }
    }

    /// A stale reading keeps its reset time under the bar and says it is stale in words.
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func staleRow() throws {
        let window = CoreUsageWindow(key: "5h", name: "5h", usedPct: 42, resetsAt: Self.t + 2520)
        var provider = CoreProviderUsage(id: "claude", windows: [window,
            CoreUsageWindow(key: "7d", name: "7d", usedPct: 18, resetsAt: Self.t + 3 * 86400)], state: "ready", readAt: Self.t - 60)
        provider.availability = "source_idle"
        try WindowsRenderProofTests.write("ux-words-stale-row", size: CGSize(width: 372, height: 96)) {
            UsageGaugeRow(provider: provider, name: "Claude", now: Self.t, style: .panel, windowNames: ["5h", "7d"]).padding(16)
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func toasts() throws {
        try WindowsRenderProofTests.write("ux-words-toast-message", size: CGSize(width: 420, height: 120)) {
            ToastView(text: "More than one ask is open. Move to one with ↑ ↓ first, then answer it with the keyboard.",
                      action: nil, reduced: true).padding(24)
        }
        try WindowsRenderProofTests.write("ux-words-toast-action", size: CGSize(width: 420, height: 120)) {
            ToastView(text: "That ask needs Accessibility to answer from here.",
                      action: ("Open Settings", {}), reduced: true).padding(24)
        }
        try WindowsRenderProofTests.write("ux-words-toast-reader", size: CGSize(width: 420, height: 120)) {
            ToastView(text: "That ask needs Accessibility to answer from here.",
                      action: ("Open Settings", {}), reduced: true, waitsForReader: true).padding(24)
        }
    }
}
