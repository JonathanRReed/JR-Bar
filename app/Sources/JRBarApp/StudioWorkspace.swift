import JRBarCore
import JRBarUI
import SwiftUI

/// The Studio window: every page in the sidebar, the page beside it.
struct StudioWorkspace: View {
    @Bindable var store: EffectStudioStore
    private var lights: EffectStudioLights { store.lightsStudio }
    @Environment(\.renderSnapshot) private var snapshot

    var body: some View {
        HStack(spacing: 0) {
            sidebar
            Divider()
            VStack(spacing: 0) {
                if let line = store.mode.line {
                    StudioPageHeader(title: store.mode.label, line: line)
                }
                if store.mode.showsStage {
                    StudioStage(store: store)
                }
                StudioSearchPage(store: store) { page }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .jrbarType(.body)
        .task(id: lights.previewKey) {
            guard !snapshot else { return }
            await lights.refreshPlan()
            store.settleAgent()
            await lights.refreshPreviews()
            await lights.refreshSupportingPreviews()
        }
        .task(id: store.core.lights?.surfaces) {
            if !snapshot { await lights.refreshPlan() }
        }
    }

    private var sidebar: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.xs) {
            ForEach(EffectStudioStore.Mode.sections, id: \.title) { section in
                Text(section.title).jrbarType(.caption).foregroundStyle(JRBarTokens.Ink.secondary)
                    .padding(.horizontal, JRBarTokens.Space.sm)
                    .padding(.top, JRBarTokens.Space.md)
                    .accessibilityAddTraits(.isHeader)
                ForEach(section.pages) { mode in row(mode) }
            }
            Spacer()
        }
        .padding(JRBarTokens.Space.sm)
        .frame(width: 168)
        .background(.bar)
    }

    private func row(_ mode: EffectStudioStore.Mode) -> some View {
        let selected = store.mode == mode
        let ink = selected ? JRBarTokens.Ink.onAccent : JRBarTokens.Ink.label
        return Button { store.mode = mode } label: {
            HStack(spacing: JRBarTokens.Space.sm) {
                Image(systemName: mode.symbol).foregroundStyle(ink).frame(width: 20)
                Text(mode.label).foregroundStyle(ink)
            }
            .jrbarSidebarSelection(selected)
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    @ViewBuilder var page: some View {
        switch store.mode {
        case .effects: EffectStudioView(store: store).effectsRoom
        case .mix: StudioMixPage(store: store)
        case .moments: LightMomentsView(store: store)
        case .colours: StudioColoursPage(store: store)
        case .devices: StudioDevicesPage(store: store)
        case .scenes: StudioScenesPage(store: store)
        case .assignments: EffectAssignmentsPane(store: store)
        case .program: LEDSStudioView(store: store, model: store.ledsStudio)
        }
    }
}

/// What a page is for, in one line, at the top of it.
private struct StudioPageHeader: View {
    let title: String
    let line: String

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.xs) {
            Text(title).jrbarType(.heading).accessibilityAddTraits(.isHeader)
            Text(line).foregroundStyle(JRBarTokens.Ink.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, JRBarTokens.Space.lg)
        .padding(.top, JRBarTokens.Space.lg)
        .padding(.bottom, JRBarTokens.Space.sm)
    }
}

/// The strip as it would look with one, two or three agents working, or
/// one that needs you: a single row above the pages that change it.
struct StudioStage: View {
    @Bindable var store: EffectStudioStore
    private var lights: EffectStudioLights { store.lightsStudio }

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
            HStack(spacing: JRBarTokens.Space.lg) {
                LEDStripPreview(program: lights.program ?? "off", ledCount: 8, style: .dots,
                                dotSize: 18, spacing: 12, paused: !store.isLive, showsBackground: true)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(width: 270)
                    .accessibilityLabel("Eight LED strip preview")
                VStack(alignment: .leading, spacing: 2) {
                    Text(reason).fixedSize(horizontal: false, vertical: true) // jrbar-token-exception: The preview protocol supplies reason sentences
                    if let label { Text(label).jrbarType(.caption).foregroundStyle(JRBarTokens.Ink.secondary) }
                }
                Spacer(minLength: 0)
                Picker("Show", selection: Binding(get: { lights.scenario }, set: { lights.scenario = $0 })) {
                    ForEach(EffectStudioLights.Scenario.allCases) { Text($0.label).tag($0) }
                }
                .fixedSize()
                Button("Try on my lights", systemImage: "play.fill") { play() }
                    .disabled(lights.scenario == .live || lights.program == nil || lights.failure != nil || !store.isLive || lights.refreshing || lights.playing)
                    .help(lights.scenario == .live ? "Your lights already show this" : "Play this on your lights for 5 seconds")
            }
            ForEach(notices, id: \.self) { text in
                Label(text, systemImage: "exclamationmark.triangle").jrbarType(.caption)
                    .foregroundStyle(Tone.neutral.textColor).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(JRBarTokens.Space.md)
        .background(JRBarTokens.Ink.fill, in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.group))
        .padding(.horizontal, JRBarTokens.Space.lg)
        .padding(.vertical, JRBarTokens.Space.sm)
    }

    private var live: Bool { lights.scenario == .live }
    private var failure: String? { live ? lights.planFailure : lights.failure }

    private var reason: String {
        (live ? lights.liveStrip?.reason : lights.selectedPreview?.reason) ?? "Waiting for the background service's preview."
    }

    private var label: String? {
        if !lights.core.isLive { return "Last preview. Not connected." }
        return live ? lights.liveStrip?.cueReason : lights.selectedPreview?.label
    }

    /// What went wrong or plays differently than asked, each said once.
    private var notices: [String] {
        let played = lights.auditions.keys.sorted().flatMap { name in
            (lights.auditions[name]?.playbackWarnings ?? []).map { "\(name): \($0)" }
        }
        let shown = live ? lights.liveStrip?.playbackWarnings : lights.selectedPreview?.playbackWarnings
        var seen: Set<String> = []
        return ([failure, lights.playFailure].compactMap { $0 } + (shown ?? []) + played).filter { seen.insert($0).inserted }
    }

    private func play() {
        if store.hasHardware, !store.hardwareConsent {
            store.pendingHardwarePlay = { _ = lights.playPreview() }
            store.askingConsent = true
        } else { _ = lights.playPreview() }
    }
}
