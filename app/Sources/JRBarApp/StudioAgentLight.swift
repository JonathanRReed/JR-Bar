import JRBarCore
import JRBarUI
import SwiftUI

/// The change the person just made, so the page can say what it replaced
/// and put it back.
struct LightSwap: Equatable {
    let agent: String
    let effect: String
    let previous: String
    /// What settings held before: nil when nobody had chosen for this agent.
    let chosen: String?
    let parameters: [String: JSONValue]
}

/// Choosing a light for one agent: whose light the page shows, why it
/// plays, and the one click that changes it.
extension EffectStudioStore {
    /// Agents seen on this Mac; every one JR-Bar knows when none has been.
    var lightAgents: [String] {
        let targets = providerTargets.filter { $0.id != "t3code" }
        let seen = targets.filter(\.live)
        return (seen.isEmpty ? targets : seen).map(\.id)
    }

    /// The agent the page is about: the one picked, else the one at work.
    var lightAgent: String {
        agent ?? lightsStudio.liveStrip?.providers?.first?.provider ?? lightAgents.first ?? "claude"
    }

    /// Fixes the page on the agent at work once the light plan has said who
    /// that is. A later change of agent then never moves the page.
    func settleAgent() {
        guard agent == nil, lightsStudio.plan != nil else { return }
        agent = lightAgent
        drawSelected()
    }

    func chooseAgent(_ provider: String) {
        agent = provider
        selectedID = nil
        drawSelected()
    }

    func name(ofAgent provider: String) -> String { ProviderStyle.style(for: provider).name }

    func label(ofEffect id: String) -> String { catalog?.effect(id)?.label ?? id }

    /// The animation settings hold for `provider`; nil when nobody chose.
    private func chosenMotion(of provider: String) -> String? {
        lightsStudio.settings.values.string(SettingsPath("colors.provider_animation.\(provider)"))
    }

    /// The animation `provider` works in: a change on its way, the chosen
    /// one, else the one it comes with.
    func motion(of provider: String) -> String {
        pendingProviderMotion(provider) ?? chosenMotion(of: provider) ?? lightsStudio.providerDefaults[provider] ?? "auto"
    }

    /// The values that animation plays with.
    func motionParameters(of provider: String) -> [String: JSONValue] {
        let motion = motion(of: provider)
        let effect = catalog?.effect(motion).flatMap { $0.id == "auto" ? nil : $0 }
        if let pending = pendingProviderParameters(provider) { return effect?.normalizedParameters(pending) ?? pending }
        let row = assignments?.assignment(scope: .provider, targetID: provider)
        let stored = row?.effectID == motion ? row?.parameters : nil
        let table = lightsStudio.settings.values.object("colors.provider_animation_parameters")
        let playback = table.map { $0[provider]?.objectValue ?? [:] }
        guard let effect else { return playback ?? stored ?? [:] }
        return Self.providerParameters(effect, assignment: stored ?? [:], playback: playback)
    }

    // MARK: One click, and back

    /// Whether the button has anything to do: another light, or changed
    /// values for the one the agent has.
    func canUse(_ effect: EffectDefinition) -> Bool {
        isLive && effect.isAgentLight && (motion(of: lightAgent) != effect.id || hasUnsavedEdits(effect))
    }

    @discardableResult
    func use(_ effect: EffectDefinition) -> Task<Void, Never>? {
        guard canUse(effect) else { return nil }
        let provider = lightAgent
        let previous = motion(of: provider)
        lastSwap = LightSwap(agent: provider, effect: effect.id, previous: previous,
                             chosen: pendingProviderMotion(provider) ?? chosenMotion(of: provider),
                             parameters: motionParameters(of: provider))
        agent = provider
        selectedID = effect.id
        return saveProvider(provider, effect: effect, parameters: Self.loopingDraft(values(for: effect), for: effect))
    }

    /// The change the page can still undo: nil once the agent plays
    /// something else, or the save was refused.
    var undoableSwap: LightSwap? {
        lastSwap.flatMap { $0.agent == lightAgent && motion(of: $0.agent) == $0.effect ? $0 : nil }
    }

    @discardableResult
    func undoSwap() -> Task<Void, Never>? {
        guard let swap = undoableSwap else { return nil }
        // An effect whose pack is gone cannot come back; the agent's own
        // light is the honest one to return to.
        let before = swap.chosen.flatMap { catalog?.effect($0) }
        lastSwap = nil
        clearEdits(of: swap.effect)
        selectedID = nil
        return saveProvider(swap.agent, effect: before, parameters: before == nil ? [:] : swap.parameters)
    }

    func sentence(for swap: LightSwap) -> String {
        let name = name(ofAgent: swap.agent)
        if swap.effect == swap.previous { return "\(name) now plays your changes to \(label(ofEffect: swap.effect))." }
        return "\(name) now plays \(label(ofEffect: swap.effect)) instead of \(label(ofEffect: swap.previous))."
    }

    // MARK: Why this light

    /// What plays now and why, in one line; nil until the light plan arrives.
    var playingLine: String? {
        guard let light = lightsStudio.liveStrip else { return lightsStudio.planFailure }
        let agents = light.providers ?? []
        let names = agents.map { name(ofAgent: $0.provider) }.formatted(.list(type: .and).locale(Locale(identifier: "en_US")))
        let one = agents.count == 1
        switch light.played {
        case "ask" where !agents.isEmpty:
            return "\(names) \(one ? "needs" : "need") you. An ask always plays its own light."
        case "done" where one: return "\(names) has finished. No agent is working."
        case "failed" where one: return "\(names) failed. A failure always plays its own light."
        case "off", "idle", "status": return "Nothing is playing. No agent is working."
        default: break
        }
        guard let first = agents.first else { return "Nothing is playing. No agent is working." }
        guard one else {
            // The mix holds still under these two, so say who is at work first.
            let still = light.played == "color_blend" || light.played == "classic"
            return still ? "\(names) are working. \(light.reason)" : light.reason
        }
        let working = "\(names) is working."
        guard chosenMotion(of: first.provider) != nil else {
            return "\(working) You have not chosen a light for \(names), so it plays \(label(ofEffect: first.animation))."
        }
        if light.played != first.animation {
            return "\(working) You chose \(label(ofEffect: first.animation)), which cannot play at this speed, so \(label(ofEffect: light.played)) plays."
        }
        return "\(working) You chose \(label(ofEffect: first.animation)) for \(names)."
    }
}

/// The top of the effects page: what plays and why, whose light is being
/// chosen, and what the last click changed.
struct StudioAgentHeader: View {
    @Bindable var store: EffectStudioStore

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.md) {
            if let line = store.playingLine {
                Text(line).jrbarType(.headline).fixedSize(horizontal: false, vertical: true)
            }
            WrapRow(spacing: JRBarTokens.Space.sm, lineSpacing: JRBarTokens.Space.sm) {
                ForEach(store.lightAgents, id: \.self) { provider in
                    StudioAgentButton(store: store, provider: provider)
                }
            }
            if let swap = store.undoableSwap {
                HStack(spacing: JRBarTokens.Space.sm) {
                    Text(store.sentence(for: swap))
                    Button("Undo") { store.undoSwap() }
                        .keyboardShortcut("z", modifiers: .command)
                        .controlSize(.small)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(JRBarTokens.Space.lg)
    }
}

private struct StudioAgentButton: View {
    @Bindable var store: EffectStudioStore
    let provider: String

    private var chosen: Bool { store.lightAgent == provider }

    var body: some View {
        let name = store.name(ofAgent: provider)
        let light = store.label(ofEffect: store.motion(of: provider))
        Button { store.chooseAgent(provider) } label: {
            HStack(spacing: JRBarTokens.Space.sm) {
                ProviderLogoTile(provider: provider, size: 24,
                                 accent: store.lightsStudio.settings.providerStyle(provider).accent)
                VStack(alignment: .leading, spacing: 0) {
                    Text(name).fontWeight(chosen ? .semibold : .regular)
                    Text(light).foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption)
                }
            }
            .padding(.horizontal, JRBarTokens.Space.md)
            .padding(.vertical, JRBarTokens.Space.sm)
            .background(chosen ? AnyShapeStyle(.tint.opacity(0.18)) : AnyShapeStyle(JRBarTokens.Ink.fill),
                        in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.control, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(name), \(light)")
        .accessibilityAddTraits(chosen ? .isSelected : [])
        .help("Choose a light for \(name)")
    }
}
