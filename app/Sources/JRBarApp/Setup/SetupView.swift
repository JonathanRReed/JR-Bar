import AppKit
import JRBarUI
import JRBarCore
import ServiceManagement
import SwiftUI

/// The first-run walkthrough.
struct SetupView: View {
    @Bindable var store: SetupStore

    @Environment(\.accessibilityReduceMotion) private var reduced

    var body: some View {
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
                ForEach(SetupStore.Step.allCases) { step in
                    HStack(spacing: JRBarTokens.Space.sm) {
                        ZStack {
                            Circle().fill(step == store.step ? JRBarTokens.Ink.accent : JRBarTokens.Ink.fill)
                                .frame(width: 24, height: 24)
                            if store.completedSteps.contains(step) {
                                Image(systemName: "checkmark").foregroundStyle(JRBarTokens.Ink.doneText)
                            } else {
                                Text("\(step.index + 1)").foregroundStyle(step == store.step ? Color.white : JRBarTokens.Ink.secondary)
                            }
                        }
                        VStack(alignment: .leading, spacing: 2) {
                            Text(step.navigationTitle).font(JRBarTokens.TypeStyle.headline.font)
                        }
                        Spacer(minLength: 0)
                    }
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(step.navigationTitle)
                    .accessibilityValue(store.completedSteps.contains(step) ? "Done" : step == store.step ? "Current" : "Upcoming")
                }
                Spacer()
            }
            .padding(JRBarTokens.Space.lg).frame(width: 176)
            .background(JRBarTokens.Ink.fill)
            Divider()
            VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 4) {
                Text(store.title)
                    .font(JRBarTokens.TypeStyle.title1.font)
                if !store.subtitle.isEmpty {
                    Text(store.subtitle)
                        .font(JRBarTokens.TypeStyle.body.font)
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 24)
            .padding(.top, 24)
            .padding(.bottom, 12)

            Group {
                switch store.step {
                case .agents: SetupAgentsStep(store: store)
                case .permissions: SetupPermissionsStep(store: store)
                case .done: SetupDoneStep(store: store)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            .id(store.step)
            .transition(.opacity)
            .animation(PanelMotion.crossfade(reduced: reduced), value: store.step)

            if let failure = store.persistenceFailure {
                Label {
                    Text(failure)
                } icon: {
                    Image(systemName: "exclamationmark.triangle")
                        .foregroundStyle(Tone.failure.textColor)
                }
                    .foregroundStyle(.primary)
                    .jrbarType(.caption)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 24)
                    .padding(.bottom, 10)
                    .accessibilityElement(children: .combine)
            }
            footer
            }
        }
        .frame(width: SetupWindowController.contentSize.width,
               height: SetupWindowController.contentSize.height)
    }

    /// The available navigation for this step.
    private var footer: some View {
        HStack(spacing: 12) {
            Spacer()
            if store.canGoBack {
                Button("Back") { store.goBack() }.keyboardShortcut("[", modifiers: .command)
            }
            if store.canSkip {
                Button("Skip") { store.skip() }
            }
            if store.step == .done {
                Button("Open toys") { store.finishToToys() }
            }
            Button(store.nextTitle) { store.goNext() }
                .keyboardShortcut(.defaultAction)
                .buttonStyle(.borderedProminent)
        }
        .controlSize(.regular)
        .padding(.horizontal, 24)
        .padding(.bottom, 20)
    }
}

// MARK: - Agents

/// The agents found on this Mac, each with one Connect.
struct SetupAgentsStep: View {
    @Bindable var store: SetupStore

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let notice = store.offlineNotice {
                // Nothing about what was found is true while the service is
                // stopped, so the step says that and offers the way back.
                ServiceStoppedBanner(notice: notice.adding("Hooks and usage choices wait for it."),
                                     restart: store.onRestartService)
                    .padding(.bottom, 10)
            } else if !store.monitorLive {
                Label("\(MonitorWords.starting) Hooks and usage choices wait for it.",
                      systemImage: "bolt.horizontal.circle")
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.bottom, 10)
            }
            if store.monitorLive, store.loadingUsageOffers {
                Text("Reading usage choices…")
                    .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.callout)
                    .padding(.bottom, 10)
            }
            if store.monitorLive, let failure = store.usageOffersFailure {
                HStack(alignment: .top, spacing: 10) {
                    Label(failure, systemImage: "exclamationmark.triangle")
                        .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.callout)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer()
                    Button("Retry") { _ = Task { await store.refreshUsageOffers() } }
                        .controlSize(.small)
                        .disabled(store.loadingUsageOffers)
                }
                .padding(.bottom, 10)
            }
            if store.monitorLive {
                Text("Other agents are available in \(SettingsPageNames.path(SettingsPageNames.agents)).")
                    .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.secondary)
            }
            if !store.monitorLive {
                // The banner above says why the list is not here.
                EmptyView()
            } else if store.installedAgentRows.isEmpty {
                Text("No agents found on this Mac.")
                    .foregroundStyle(JRBarTokens.Ink.tertiary)
                    .jrbarType(.callout)
            } else {
                SnapshotScrollView {
                    VStack(spacing: 0) {
                        ForEach(store.installedAgentRows) { agent in
                            SetupAgentRow(store: store, agent: agent)
                            if agent.id != store.installedAgentRows.last?.id {
                                Divider().opacity(0.5)
                            }
                        }
                    }
                }
            }
        }
        .padding(.horizontal, 24)
        .onChange(of: store.usageOfferRefreshKey) { _, key in
            if key != nil { _ = Task { await store.refreshUsageOffers() } }
        }
    }
}

struct SetupAgentRow: View {
    @Bindable var store: SetupStore
    let agent: SetupAgent

    private var statusColor: Color {
        store.monitorLive ? HookStatus(agent.hookStatus).tone.color : Tone.neutral.color
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            hookRow
            if let offer = store.usageOffer(for: agent.id) {
                SetupUsageOfferView(store: store, offer: offer)
            }
        }
        .padding(.vertical, 6)
    }

    private var hookRow: some View {
        HStack(spacing: 10) {
            ProviderTile(style: ProviderStyle.style(for: agent.id), size: 24)
            VStack(alignment: .leading, spacing: 1) {
                Text(agent.name)
                HStack(spacing: 5) {
                    Circle().fill(statusColor).frame(width: 6, height: 6)
                    Text(agent.statusWord(monitorLive: store.monitorLive, service: store.serviceHeadline))
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.callout)
                        .lineLimit(1)
                        .fixedSize(horizontal: true, vertical: false)
                    if agent.detected == false {
                        Text("· CLI not found")
                            .foregroundStyle(JRBarTokens.Ink.tertiary)
                            .jrbarType(.caption)
                            .lineLimit(1)
                            .fixedSize(horizontal: true, vertical: false)
                    }
                }
                // The reply's own words, where the click happened.
                if let note = store.hookNotes[agent.id] {
                    Text(note.text)
                        .foregroundStyle(note.isError ? Tone.failure.textColor : JRBarTokens.Ink.secondary)
                        .jrbarType(.caption)
                        .lineLimit(1)
                        .transition(.opacity)
                }
            }
            Spacer()
            connection
                .controlSize(.small)
                .disabled(!store.canInstall(agent))
                .help(agent.detected == false ? "\(agent.name) was not found on this Mac"
                    : "Adds JR-Bar's hook to \(agent.name)")
        }
    }
}

extension SetupAgentRow {
    @ViewBuilder private var connection: some View {
        if store.hookBusy.contains(agent.id) {
            DelayedWait(size: 12) { Text("Connect") }
        } else if agent.isConnected {
            Menu("Connected") {
                Button("Reconnect") { store.installHooks(for: agent.id) }
            }
            .fixedSize()
            .accessibilityLabel("\(agent.name), connected")
        } else {
            Button("Connect") { store.installHooks(for: agent.id) }
                .accessibilityLabel("Connect \(agent.name)")
        }
    }
}

/// "Show Claude usage?" with the daemon's sentence about exactly what is
/// asked, of whom, with whose sign-in — and one answer per provider, never
/// an all-or-nothing. "Not now" asks nothing and sends nothing.
struct SetupUsageOfferView: View {
    @Bindable var store: SetupStore
    let offer: SetupUsageOffer

    private var busy: Bool { store.usageBusy.contains(offer.id) }
    private var declined: Bool { store.usageChoices[offer.id] == .notNow }

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(offer.question)
                .jrbarType(.callout).fontWeight(.medium)
            Text(offer.summary)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                if offer.isOn {
                    Label("On", systemImage: "checkmark.circle.fill")
                        .foregroundStyle(Tone.done.textColor)
                        .jrbarType(.caption).fontWeight(.semibold)
                    Button("Turn off") { store.turnOffUsage(for: offer.id) }
                        .buttonStyle(.link)
                        .jrbarType(.caption)
                        .disabled(busy || !store.monitorLive)
                        .accessibilityLabel("Turn off \(offer.name) usage")
                } else {
                    Button("Turn on") { store.turnOnUsage(for: offer.id) }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                        .disabled(busy || !store.monitorLive)
                        .accessibilityLabel("Turn on \(offer.name) usage")
                    Button("Not now") { store.declineUsage(for: offer.id) }
                        .controlSize(.small)
                        .disabled(busy)
                    Text(declined ? "Off. \(SettingsPageNames.path(SettingsPageNames.agents)) turns it on any time."
                        : "Off until you turn it on.")
                        .foregroundStyle(JRBarTokens.Ink.tertiary)
                        .jrbarType(.caption)
                }
                if busy { DelayedWait(size: 12) }
            }
            if let note = store.usageNotes[offer.id] {
                Text(note.text)
                    .foregroundStyle(note.isError ? Tone.failure.textColor : JRBarTokens.Ink.secondary)
                    .jrbarType(.caption)
                    .lineLimit(2)
            }
        }
        .padding(.leading, 34)
        .accessibilityElement(children: .contain)
    }
}

// MARK: - Permissions

struct SetupPermissionsStep: View {
    @Bindable var store: SetupStore

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.md) {
            if let settings = store.settings {
                SetupKeepRunningRow(store: store, settings: settings)
                Divider()
            }
            SetupPermissionRow(store: store, permission: .notifications)
        }
        .padding(.horizontal, JRBarTokens.Space.xxl)
        .onAppear { _ = store.startPermissionUpdates() }
        .onDisappear { store.stopPermissionUpdates() }
    }
}

/// "Keep JR-Bar running?": nothing is registered with macOS until "Yes".
struct SetupKeepRunningRow: View {
    @Bindable var store: SetupStore
    @Bindable var settings: SettingsStore

    private var login: LoginItemState { settings.loginItemState }

    private var note: String? {
        if let error = settings.launchAtLoginError { return error }
        if login == .requiresApproval { return "macOS needs your OK in System Settings › General › Login Items." }
        if store.keepRunningDeclined, !login.isRequested {
            return "Off. \(SettingsPageNames.path(SettingsPageNames.general)) turns it on any time."
        }
        return nil
    }

    var body: some View {
        HStack(alignment: .center, spacing: 12) {
            Image(systemName: "power")
                .font(JRBarTokens.TypeStyle.title3.font)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .frame(width: 24, alignment: .center)
            VStack(alignment: .leading, spacing: 2) {
                Text("Keep JR-Bar running?")
                Text("It opens when you log in, and again if it crashes. If you quit it, it stays closed.")
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                if let note {
                    Text(note)
                        .foregroundStyle(settings.launchAtLoginError == nil ? JRBarTokens.Ink.secondary : Tone.failure.textColor)
                        .jrbarType(.caption)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 8)
            answer.controlSize(.small).disabled(settings.launchAtLoginBusy)
        }
        .padding(.vertical, 7)
    }

    @ViewBuilder private var answer: some View {
        if login == .requiresApproval {
            Button("Open Login Items") { SMAppService.openSystemSettingsLoginItems() }
        } else if login.isEnabled {
            Label("On", systemImage: "checkmark.circle.fill")
                .foregroundStyle(Tone.done.textColor)
                .jrbarType(.caption).fontWeight(.semibold)
            Button("Turn off") { store.answerKeepRunning(false) }
                .accessibilityLabel("Stop keeping JR-Bar running")
        } else {
            if !store.keepRunningDeclined {
                Button("Not now") { store.answerKeepRunning(false) }
            }
            Button("Yes") { store.answerKeepRunning(true) }
                .accessibilityLabel("Yes, keep JR-Bar running")
        }
    }
}

struct SetupPermissionRow: View {
    @Bindable var store: SetupStore
    let permission: SetupPermission

    private var status: SetupPermissionStatus { store.status(of: permission) }

    private var dotColor: Color {
        switch status {
        case .granted: return Tone.done.color
        case .needed, .denied, .restricted, .writeOnly: return Tone.neutral.color
        case .unavailable, .unknown: return Color(nsColor: .tertiaryLabelColor)
        }
    }

    var body: some View {
        HStack(alignment: .center, spacing: 12) {
            Image(systemName: permission.symbol)
                .font(JRBarTokens.TypeStyle.title3.font)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .frame(width: 24, alignment: .center)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(permission.title)
                    Circle().fill(dotColor).frame(width: 6, height: 6)
                    Text(status.word)
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.caption)
                }
                Text(permission.enables)
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.callout)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
            if let action = permission.action(for: status) {
                Button(store.permissionBusy.contains(permission) ? "Waiting…" : action.title) {
                    store.act(on: permission)
                }
                    .controlSize(.small)
                    .disabled(store.permissionBusy.contains(permission))
                    .accessibilityLabel("\(action.title) \(permission.title)")
            }
        }
        .padding(.vertical, 7)
    }
}

// MARK: - Done

/// What's set and what still needs the user, as a list in a well: a
/// tile per row, green where it is done, and the word for what is left;
/// the buttons live in the footer's usual place (Open Toys beside
/// Finish).
struct SetupDoneStep: View {
    @Bindable var store: SetupStore

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(spacing: 0) {
                ForEach(Array(store.summaryRows.enumerated()), id: \.element.id) { index, row in
                    if index > 0 { Divider().padding(.leading, 54) }
                    HStack(alignment: .center, spacing: 12) {
                        Image(systemName: row.symbol)
                            .font(.system(size: JRBarTokens.TypeStyle.body.size, weight: .medium))
                            .foregroundStyle(row.ok ? Tone.done.textColor : Tone.neutral.textColor)
                            .frame(width: 30, height: 30)
                            .background(RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill((row.ok ? Tone.done.color : Tone.neutral.color).opacity(0.14)))
                        VStack(alignment: .leading, spacing: 2) {
                            Text(row.text).font(.system(size: JRBarTokens.TypeStyle.body.size, weight: .medium))
                            Text(row.detail)
                                .foregroundStyle(JRBarTokens.Ink.secondary)
                                .jrbarType(.callout)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        Spacer(minLength: 8)
                        Image(systemName: row.ok ? "checkmark.circle.fill" : row.left == nil ? "minus.circle" : "circle.dashed")
                            .font(JRBarTokens.TypeStyle.title3.font)
                            .foregroundStyle(row.ok ? Tone.done.textColor : JRBarTokens.Ink.secondary)
                            .accessibilityLabel(row.ok ? "Done" : row.left == nil ? "Off" : "Still to do")
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 10)
                }
            }
            .windowWell(padding: 0)
            SetupTryItRow(store: store)
            Spacer(minLength: 0)
            Label("The menu-bar icon opens the panel; asks land there with Approve and Deny.",
                  systemImage: "menubar.arrow.up.rectangle")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.callout)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 24)
        .padding(.bottom, 14)
    }
}

/// "Try it" on the Done step: a made-up ask on the real surfaces, so the
/// first real one is not the first time Approve and Deny are seen.
struct SetupTryItRow: View {
    @Bindable var store: SetupStore

    var body: some View {
        DemoAskTryRow { store.tryDemoAsk() }
            .windowWell(padding: 12)
    }
}
