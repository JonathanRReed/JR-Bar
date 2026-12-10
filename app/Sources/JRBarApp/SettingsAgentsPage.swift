import AppKit
import JRBarUI
import JRBarCore
import JRBarLEDS
import SwiftUI

// MARK: - Agents

enum AgentsPage {
    static let openChoices: [(value: String, label: String)] = [
        ("", "Automatic"), ("app", "Its app"), ("terminal", "Terminal"), ("vscode", "VS Code"),
    ]

    /// The providers split by whether the daemon found the agent's CLI on
    /// this Mac: the rows that can take an install, then the ones that
    /// cannot. A daemon that does not say keeps the row in the first list.
    nonisolated static func partition(_ providers: [String],
                                      detected: (String) -> Bool?) -> (found: [String], missing: [String]) {
        (providers.filter { detected($0) != false }, providers.filter { detected($0) == false })
    }

}

/// Provider settings for how long an unanswered ask stays open.
struct AgentsAdvanced: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingGroup("Ask lifetime") {
            SettingNumberField(store, SettingsFormRows.mayBeStaleAfter.title, subtitle: AskLifetimeCopy.staleSubtitle,
                               path: SettingsFormRows.mayBeStaleAfter.path, in: 0.25...168, default: 6, unit: "h")
            SettingNumberField(store, SettingsFormRows.expireUnansweredAfter.title, subtitle: AskLifetimeCopy.expireSubtitle,
                               path: SettingsFormRows.expireUnansweredAfter.path, in: 1...90, default: 7, unit: "days")
        }
    }
}

struct AgentRow: View {
    @Bindable var store: SettingsStore
    let provider: String
    /// What `hooks_doctor` found for this provider, when it has said.
    var doctor: HooksDoctorEntry? = nil
    var showsActions = true

    private var style: ProviderStyle { store.providerStyle(provider) }
    private var status: String? { store.hookStatus(provider) }

    var statusWord: String {
        store.isLive ? HookStatus(status).word : store.core.serviceHeadline
    }

    var statusColor: Color {
        store.isLive ? HookStatus(status).tone.color : Tone.neutral.color
    }

    private var busy: Bool { store.hookBusy.contains(provider) }
    private var cliMissing: Bool { store.hookDetected(provider) == false }
    private var canInstall: Bool { store.isLive && !cliMissing && !busy }

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            ProviderTile(style: style, size: 24)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(style.name)
                    Circle().fill(statusColor).frame(width: 6, height: 6)
                    Text(statusWord)
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.callout)
                        .lineLimit(1)
                }
                statusLine
                if !cliMissing, ProviderUpdateWords.hasUpdater(provider) {
                    ProviderUpdateLine(store: store, provider: provider, version: doctor?.version,
                                       versionShownAbove: versionShownByStatusLine)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if busy {
                DelayedWait(size: 12)
            } else if showsActions, status == "missing", !cliMissing {
                // Not hooked yet: the one thing to do, in reach.
                Button("Install") { store.installHooks(provider) }
                    .controlSize(.small)
                    .disabled(!canInstall)
            }
            if showsActions { actions }
        }
        .padding(.vertical, 1)
    }

    /// The doctor's line is what `statusLine` shows when no click note and no
    /// repair is in the way, and it already carries the CLI's version.
    private var versionShownByStatusLine: Bool {
        guard store.hookNotes[provider] == nil, let doctor, HooksDoctor.repairReason(doctor) == nil else { return false }
        return HooksDoctor.lineShowsVersion(doctor)
    }

    /// The full-width line under the name — the last click's answer, the
    /// hook doctor's repair with its button, or its plain report — wrapping
    /// to two lines rather than cutting the doctor off mid-word.
    @ViewBuilder
    private var statusLine: some View {
        if let note = store.hookNotes[provider] {
            // The reply's own words, where the click happened.
            Text(note.text)
                .foregroundStyle(note.isError ? Tone.failure.textColor : JRBarTokens.Ink.secondary)
                .jrbarType(.caption)
                .lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)
                .transition(.opacity)
        } else if let doctor, let reason = HooksDoctor.repairReason(doctor) {
            // Something to fix, and the fix beside it.
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(reason) // jrbar-token-exception: HooksDoctor.repairReason returns a sentence
                    .foregroundStyle(Tone.neutral.textColor)
                    .jrbarType(.caption)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                if showsActions {
                    Button("Repair") { store.installHooks(provider) }
                        .buttonStyle(.link)
                        .jrbarType(.caption)
                        .disabled(!canInstall)
                        .help("Reinstall \(style.name)'s hooks the way JR-Bar writes them today")
                }
            }
        } else if let doctor, let line = HooksDoctor.line(doctor) {
            Text(line)
                .foregroundStyle(JRBarTokens.Ink.tertiary)
                .jrbarType(.caption)
                .lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)
                .help("From the background service's hook doctor")
        }
    }

    /// Hook actions share one menu. Click behavior has its own row in provider details.
    private var actions: some View {
        Menu {
            Button(status == "ok" ? "Reinstall Hooks" : "Install Hooks") { store.installHooks(provider) }
                .disabled(!canInstall)
            Button("Remove Hooks") { store.requestIntegrationRemoval(provider) }
                .disabled(!store.isLive || status == "missing" || busy)
        } label: {
            Image(systemName: "ellipsis.circle")
                .accessibilityLabel("\(style.name) hooks")
        }
        .help("Install or remove \(style.name)'s hooks")
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .help(cliMissing
              ? "No \(style.name) CLI found in ~/.local/bin, /opt/homebrew/bin or /usr/local/bin"
              : "Hooks, and what a click on one of \(style.name)'s sessions opens")
        .accessibilityLabel("\(style.name) options")
    }
}

// MARK: - Usage

/// What Usage keeps behind its Advanced disclosure: other sources for the
/// numbers, outage checks and how long samples are kept.
struct UsageAdvanced: View {
    @Bindable var store: SettingsStore

    var body: some View {
        UsageExtrasSections(store: store)
    }
}

/// The words under the Usage page's "Provider status pages" switch, shared
/// with the Settings search index so the two can never disagree. The hosts
/// are named because turning this on is what lets JR-Bar contact them.
enum ProviderStatusPagesCopy {
    nonisolated static let subtitle = "Checks status.anthropic.com, status.openai.com and status.cursor.com every 10 minutes for incidents. Off by default; nothing is contacted until you turn it on."
}

/// The words under Agents' "Check for agent updates" switch, shared with the
/// Settings search index. The host is named because turning this on is what
/// lets JR-Bar contact it.
enum ProviderUpdateChecksCopy {
    nonisolated static let subtitle = "Asks registry.npmjs.org for the newest version of each installed agent every 6 hours, so a row can say an update is available. Off by default; nothing is contacted until you turn it on."
}

enum AskLifetimeCopy {
    nonisolated static let staleSubtitle = "An ask this old, from a session silent for as long, is marked \u{201C}may be stale\u{201D} with its age and offers Dismiss. It stays an ask."
    nonisolated static let expireSubtitle = "A stale ask this old, with no running agent behind it, is closed and recorded in History as expired unanswered. A running agent keeps it."
}

/// The words under the Agents page's "Sub-agent asks" switch, shared with
/// the Settings search index so the two can never disagree.
enum SubagentAsksCopy {
    nonisolated static let subtitle = "The agent still shows its own prompt."
}

struct SettingsAgentsPage: View {
    let store: SettingsStore

    var body: some View {
        SettingsProvidersPage(store: store)
        SettingGroup("Asks") {
            SettingToggle(store, SettingsFormRows.alertMeForSubAgentAsks.title, subtitle: SubagentAsksCopy.subtitle,
                          path: SettingsFormRows.alertMeForSubAgentAsks.path)
            SettingsRow(SettingsFormRows.demoAsk.title) {
                Button("Try a Demo Ask") { DemoAskStore.shared.tryIt() }
            }
        }
        SettingGroup("Usage") {
            ClaudePlanLimitsRow(store: store)
            SettingToggle(store, SettingsFormRows.keepTokenHistory.title, path: SettingsFormRows.keepTokenHistory.path, default: true)
            SettingToggle(store, SettingsFormRows.checkForAgentUpdates.title, subtitle: ProviderUpdateChecksCopy.subtitle,
                          path: SettingsFormRows.checkForAgentUpdates.path)
        }
        .onChange(of: store.values.bool("provider_update_checks_enabled") ?? false) { _, on in
            if on { store.core.checkProviderUpdates() }
        }
    }
}

struct SettingsUsageOptions: View {
    let store: SettingsStore
    var body: some View {
        SettingGroup("Usage") {
            SettingsNavigationRow(SettingsFormRows.usageCenter.title) { store.onOpenUsageCenter?() }
            SettingPicker(store, SettingsFormRows.leadWith.title, path: SettingsFormRows.leadWith.path, options: [
                ("tokens", "Tokens"), ("cost", "Cost"),
            ], default: "tokens", segmented: true)
            SettingPicker(store, SettingsFormRows.runOutTime.title, path: SettingsFormRows.runOutTime.path, options: [
                ("time_left", "Time left"), ("clock", "Clock time"),
            ], default: "time_left", segmented: true)
            Provided(store, "usage_graph_providers") {
                MultiSelectMenu(store, SettingsFormRows.graphProviders.title, path: "usage_graph_providers",
                                options: SettingsKey.providers.map { ($0, ProviderStyle.style(for: $0).name) })
            }
            SettingIntPicker(store, SettingsFormRows.graphRange.title, path: SettingsFormRows.graphRange.path, options: [
                (7, "7 days"), (30, "30 days"), (90, "90 days"), (365, "A year"),
            ], default: 7)
        }
    }
}

struct ClaudePlanLimitsRow: View {
    let store: SettingsStore
    var body: some View {
        Provided(store, "claude_plan_limits_enabled") {
            SettingsRow(SettingsFormRows.claudePlanLimits.title, subtitle: "Reads official quota windows from Anthropic after you turn it on.") {
                Toggle(SettingsFormRows.claudePlanLimits.title, isOn: Binding(
                    get: { store.values.bool("claude_plan_limits_enabled") ?? false },
                    set: { store.setClaudePlanLimits($0) }
                )).labelsHidden().toggleStyle(.switch)
                    .settingControl("claude_plan_limits_consent_version")
            }
        }
    }
}
