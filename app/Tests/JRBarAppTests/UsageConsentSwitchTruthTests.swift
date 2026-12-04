import Foundation
@testable import JRBarCore
import JRBarTestSupport
import Testing
@testable import JRBarApp

/// The usage switch says on only when the daemon says the consent is
/// granted at the version it reads under, and it follows the daemon when
/// the consent changes under it (the seal held a switch back, or a held one
/// was kept or discarded).
@Suite("Usage switch follows the daemon", .serialized, .hangGuard)
@MainActor
struct UsageConsentSwitchTruthTests {
    func row(_ id: String = "codex", granted: Bool, version: Int = 1, required: Int = 1) throws -> ProviderRow {
        let data = try JSONSerialization.data(withJSONObject: [
            "id": id, "enabled": true,
            "usage_consent": [
                "granted": granted, "version": version, "required_version": required,
                "detail": "Asks example.test for your limits.",
            ],
        ])
        return try JSONDecoder().decode(ProviderRow.self, from: data)
    }

    func reading(_ id: String = "codex", reason: String?) throws -> CoreProviderUsage {
        var object: [String: Any] = ["id": id, "windows": [], "state": reason == nil ? "ready" : "needs_consent"]
        if let reason { object["reason"] = reason }
        return try JSONDecoder().decode(CoreProviderUsage.self, from: JSONSerialization.data(withJSONObject: object))
    }

    func settings(held: Bool, generation: Int) -> CoreSettings {
        let changed: JSONValue = held
            ? .object(["keys": .array([.string("provider_usage_consent")]), "at": .number(1), "can_keep": .bool(true)])
            : .null
        return CoreSettings(generation: generation, document: .object([
            "provider_display": .object(["order": .array([]), "hidden": .array([])]),
            "settings_seal": .object(["state": .string("sealed"), "changed": changed]),
        ]))
    }

    @Test func aConsentBelowTheRequiredVersionIsOffAndAsksToBeRenewed() throws {
        let stale = try row(granted: false, version: 1, required: 2)
        let never = try row(granted: false, version: 0, required: 1)
        let current = try row(granted: true, version: 1, required: 1)

        #expect(stale.usageConsent?.needsRenewal == true)
        #expect(never.usageConsent?.needsRenewal == false)
        #expect(current.usageConsent?.needsRenewal == false)
        #expect(SettingsProviderDetail.usageSubtitle(stale.usageConsent)?.hasPrefix(ProviderUsageConsent.renewalLine) == true)
        #expect(SettingsProviderDetail.usageSubtitle(never.usageConsent) == "Asks example.test for your limits.")
        #expect(SettingsProviderDetail.usageSubtitle(nil) == nil)
    }

    @Test func aDaemonThatPredatesTheRequiredVersionNeverAsksForRenewal() throws {
        let data = try JSONSerialization.data(withJSONObject: ["id": "codex", "usage_consent": ["granted": false, "version": 1]])
        let decoded = try JSONDecoder().decode(ProviderRow.self, from: data)
        #expect(decoded.usageConsent?.requiredVersion == 0)
        #expect(decoded.usageConsent?.needsRenewal == false)
    }

    @Test func aSwitchOnWhileItsReadingSaysUsageIsOffDisagrees() throws {
        let rows = try [row("codex", granted: true), row("claude", granted: true), row("grok", granted: false)]
        let usage = try [
            reading("codex", reason: CoreProviderUsage.usageOffReason),
            reading("claude", reason: nil),
            reading("grok", reason: CoreProviderUsage.usageOffReason),
        ]

        #expect(ProviderListStore.consentDisagreements(rows: rows, usage: usage) == ["codex"])
        #expect(ProviderListStore.consentDisagreements(rows: rows, usage: []).isEmpty)
    }

    @Test func aHeldUsageChangeAndItsEndBothReadTheRowsAgain() async throws {
        let core = CoreModel(socketPath: "/nonexistent-u1.sock")
        let list = ProviderListStore(core: core)
        var reads = 0
        var answer = try [row(granted: true)]
        list.readRows = { reads += 1; return answer }

        core.apply(.settings(settings(held: false, generation: 1)))
        list.synchronize()
        await list.pendingConsentRead?.value
        #expect(reads == 0)

        // `jrbar providers usage codex on` while the app protects the switch.
        answer = try [row(granted: false, version: 0)]
        core.apply(.settings(settings(held: true, generation: 2)))
        list.synchronize()
        await list.pendingConsentRead?.value
        #expect(reads == 1)
        #expect(list.rows.first?.usageConsent?.granted == false)

        // Keep change.
        answer = try [row(granted: true)]
        core.apply(.settings(settings(held: false, generation: 3)))
        list.synchronize()
        await list.pendingConsentRead?.value
        #expect(reads == 2)
        #expect(list.rows.first?.usageConsent?.granted == true)
    }

    @Test func theSealStatusNamesAHeldUsageSwitch() {
        let held = SettingsSealStatus(state: .sealed, changedKeys: ["provider_usage_consent"], canKeep: true)
        let other = SettingsSealStatus(state: .sealed, changedKeys: ["serve_enabled"], canKeep: true)
        #expect(held.ignoredUsageConsentChange)
        #expect(!other.ignoredUsageConsentChange)
        let both = SettingsSealStatus(state: .sealed, changedKeys: ["escalation_webhook_url", "provider_usage_consent"], canKeep: true)
        #expect(held.onlyUsageConsentChange)
        #expect(both.ignoredUsageConsentChange && !both.onlyUsageConsentChange)
    }
}
