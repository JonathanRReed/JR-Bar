import AppKit
import JRBarUI
import JRBarCore
import JRBarLEDS
import SwiftUI

enum LightingPage {
    static let scenes: [(value: String, label: String)] = [
        ("calm", "Calm"), ("focus", "Focus"), ("night", "Night"), ("demo", "Demo"), ("travel", "Travel"), ("dnd", "Do Not Disturb"),
    ]

    /// "Focus, Night and Calm" from the pack's scene ids.
    static func sceneList(_ scenes: [String]) -> String {
        let names = scenes.map { id in Self.scenes.first { $0.value == id }?.label ?? id.capitalized }
        guard names.count > 1 else { return names.first ?? "" }
        return names.dropLast().joined(separator: ", ") + " and " + (names.last ?? "")
    }
}

struct ColorVisionNote: View {
    struct Entry: Equatable {
        let id: String
        let name: String
        let path: String
        let hex: String

        /// The background service's key for this colour (`check_palette`):
        /// `agent:<provider>` or `state:<mode>`.
        var paletteKey: String? {
            if path.hasPrefix("colors.agent_colors.") { return "agent:" + id }
            if path.hasPrefix("colors.mode_colors.") { return "state:" + id }
            return nil
        }
    }

    @Bindable var store: SettingsStore
    let colors: [Entry]
    /// The other group's colours, for pairs across the two (a provider's
    /// colour against a state's). Only one note gets them, so a cross
    /// pair is named once.
    var others: [Entry] = []

    /// `check_palette`'s reply for `checkKey`, while the background service has it.
    @ViewState private var checked: (key: String, pairs: [PaletteCheck.Pair])?
    /// The pairs are behind one line until asked for.
    @ViewState private var expanded = false

    private var collisions: [ColorVision.Collision] {
        ColorVision.collisions(colors.map { (id: $0.id, hex: $0.hex) })
    }

    /// The palette as the note knows it: a new colour anywhere re-asks.
    private var checkKey: String {
        "\(store.isLive)|" + (colors + others).map { "\($0.id)=\($0.hex)" }.joined(separator: ",")
    }

    /// One close pair as the note lists it, with its nudge when there is one.
    struct NoteRow: Identifiable {
        let id: String
        let text: String
        let nudge: (entry: Entry, color: String, help: String)?
    }

    /// The background service's pairs while it has answered for this palette, else
    /// the local check's.
    private var noteRows: [NoteRow] {
        if let checked, checked.key == checkKey {
            return PaletteCheck.rows(checked.pairs, own: colors, others: others).map { row in
                NoteRow(id: row.id, text: row.text, nudge: row.nudge.map { nudge in
                    (nudge.entry, nudge.color,
                     "Sets \(nudge.entry.name) to \(nudge.color): lighter or darker, same hue, until it stands apart from every other light")
                })
            }
        }
        let entries = Dictionary(colors.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        return collisions.compactMap { collision in
            guard let first = entries[collision.first], let second = entries[collision.second] else { return nil }
            let nudge = ColorVision.nudge(second.hex, awayFrom: first.hex).map { nudged in
                (second, nudged, "Sets \(second.name) to \(nudged): the same hue, lighter or darker until every vision tells them apart")
            }
            return NoteRow(id: collision.id, text: "\(first.name) and \(second.name) look alike with \(collision.vision.name).",
                           nudge: nudge)
        }
    }

    /// "Colour vision: 2 pairs close, Review".
    static func summary(_ count: Int) -> String {
        "Colour vision: \(count) \(count == 1 ? "pair" : "pairs") close, Review"
    }

    var body: some View {
        let rows = noteRows
        Group {
            if !rows.isEmpty {
                DisclosureGroup(isExpanded: $expanded) {
                    ForEach(rows) { row in
                        pairRow(row.text) {
                            if let nudge = row.nudge {
                                Button("Nudge \(nudge.entry.name) apart") { store.set(nudge.entry.path, .string(nudge.color)) }
                                    .controlSize(.small)
                                    .disabled(!store.isProvided(nudge.entry.path))
                                    .help(nudge.help)
                            }
                        }
                    }
                } label: {
                    StatusBanner(detail: Self.summary(rows.count))
                }
            }
        }
        .task(id: checkKey) {
            let key = checkKey
            guard store.isLive,
                  let reply = try? await store.core.request("check_palette", args: ["visions": .array(PaletteCheck.visions.map(JSONValue.string))],
                                                            as: PaletteCheck.self) else { checked = nil; return }
            checked = (key, reply.pairs)
        }
    }

    private func pairRow<Trailing: View>(_ text: String, @ViewBuilder trailing: () -> Trailing) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(text)
                .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.callout)
                .fixedSize(horizontal: false, vertical: true)
            Spacer()
            trailing()
        }
    }
}

/// `check_palette`: the background service's colour-vision check of the whole
/// palette — every provider and state, the error colour as the lights
/// paint it, and a nudge that clears the moved colour from every other
/// light, not just its pair. The note prefers it to the local check
/// whenever the background service has it, so the page and the background service never
/// disagree about which colours collide; the local check answers for a
/// monitor that predates it.
struct PaletteCheck: Decodable {
    struct Suggestion: Decodable, Equatable {
        let key: String
        let color: String
    }

    struct Pair: Decodable, Equatable {
        let left: String
        let right: String
        let vision: String
        let shipped: Bool?
        let suggestion: Suggestion?
    }

    let pairs: [Pair]

    /// Every vision, tritanopia included: the page has always named a
    /// blue-blind collapse, even the one the shipped palette carries.
    static let visions = ["normal", "deuteranopia", "protanopia", "tritanopia"]

    static func visionName(_ vision: String) -> String {
        switch vision {
        case "normal": return ColorVision.typical.name
        case "protanopia": return ColorVision.protan.name
        case "deuteranopia": return ColorVision.deutan.name
        case "tritanopia": return ColorVision.tritan.name
        default: return vision
        }
    }

    struct Row: Equatable {
        let id: String
        let text: String
        let nudge: (entry: ColorVisionNote.Entry, color: String)?

        static func == (a: Row, b: Row) -> Bool {
            a.id == b.id && a.text == b.text && a.nudge?.entry == b.nudge?.entry && a.nudge?.color == b.nudge?.color
        }
    }

    /// The pairs one note names: both colours its own, or — when it is
    /// given the other group — one its own and one from there. Colours
    /// the page does not show (providers this Mac never runs) are never
    /// named.
    static func rows(_ pairs: [Pair], own: [ColorVisionNote.Entry], others: [ColorVisionNote.Entry]) -> [Row] {
        let mine = Dictionary(own.compactMap { entry in entry.paletteKey.map { ($0, entry) } }, uniquingKeysWith: { first, _ in first })
        let theirs = Dictionary(others.compactMap { entry in entry.paletteKey.map { ($0, entry) } }, uniquingKeysWith: { first, _ in first })
        return pairs.compactMap { pair in
            let left = mine[pair.left] ?? theirs[pair.left]
            let right = mine[pair.right] ?? theirs[pair.right]
            guard let left, let right, mine[pair.left] != nil || mine[pair.right] != nil else { return nil }
            let shipped = pair.shipped == true ? ": both as shipped" : ""
            let text = "\(left.name) and \(right.name) look alike with \(visionName(pair.vision))\(shipped)."
            let moved = pair.suggestion.flatMap { suggestion in
                (mine[suggestion.key] ?? theirs[suggestion.key]).map { (entry: $0, color: suggestion.color) }
            }
            return Row(id: "\(pair.left)|\(pair.right)", text: text, nudge: moved)
        }
    }
}

/// The milestone ladder as one comma-separated field. The daemon keeps
/// positive whole counts, sorted, deduplicated, at most sixteen, and
/// falls back to 10, 25, 50, 100 when nothing valid is left — the field
/// shows that same normalisation the moment it commits, so what is typed
/// is never silently different from what fires.
struct MilestoneStepsField: View {
    @Bindable var store: SettingsStore
    @ViewState private var draft = ""
    @FocusState private var focused: Bool

    private var current: [Int] {
        (store.values.array("milestone_odometer_steps") ?? []).compactMap(\.intValue)
    }
    private var currentText: String {
        (current.isEmpty ? SettingsKey.defaultMilestoneSteps : current).map(String.init).joined(separator: ", ")
    }

    var body: some View {
        Provided(store, "milestone_odometer_steps") {
            SettingsRow("Milestones", subtitle: "Finished-session counts that earn the cue. Up to sixteen.") {
                TextField("", text: Binding(get: { focused ? draft : currentText }, set: { draft = $0 }),
                          prompt: Text("10, 25, 50, 100"))
                    .labelsHidden()
                    .accessibilityLabel("Milestone steps")
                    .focused($focused)
                    .onChange(of: focused) { _, now in
                        if now { draft = currentText } else { commit() }
                    }
                    .onSubmit { commit() }
                    .textFieldStyle(.roundedBorder)
                    .monospacedDigit()
                    .frame(width: 180)
            }
        }
    }

    private func commit() {
        let steps = SettingsKey.milestoneSteps(parsing: draft)
        guard steps != current else { return }
        store.set("milestone_odometer_steps", .array(steps.map { .number(Double($0)) }))
    }
}

/// Settings › Devices & Lighting › Advanced › Auto-dim: the `auto_dim` document (`mode`, and the
/// rows of whichever mode is chosen) plus the live line from
/// `lights.auto_dim`, what the daemon read and the factor it applied.

struct ModeSwatch: View {
    @Bindable var store: SettingsStore
    let mode: String

    /// `colors.MODE_ROW_LABELS`, plus the one-liner that says what the
    /// state MEANS -- the Ask/Error pair is only useful if a person knows
    /// which is which.
    static let labels: [String: (name: String, detail: String)] = [
        "idle": ("Idle", "Nothing is running."),
        "working": ("Working", "An agent is busy."),
        "done": ("Done", "A run just finished."),
        "ask": ("Ask", "Waiting on you. A permission prompt or a question."),
        "error": ("Error", "Something broke. Nothing you type answers it."),
    ]

    static let defaults: [String: String] = [
        "idle": "#020204", "working": "#00E5FF", "done": "#00FF66",
        "ask": "#FF3A00", "error": "#B00020",
    ]

    var body: some View {
        let path = "colors.mode_colors.\(mode)"
        let fallback = Self.defaults[mode] ?? "#8E8E93"
        let hex = store.values.string(SettingsPath(path)) ?? fallback
        let label = Self.labels[mode] ?? (name: mode.capitalized, detail: "")
        HStack(spacing: 8) {
            ColorPicker("", selection: store.color(path, default: fallback), supportsOpacity: false)
                .labelsHidden()
                .accessibilityLabel("\(label.name) colour")
                .settingControl(path)
                .disabled(!store.isProvided(path))
            VStack(alignment: .leading, spacing: 4) {
                SwatchTitle(name: label.name,
                            hex: store.values.string(SettingsPath(path)) ?? (store.hasDocument ? "not provided" : fallback))
                LEDStripPreview(program: LightingPreviewPrograms.state(mode, colorHex: hex),
                                style: .band, dotSize: 6, showsBackground: true, cornerRadius: JRBarTokens.Radius.tile)
                    .frame(maxWidth: 110)
                    .accessibilityLabel("\(label.name) preview")
            }
        }
        .help(label.detail)
    }
}

/// A swatch's name with its hex beside it, on one line — the code in
/// small monospaced type, and dropped (to the tooltip) before the name
/// is ever cut short.
struct SwatchTitle: View {
    let name: String
    let hex: String

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(name)
                    .fixedSize()
                Text(hex.uppercased())
                    .font(JRBarTokens.TypeStyle.caption.font.monospaced())
                    .foregroundStyle(JRBarTokens.Ink.tertiary)
                    .fixedSize()
            }
            Text(name)
                .lineLimit(1)
                .help(hex.uppercased())
        }
    }
}

struct FadeRow: View {
    @Bindable var store: SettingsStore
    let mode: String

    var body: some View {
        let floorPath = "colors.fade_floor.\(mode)"
        let ceilingPath = "colors.fade_ceiling.\(mode)"
        Provided(store, floorPath, ceilingPath) {
            SettingsRow(mode.capitalized) {
                HStack(spacing: 10) {
                    Text("Floor").foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.callout)
                    Slider(value: store.double(floorPath, default: 0.01), in: 0...1).frame(width: 90)
                        .accessibilityLabel("\(mode.capitalized) floor")
                    ValueText(text: SettingsStore.percent(store.values.double(SettingsPath(floorPath)) ?? 0.01), width: 40)
                    Text("Ceiling").foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.callout).padding(.leading, 6)
                    Slider(value: store.double(ceilingPath, default: 0.5), in: 0...1).frame(width: 90)
                        .accessibilityLabel("\(mode.capitalized) ceiling")
                    ValueText(text: SettingsStore.percent(store.values.double(SettingsPath(ceilingPath)) ?? 0.5), width: 40)
                }
            }
        }
    }
}

// MARK: - Notifications & Focus

struct ScreenBarMotionSettings: View {
    let store: SettingsStore
    @AppStorage(ScreenBarController.stillOnCameraDefaultsKey) private var stillOnCamera = true

    var body: some View {
        SettingGroup("Screen Bar motion") {
            SettingToggle(store, SettingsFormRows.mirrorHardwareStrip.title, subtitle: "Play the strip's program on the same clock.", path: SettingsFormRows.mirrorHardwareStrip.path, default: true)
            SettingSlider(store, SettingsFormRows.phaseNudge.title, subtitle: "Shift the band's timing relative to the hardware strip.", path: SettingsFormRows.phaseNudge.path, in: -500...500,
                          step: 10, default: 0) { "\(Int(clampingFinite: $0) ?? 0) ms" }
                .disabled(!(store.values.bool("link_screen_bar_to_hardware") ?? true))
            SettingSlider(store, SettingsFormRows.minimumGlow.title, subtitle: SettingsFormRows.minimumGlow.search.subtitle, path: SettingsFormRows.minimumGlow.path, in: 0...1,
                          default: 0.25, format: SettingsStore.percent)
            SettingsRow(SettingsFormRows.holdStillOnCamera.title, subtitle: ScreenBarCameraHold.subtitle(
                cameraReadable: ScreenBarLiveStatus.shared.cameraReadable)) {
                Toggle(SettingsFormRows.holdStillOnCamera.title, isOn: $stillOnCamera).labelsHidden().toggleStyle(.switch)
                    .settingControl(ScreenBarController.stillOnCameraDefaultsKey)
                    .disabled(!ScreenBarLiveStatus.shared.cameraReadable)
            }
        }
    }
}
