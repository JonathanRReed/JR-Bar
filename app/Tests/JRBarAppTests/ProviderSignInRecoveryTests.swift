import AppKit
@testable import JRBarCore
import JRBarTestSupport
import JRBarUI
import SwiftUI
import Testing
@testable import JRBarApp

@MainActor
@Suite("Provider sign-in recovery", .renderProofAppearance)
struct ProviderSignInRecoveryTests {
    static func reading(_ id: String) -> CoreProviderUsage {
        var value = CoreProviderUsage(id: id, windows: [], state: "needs_sign_in",
                                      action: id == "factory" ? "Connect Factory" : "Reconnect Devin browser session", reason: "browser_session_expired")
        value.actionKind = "manage"
        value.availability = "available"
        value.quotaSource = false
        return value
    }

    @Test(arguments: ["factory", "devin"])
    func signedOutProvidersStayVisibleAndOpenTheirOwnControls(provider: String) {
        let providerReading = Self.reading(provider)
        let store = PanelCompositionTests.store(usage: [providerReading])
        var opened: String?
        store.onOpenUsageCenter = { opened = $0 }
        #expect(store.panelUsage.map(\.id) == [provider])
        #expect(UsageStatus.provider(providerReading) == .needsSignIn)
        let gauge = UsageGaugeRow(provider: providerReading, name: provider, now: PanelCompositionTests.time)
        #expect(gauge.accessibilityValue.contains(UsageStatus.needsSignIn.word))
        #expect(!gauge.accessibilityValue.contains(UsageStatus.noQuotaSource.word))
        store.panelUsageAction(providerReading)
        #expect(opened == providerReading.identity)
        let lines = StatusMenuLines.usage([providerReading], live: true, now: PanelCompositionTests.time)
        #expect(lines.count == 1)
        #expect(lines[0].contains(provider == "factory" ? "Connect Factory" : "Reconnect"))
        let usageStore = UsageCenterStore(core: store.core)
        usageStore.runProviderAction(providerReading)
        #expect(usageStore.browserConnectRequests[providerReading.identity] == 1)
        #expect(usageStore.credentialConnectRequests.isEmpty)
        usageStore.didPresentBrowserConnection(providerReading.identity)
        var consentReading = providerReading
        consentReading.reason = "usage_consent_required"
        usageStore.runProviderAction(consentReading)
        #expect(usageStore.browserConnectRequests[providerReading.identity] == nil)
        #expect(usageStore.notice?.text.contains("Show usage") == true)
    }

    @Test(arguments: ["factory", "devin"])
    func profileApprovalAndResultsAreVisible(provider: String) async {
        let selectedProfile = FactorySessionProfile(browser: "zen", profile: "synthetic.default", label: "Zen test profile")
        var imported: [FactorySessionProfile] = []
        let model = FactoryBrowserConnectionModel(provider: provider, available: false,
            load: { [selectedProfile] }, importSession: { profile in
                imported.append(profile)
                return "Browser session imported."
            }, disconnect: { "Unused." })
        await model.load()
        #expect(!model.canConnect)
        #expect(await model.connect() == false)
        #expect(imported.isEmpty)
        model.approved = true
        #expect(await model.connect())
        #expect(imported == [selectedProfile])
        #expect(model.message == "Browser session imported.")
        #expect(model.available)
    }

    @Test(arguments: ["opencode"])
    func noQuotaAnswersKeepTheirNeutralCaption(provider: String) {
        var answer = Self.reading(provider)
        answer.state = "unsupported"
        answer.reason = "no_separable_quota"
        answer.action = nil
        answer.actionKind = nil
        let gauge = UsageGaugeRow(provider: answer, name: provider, now: PanelCompositionTests.time)
        #expect(gauge.accessibilityValue.contains(UsageStatus.noQuotaSource.word))
        #expect(!gauge.accessibilityValue.contains(UsageStatus.needsSignIn.word))
    }

    @Test func aSignedOutRowSaysItOnceWithOneButton() {
        var codex = CoreProviderUsage(id: "codex", windows: [], state: "needs_sign_in", action: "Sign in to Codex",
                                      reason: "authentication_required")
        codex.actionKind = "sign_in"
        codex.availability = "available"
        codex.statusText = "Codex needs you to sign in again."
        let now = PanelCompositionTests.time
        #expect(PanelComposition.usageHeight(codex, now: now) == 44)
        #expect(Self.panelButtons(codex) == ["Codex", "Sign in to Codex"])

        // A number still inside its window is kept above the same line.
        var kept = codex
        kept.windows = [CoreUsageWindow(name: "7d", usedPct: 19, resetsAt: now + 86_400)]
        #expect(PanelComposition.usageHeight(kept, now: now) > 44)
        #expect(Self.panelButtons(kept).contains("Sign in to Codex"))

        // An import step is not a sign-in and keeps its own words.
        var cursor = codex
        cursor.id = "cursor"
        cursor.reason = "browser_session_not_imported"
        cursor.action = "Import Cursor browser session"
        #expect(Self.panelButtons(cursor).contains("Import Cursor browser session"))
    }

    private static func panelButtons(_ usage: CoreProviderUsage) -> [String] {
        let row = UsageGaugeRow(provider: usage, name: ProviderPalette.displayName(for: usage.id), now: PanelCompositionTests.time,
                                style: .panel, onOpen: {}, onAction: {})
        let host = NSHostingView(rootView: row.frame(width: PanelComposition.width).fixedSize(horizontal: false, vertical: true))
        host.frame.size = host.fittingSize
        host.layoutSubtreeIfNeeded()
        #expect(host.fittingSize.height <= PanelComposition.usageHeight(usage, now: PanelCompositionTests.time))
        return PolishRound2Tests.buttonLabels(host)
    }

    @Test func menuAddsOnlyAccountsThatNeedConnection() {
        let healthy = CoreProviderUsage(id: "claude", windows: [CoreUsageWindow(name: "5h", usedPct: 30)], state: "ready")
        var secondary = healthy
        secondary.instance = "work"
        let signedOut = Self.reading("factory")
        let candidates = AppDelegate.usageMenuProviders(metered: [healthy], usage: [healthy, secondary, signedOut])
        #expect(candidates.map(\.identity) == [healthy.identity, signedOut.identity])
        let repeated = AppDelegate.usageMenuProviders(metered: [signedOut], usage: [signedOut])
        #expect(repeated.count == 1)
    }

    @Test func devinImportFailureShowsTheFix() async {
        let selectedProfile = FactorySessionProfile(browser: "zen", profile: "synthetic.default", label: "Zen test profile")
        let fix = "Sign in at app.devin.ai in Zen using the selected profile, then Import again."
        let model = FactoryBrowserConnectionModel(provider: "devin", available: false,
            load: { [selectedProfile] }, importSession: { _ in
                throw CoreReplyError(code: "browser_import_failed", message: fix)
            }, disconnect: { "Unused." })
        await model.load()
        model.approved = true
        #expect(await model.connect() == false)
        #expect(model.message == fix)
        #expect(!model.available)
    }

    @Test(arguments: ["factory", "devin"])
    func unavailableBrowserTokenOpensOnlyThatAccountsKeyEditor(provider: String) {
        var reading = Self.reading(provider)
        reading.instance = "work"
        reading.reason = "browser_token_unavailable"
        reading.action = "Add \(ProviderPalette.displayName(for: provider)) API key"
        let core = CoreModel(socketPath: "/tmp/jrbar-key-recovery-unused.sock")
        let store = UsageCenterStore(core: core)
        store.runProviderAction(reading)
        if provider == "factory" {
            #expect(store.browserConnectRequests[reading.identity] == 1)
            #expect(store.credentialConnectRequests.isEmpty)
            #expect(!store.presentKeyRecovery(reading))
        } else {
            #expect(store.credentialConnectRequests[reading.identity] == 1)
            #expect(store.browserConnectRequests.isEmpty)
            #expect(store.credentialConnectRequests[provider] == nil)
            store.didPresentCredentialConnection(reading.identity)
            #expect(store.credentialConnectRequests.isEmpty)
            #expect(store.presentKeyRecovery(reading))
        }
        var consent = reading
        consent.reason = "usage_consent_required"
        #expect(!store.presentKeyRecovery(consent))
    }

    @Test(arguments: ["factory", "devin"])
    func incompleteImportKeepsTheSheetOpenWithAKeyAction(provider: String) async {
        let profile = FactorySessionProfile(browser: "zen", profile: "synthetic.default", label: "Zen test profile")
        let model = FactoryBrowserConnectionModel(provider: provider, available: false,
            load: { [profile] }, importSession: { _ in
                throw CoreReplyError(code: "browser_token_unavailable", message: "synthetic-private-value")
            }, disconnect: { "Unused." })
        await model.load()
        model.approved = true
        #expect(await model.connect() == false)
        #expect(model.needsAPIKey)
        #expect(model.message?.contains("API key") == true)
        #expect(model.message?.contains("expired") == false)
        #expect(model.message?.contains("synthetic-private-value") == false)
        #expect(!model.available)
        await model.load()
        #expect(!model.needsAPIKey)
        #expect(model.message == nil)
        model.beginEditing()
        #expect(!model.needsAPIKey)
    }

}
