import JRBarUI
import JRBarCore
import SwiftUI

// What Settings says about the settings seal (SettingsSeal.swift): a banner
// above every page when something needs a person, and Advanced › Protection.

/// The banner's content for one notice, with no model behind it, so a picture
/// of it needs only these facts.
struct SettingsSealNoticeCard: View {
    let notice: SettingsSealNotice
    var working = false
    var onKeep: () -> Void = {}
    var onDiscard: () -> Void = {}
    var onRetry: () -> Void = {}

    private var symbol: String {
        switch notice {
        case .ignoredChange: return "lock.trianglebadge.exclamationmark.fill"
        case .keychainUnavailable: return "key.fill"
        case .notSealed: return "lock.open.fill"
        }
    }

    var body: some View {
        StatusBanner(notice.title, detail: notice.detail) {
            HStack(spacing: SettingsMetrics.s) {
                switch notice {
                case .ignoredChange(_, let canKeep):
                    Button("Discard change", action: onDiscard)
                    if canKeep { Button("Keep change", action: onKeep) }
                case .keychainUnavailable: Button("Try again", action: onRetry)
                case .notSealed: Button("Protect now", action: onDiscard)
                }
            }.fixedSize(horizontal: true, vertical: false).disabled(working)
        }
    }
}

/// The banner at the top of every Settings page.
struct SettingsSealBanner: View {
    let seal: SettingsSealCoordinator
    var showsResult = true

    var body: some View {
        if let notice = seal.notice {
            SettingsSealNoticeCard(
                notice: notice,
                working: seal.working,
                onKeep: { Task { await seal.keepChange() } },
                onDiscard: { Task { await seal.resetProtection() } },
                onRetry: { Task { await seal.tryKeychainAgain() } }
            )
        }
        if showsResult, let result = seal.result {
            SettingsSealResultBanner(result: result, dismiss: seal.dismissResult)
        }
    }
}

struct SettingsSealResultBanner: View {
    let result: SettingsSealCoordinator.ActionResult
    let dismiss: () -> Void

    var banner: StatusBanner<Button<Text>> {
        StatusBanner(result.line, kind: result.succeeded ? .information : .failure, detail: result.recovery) {
            Button("Dismiss", action: dismiss)
        }
    }

    var body: some View { banner }
}

/// Beside the usage switches: a switch turned on outside the app (the `jrbar`
/// command, a hand edit) is held back by the seal and stays off until a
/// person keeps it here. The banner at the top of Settings says the same,
/// but it scrolls away from the switch it is about.
struct UsageConsentHeldNotice: View {
    let seal: SettingsSealCoordinator?

    static let message = "A usage switch was turned on outside JR-Bar"
    static let detail = "It stays off until you keep it, for example after `jrbar providers usage … on`. Keep it only if you made the change yourself."
    /// Other protected changes are held too: the buttons here would act on
    /// them as well, so the choice is made in the banner that lists them all.
    static let sharedDetail = "Other protected settings were changed outside JR-Bar too. Review them all in the banner at the top of Settings before you keep any."

    var body: some View {
        if let seal, let status = seal.status, status.ignoredUsageConsentChange {
            if status.onlyUsageConsentChange {
                StatusBanner(Self.message, kind: .attention, detail: Self.detail) {
                    HStack(spacing: SettingsMetrics.s) {
                        Button("Discard change") { Task { await seal.resetProtection(place: .providerUsage) } }
                        if status.canKeep {
                            Button("Keep change") {
                                Task { await seal.keepChange(keys: [SettingsSealStatus.usageConsentKey], place: .providerUsage) }
                            }
                        }
                    }
                    .fixedSize(horizontal: true, vertical: false)
                    .disabled(seal.working)
                }
            } else {
                StatusBanner(Self.message, kind: .attention, detail: Self.sharedDetail)
            }
        }
        if let seal, let result = seal.result, result.place == .providerUsage {
            SettingsSealResultBanner(result: result, dismiss: seal.dismissResult)
        }
    }
}

/// Advanced › Protected settings: whether the seal holds, and the way to seal again.
struct SettingsSealGroup: View {
    @Bindable var seal: SettingsSealCoordinator
    let isLive: Bool

    var body: some View {
        SettingGroup(
            note: "The settings that switch on answering from the status server, a webhook, cloud ingest, remote peers or a program JR-Bar runs are protected with a key only JR-Bar can read from your Keychain. Editing them in the settings file by hand changes nothing, and JR-Bar tells you it was ignored."
        ) {
            SettingRow("Protect", subtitle: seal.stateWord) {
                Button("Reset protection…") { seal.confirmingReset = true }
                    .disabled(!isLive || seal.working)
            }
        } header: {
            Text("Protected settings")
        }
        .confirmationDialog("Reset protection?", isPresented: WindowPresenter.presentation($seal.confirmingReset), titleVisibility: .visible) {
            Button("Reset protection") { Task { await seal.resetProtection(place: .advanced) } }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Keep the current protected settings and discard ignored changes made outside JR-Bar.")
        }
        if let result = seal.result, result.place == .advanced {
            SettingsSealResultBanner(result: result, dismiss: seal.dismissResult)
        }
    }
}
