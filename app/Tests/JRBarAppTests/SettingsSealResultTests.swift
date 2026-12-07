import AppKit
import JRBarCore
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("Settings seal action results")
@MainActor
struct SettingsSealResultTests {
    enum Action: String, CaseIterable {
        case keepInBanner, keepByUsageSwitch, resetInAdvanced, retryKeychain
    }

    @Test(arguments: Action.allCases)
    func refusalIsVisibleWhereThePersonActed(_ action: Action) async throws {
        let refusal = "JR-Bar could not finish protecting the settings."
        let keyStore = InMemorySettingsSealKeyStore(problem: action == .retryKeychain ? .denied : nil)
        let holder = SettingsSealKeyHolder(store: keyStore)
        _ = holder.handoff()
        let seal = SettingsSealCoordinator(holder: holder) { _, _ in
            CoreReply(id: "test", ok: false, error: CoreReplyError(code: "refused", message: "The synthetic settings write was refused."))
        }
        let key = action == .keepByUsageSwitch ? SettingsSealStatus.usageConsentKey : "serve_enabled"
        let change: JSONValue = action == .retryKeychain ? .null : .object([
            "keys": .array([.string(key)]), "can_keep": .bool(true),
        ])
        seal.settingsArrived(CoreSettings(generation: 1, document: .object([
            "settings_seal": .object(["state": .string("sealed"), "changed": change]),
        ])), authenticated: true)

        switch action {
        case .keepInBanner:
            await seal.keepChange()
            #expect(Self.text(in: SettingsSealBanner(seal: seal)).contains(refusal))
        case .keepByUsageSwitch:
            await seal.keepChange(keys: [key], place: .providerUsage)
            #expect(Self.text(in: UsageConsentHeldNotice(seal: seal)).contains(refusal))
        case .resetInAdvanced:
            await seal.resetProtection(place: .advanced)
            #expect(Self.text(in: SettingsSealGroup(seal: seal, isLive: true)).contains(refusal))
        case .retryKeychain:
            await seal.tryKeychainAgain()
            #expect(Self.text(in: SettingsSealBanner(seal: seal)).contains("macOS still would not let JR-Bar use its Keychain item."))
        }
        #expect(seal.notice != nil)
        let result = try #require(seal.result)
        let banner = SettingsSealResultBanner(result: result, dismiss: seal.dismissResult)
        #expect(banner.banner.kind == .failure)
        let recovery = try #require(result.recovery)
        #expect(Self.text(in: banner).contains(recovery))
    }

    @Test func usageSuccessStaysByTheSwitchAfterTheNoticeClears() async throws {
        let holder = SettingsSealKeyHolder(store: InMemorySettingsSealKeyStore())
        _ = holder.handoff()
        let seal = SettingsSealCoordinator(holder: holder) { _, _ in CoreReply(id: "test", ok: true) }
        await seal.keepChange(keys: [SettingsSealStatus.usageConsentKey], place: .providerUsage)
        seal.settingsArrived(CoreSettings(generation: 1, document: .object([
            "settings_seal": .object(["state": .string("sealed")]),
        ])), authenticated: true)

        #expect(seal.notice == nil)
        let result = try #require(seal.result)
        #expect(SettingsSealResultBanner(result: result, dismiss: seal.dismissResult).banner.kind == .information)
        #expect(Self.text(in: UsageConsentHeldNotice(seal: seal)).contains(result.line))
        let settings = SettingsStore(core: CoreModel(socketPath: "/nonexistent-seal-result.sock"))
        settings.seal = seal
        let missingProvider = SettingsProviderDetail(store: settings, provider: "codex").environment(settings)
        #expect(Self.text(in: missingProvider).contains(result.line))
        seal.dismissResult()
        #expect(seal.result == nil)
    }

    private static func text(in view: some View) -> String {
        let app = NSApplication.shared
        let enhanced = NSAccessibility.Attribute(rawValue: "AXEnhancedUserInterface")
        let previous = app.accessibilityAttributeValue(enhanced)
        app.accessibilitySetValue(true, forAttribute: enhanced)
        defer { app.accessibilitySetValue(previous ?? false, forAttribute: enhanced) }

        let host = NSHostingView(rootView: view.frame(width: 560))
        host.frame.size = host.fittingSize
        host.layoutSubtreeIfNeeded()
        return PolishRound2Tests.elements(host).flatMap { element in
            ["accessibilityLabel", "accessibilityValue"].compactMap {
                PolishRound2Tests.accessibilityValue(element, $0) as? String
            }
        }.joined(separator: "\n")
    }
}
