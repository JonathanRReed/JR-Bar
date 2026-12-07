import JRBarUI
import AppKit
import JRBarCore
import SwiftUI

/// The palette's SwiftUI half, Raycast's layout on JR-Bar's glass: a
/// search field, one list of sectioned rows (icon, title, a quiet
/// subtitle, state tags and the row's kind), and a footer that always
/// says what Return does and that ⌘K has more. The ⌘K action panel
/// floats over the list's bottom-right corner with its own filter.
///
/// Keys never land here: the controller's local monitor routes arrows,
/// Return, ⎋ and every chord through `PaletteKeys` before the text
/// field sees them, so this view only draws and forwards clicks.
struct PaletteView: View {
    let model: PaletteModel
    /// The field's placeholder.
    let prompt: String
    let onQueryChange: @MainActor () -> Void
    /// A click on a row: select it and run its first verb.
    let onActivate: @MainActor (String) -> Void
    /// A verb picked from the action panel, the context menu, or
    /// VoiceOver's actions rotor — row id, action id.
    let onRun: @MainActor (String, String) -> Void
    let onToggleActions: @MainActor () -> Void
    /// A verb's field (`PaletteInput`): an edit, the footer's Send, the
    /// footer's Cancel.
    var onInputChange: @MainActor () -> Void = {}
    var onSubmitInput: @MainActor () -> Void = {}
    var onCancelInput: @MainActor () -> Void = {}
    /// The render proof's still: `ImageRenderer` draws neither a text
    /// field nor a scroll view's contents, so a snapshot swaps in their
    /// static twins. Never set in the app.
    var snapshot = false
    @FocusState private var focus: Field?

    enum Field: Hashable { case search, actions }

    var body: some View {
        VStack(spacing: 0) {
            searchBar
            Rectangle()
                .fill(Color.primary.opacity(0.08))
                .frame(height: 0.5)
            ZStack(alignment: .bottomTrailing) {
                list
                if model.actionsOpen, let item = model.selected {
                    PaletteActionPanel(model: model, item: item, focus: $focus, snapshot: snapshot,
                                       onRun: { onRun(item.id, $0) })
                        .padding(10)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            footer
        }
        .frame(width: PalettePanel.width, height: PalettePanel.height)
        .onAppear { focus = .search }
        // A reopen reuses this view: the field takes the keys again.
        .onChange(of: model.opens) { _, _ in focus = .search }
        .onChange(of: model.actionsOpen) { _, open in focus = open ? .actions : .search }
        .onChange(of: model.inputActive) { _, _ in focus = .search }
    }

    // MARK: Search

    /// The open verb's field, when one is open.
    private var input: PaletteInput? { model.inputAction?.input }

    /// One field, two jobs: the query, or — while a verb waits for
    /// words — those words, so focus never has to move between them.
    private var fieldText: Binding<String> {
        Binding(
            get: { model.inputActive ? model.inputText : model.query },
            set: { text in
                if model.inputActive {
                    model.inputText = text
                    onInputChange()
                } else {
                    model.query = text
                    onQueryChange()
                }
            })
    }

    private var searchBar: some View {
        let shown = model.inputActive ? model.inputText : model.query
        let placeholder = input?.prompt ?? prompt
        return HStack(spacing: 10) {
            Image(systemName: model.inputActive ? "text.cursor" : "magnifyingglass")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.title3).fontWeight(.medium)
                .accessibilityHidden(true)
            if snapshot {
                Text(shown.isEmpty ? placeholder : shown)
                    .foregroundStyle(shown.isEmpty ? AnyShapeStyle(JRBarTokens.Ink.tertiary) : AnyShapeStyle(.primary))
                    .jrbarType(.heading)
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                TextField("", text: fieldText, prompt: Text(placeholder))
                    .textFieldStyle(.plain)
                    .jrbarType(.heading)
                    .focused($focus, equals: .search)
                    .accessibilityLabel(input?.prompt ?? "Search JR-Bar")
            }
            if let selected = model.inputItem ?? (model.actionsOpen ? model.selected : nil) {
                // Raycast's breadcrumb: the panel, or the field, is about
                // this row.
                Text(selected.title)
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.callout).fontWeight(.medium)
                    .lineLimit(1)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(Color.primary.opacity(0.07)))
                    .accessibilityHidden(true)
            }
        }
        .padding(.horizontal, 18)
        .frame(height: 52)
        // The wait rule: a search still reading past three seconds runs a
        // beam along the field's bottom edge until its answers are in.
        .waitBeam(since: model.searchingSince, track: .baseline, tint: .accentColor)
    }

    // MARK: List

    @ViewBuilder
    private var list: some View {
        if let item = model.inputItem {
            // The field's context: the row it answers, alone and held
            // still — its subtitle is the question.
            rows([PaletteListSection(section: item.section, items: [item])])
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        } else if model.rows.isEmpty {
            emptyState
        } else if snapshot {
            // `ImageRenderer` draws no scroll view contents: the render
            // proof gets the first screenful of the same rows.
            rows(Self.firstScreenful(model.sections))
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        } else {
            ScrollViewReader { proxy in
                ScrollView {
                    rows(model.sections)
                        // The list's top, to scroll back to when a reopen
                        // reuses this view: a mark behind the rows, never
                        // one of them, so the lazy stack sizes its rows
                        // as it always has.
                        .background(alignment: .top) {
                            Color.clear.frame(height: 1).id(Self.topID).accessibilityHidden(true)
                        }
                }
                .scrollIndicators(.automatic)
                .onChange(of: model.selectedID) { _, id in
                    // Minimal scroll: the selection stays wholly visible
                    // without re-centring the list on every arrow.
                    if let id { proxy.scrollTo(id) }
                }
                .onChange(of: model.opens) { _, _ in proxy.scrollTo(Self.topID, anchor: .top) }
            }
        }
    }

    static let topID = "palette.list.top"

    /// The sections cut to what one screen of the list shows.
    static func firstScreenful(_ sections: [PaletteListSection], rows limit: Int = 8) -> [PaletteListSection] {
        var left = limit
        var out: [PaletteListSection] = []
        for section in sections where left > 0 {
            let items = Array(section.items.prefix(left))
            left -= items.count + 1
            out.append(PaletteListSection(section: section.section, items: items))
        }
        return out
    }

    private func rows(_ sections: [PaletteListSection]) -> some View {
        LazyVStack(alignment: .leading, spacing: 0) {
            ForEach(sections) { section in
                Text(section.section.title)
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.caption).fontWeight(.semibold)
                    .padding(.horizontal, 20)
                    .padding(.top, 10)
                    .padding(.bottom, 4)
                    .accessibilityAddTraits(.isHeader)
                ForEach(section.items) { item in
                    PaletteRowView(item: item, selected: item.id == model.selectedID,
                                   sectionTitle: section.section.title)
                        .id(item.id)
                        .onTapGesture { onActivate(item.id) }
                        .contextMenu {
                            ForEach(item.actions) { action in
                                Button(action.title) { onRun(item.id, action.id) }
                            }
                        }
                        .accessibilityActions {
                            ForEach(item.actions) { action in
                                Button(action.title) { onRun(item.id, action.id) }
                            }
                        }
                }
            }
        }
        .padding(.bottom, 8)
    }

    private var emptyState: some View {
        VStack(spacing: 10) {
            Image(systemName: model.searching ? "hourglass" : "magnifyingglass")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.title1).fontWeight(.regular)
                .frame(width: 52, height: 52)
                .background(Circle().fill(RadialGradient(colors: [Color.primary.opacity(0.10), Color.primary.opacity(0.03)],
                                                         center: .center, startRadius: 3, endRadius: 28)))
                .overlay(Circle().strokeBorder(Color.primary.opacity(0.08), lineWidth: 0.5))
            Text(model.searching ? "Searching menus and \(SurfaceWords.history)…" : "No results")
                .jrbarType(.body).fontWeight(.semibold)
            if !model.searching {
                Text("Try an app, a session, or a verb such as “hide”, “quiet 45m” or “scene”.")
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.callout)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .accessibilityElement(children: .combine)
    }

    // MARK: Footer

    private var footer: some View {
        HStack(spacing: 10) {
            Image(nsImage: NSImage(named: NSImage.applicationIconName) ?? NSImage())
                .resizable()
                .frame(width: 16, height: 16)
                .accessibilityHidden(true)
            Text((model.inputItem ?? model.selected)?.section.title ?? "JR-Bar")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .lineLimit(1)
            PaletteWaitNote(since: model.searchingSince)
            Spacer(minLength: 8)
            if let input {
                let words = model.inputText.trimmingCharacters(in: .whitespacesAndNewlines)
                PaletteFooterButton(title: input.submitTitle, caps: PaletteShortcut.primary.keycaps,
                                    action: onSubmitInput)
                    .disabled(words.isEmpty || !input.accepts(words))
                footerRule
                PaletteFooterButton(title: "Cancel", caps: ["⎋"], action: onCancelInput)
            } else if let item = model.selected, !model.actionsOpen {
                if let primary = item.primary {
                    PaletteFooterButton(title: primary.title, caps: PaletteShortcut.primary.keycaps) {
                        onRun(item.id, primary.id)
                    }
                } else if item.opensActions {
                    PaletteFooterButton(title: "Show actions", caps: PaletteShortcut.primary.keycaps,
                                 action: onToggleActions)
                }
                // The second verb earns the footer too — an ask's
                // Approve is the chord worth seeing without ⌘K.
                if let secondary = item.secondary {
                    footerRule
                    PaletteFooterButton(title: secondary.title, caps: PaletteShortcut.secondary.keycaps) {
                        onRun(item.id, secondary.id)
                    }
                }
                footerRule
            }
            if input == nil {
                PaletteFooterButton(title: model.actionsOpen ? "Close actions" : "Actions",
                                    caps: PaletteShortcut.actionPanel.keycaps,
                                    action: onToggleActions)
                    .disabled(model.selected?.actions.isEmpty ?? true)
            }
        }
        .jrbarType(.callout)
        .padding(.horizontal, 14)
        .frame(height: 40)
        .background(Color.primary.opacity(0.035))
        .overlay(alignment: .top) {
            Rectangle().fill(Color.primary.opacity(0.08)).frame(height: 0.5)
        }
    }

    private var footerRule: some View {
        Rectangle()
            .fill(Color.primary.opacity(0.12))
            .frame(width: 1, height: 14)
    }
}

/// One row: icon, title, subtitle, tags, kind — Raycast's list item.
struct PaletteRowView: View {
    let item: PaletteItem
    let selected: Bool
    /// The header the row stands under: a tag that only repeats it
    /// ("Needs you" under Needs you) is left off; under Results it shows.
    var sectionTitle: String?

    /// The tags worth drawing under `sectionTitle`.
    static func shownTags(_ tags: [PaletteTag], under sectionTitle: String?) -> [PaletteTag] {
        guard let sectionTitle else { return tags }
        return tags.filter { $0.text.caseInsensitiveCompare(sectionTitle) != .orderedSame }
    }

    private var tags: [PaletteTag] { Self.shownTags(item.tags, under: sectionTitle) }

    var body: some View {
        HStack(spacing: 10) {
            PaletteIconView(icon: item.icon, size: 22)
            HStack(spacing: 8) {
                Text(item.title)
                    .foregroundStyle(.primary)
                    .jrbarType(.body)
                    .lineLimit(1)
                    .layoutPriority(2)
                if let subtitle = item.subtitle, !subtitle.isEmpty {
                    Text(subtitle)
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.body)
                        .lineLimit(1)
                        .truncationMode(.tail)
                        .layoutPriority(0)
                }
            }
            Spacer(minLength: 12)
            ForEach(tags, id: \.self) { tag in
                PaletteTagView(tag: tag)
            }
            Text(item.kind) // jrbar-token-exception: PaletteItem.kind contains display titles
                .foregroundStyle(JRBarTokens.Ink.tertiary)
                .jrbarType(.callout)
                .lineLimit(1)
                .fixedSize()
        }
        .padding(.horizontal, 10)
        .frame(height: 40)
        .background(PaletteSelection(selected: selected, cornerRadius: 9))
        .padding(.horizontal, 8)
        .contentShape(Rectangle())
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(accessibilityLabel)
        .accessibilityHint(accessibilityHint)
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
    }

    private var accessibilityLabel: String {
        var parts = [item.title]
        if let subtitle = item.subtitle, !subtitle.isEmpty { parts.append(subtitle) }
        parts += tags.map(\.text)
        if let note = item.accessibilityNote { parts.append(note) }
        parts.append(item.kind)
        return parts.joined(separator: ", ")
    }

    private var accessibilityHint: String {
        if let primary = item.primary {
            return "Return to \(primary.title.lowercased()). Command K for all actions."
        }
        return item.opensActions ? "Return for the actions." : ""
    }
}

/// The selected row's highlight: a neutral wash, Raycast's rather than
/// the accent, so the tags keep their colours. With Increase Contrast
/// on it deepens and gains an edge, so the selection never rests on a
/// 10 % tint alone.
struct PaletteSelection: View {
    let selected: Bool
    let cornerRadius: CGFloat
    @Environment(\.colorSchemeContrast) private var contrast

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
        if selected {
            if contrast == .increased {
                shape.fill(Color.primary.opacity(0.2))
                    .overlay(shape.strokeBorder(Color.primary.opacity(0.55), lineWidth: 1))
            } else {
                shape.fill(Color.primary.opacity(0.1))
            }
        } else {
            Color.clear
        }
    }
}

/// A row's leading mark, 22 pt: an app's own icon, a provider's tile,
/// or an SF Symbol in white on a tinted tile — System Settings'
/// sidebar grammar, which is also Raycast's.
struct PaletteIconView: View {
    let icon: PaletteIcon
    var size: CGFloat = 22

    var body: some View {
        Group {
            switch icon {
            case .symbol(let name, let tint):
                ZStack {
                    RoundedRectangle(cornerRadius: size * 0.27, style: .continuous)
                        .fill(tint.color.gradient)
                    Image(systemName: name)
                        .resizable().scaledToFit().frame(width: size * 0.52, height: size * 0.52)
                        .foregroundStyle(.white)
                }
            case .app(let pid, let bundleID):
                Image(nsImage: PaletteAppIcons.icon(pid: pid, bundleID: bundleID))
                    .resizable()
                    .interpolation(.high)
            case .provider(let id):
                ProviderTile(style: ProviderStyle.style(for: id), size: size)
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

/// A state word on the right of a row.
struct PaletteTagView: View {
    let tag: PaletteTag

    var body: some View {
        if tag.text.hasPrefix("Quiet ") {
            Text(tag.text).foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.callout)
        } else {
            StatusBadge(tag.text, tint: tag.tone.color)
        }
    }
}

/// The ⌘K panel: the row's verbs with their chords, filterable.
struct PaletteActionPanel: View {
    let model: PaletteModel
    let item: PaletteItem
    var focus: FocusState<PaletteView.Field?>.Binding
    var snapshot = false
    let onRun: @MainActor (String) -> Void

    /// Rows the panel shows before it scrolls.
    static let unscrolledLimit = 8

    private func actionRows(_ actions: [PaletteAction]) -> some View {
        VStack(spacing: 0) {
            ForEach(Array(actions.enumerated()), id: \.element.id) { index, action in
                actionRow(action, selected: index == model.actionSelection)
                    .id(action.id)
                    .onTapGesture { onRun(action.id) }
            }
        }
        .padding(.bottom, 4)
    }

    var body: some View {
        let actions = model.visibleActions
        VStack(alignment: .leading, spacing: 0) {
            Text(item.title)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption).fontWeight(.semibold)
                .lineLimit(1)
                .padding(.horizontal, 14)
                .padding(.top, 10)
                .padding(.bottom, 4)
            if actions.isEmpty {
                Text("No matching actions")
                    .foregroundStyle(JRBarTokens.Ink.tertiary)
                    .jrbarType(.callout)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
            } else if actions.count <= Self.unscrolledLimit || snapshot {
                actionRows(actions)
            } else {
                ScrollViewReader { proxy in
                    ScrollView { actionRows(actions) }
                        .onAppear {
                            if let id = model.selectedAction?.id { proxy.scrollTo(id) }
                        }
                        .onChange(of: model.selectedAction?.id) { _, id in
                            if let id { proxy.scrollTo(id) }
                        }
                }
                .frame(height: CGFloat(Self.unscrolledLimit) * 30 + 4)
            }
            Rectangle().fill(Color.primary.opacity(0.08)).frame(height: 0.5)
            Group {
                if snapshot {
                    Text(model.actionQuery.isEmpty ? "Search for actions…" : model.actionQuery)
                        .foregroundStyle(JRBarTokens.Ink.tertiary)
                        .jrbarType(.body)
                        .frame(maxWidth: .infinity, alignment: .leading)
                } else {
                    TextField("", text: Binding(get: { model.actionQuery }, set: { model.actionQuery = $0 }),
                              prompt: Text("Search for actions…"))
                        .textFieldStyle(.plain)
                        .jrbarType(.body)
                        .focused(focus, equals: .actions)
                        .accessibilityLabel("Search actions for \(item.title)")
                }
            }
            .padding(.horizontal, 14)
            .frame(height: 36)
        }
        .frame(width: 320)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color(nsColor: .windowBackgroundColor))
                .shadow(color: .black.opacity(0.28), radius: 18, y: 8))
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.1), lineWidth: 0.5))
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Actions for \(item.title)")
    }

    private func actionRow(_ action: PaletteAction, selected: Bool) -> some View {
        HStack(spacing: 10) {
            Image(systemName: action.symbol)
                .foregroundStyle(action.isDestructive ? AnyShapeStyle(JRBarUI.Tone.failure.textColor) : AnyShapeStyle(JRBarTokens.Ink.secondary))
                .jrbarType(.body).fontWeight(.medium)
                .frame(width: 18)
            Text(action.title)
                .foregroundStyle(action.isDestructive ? AnyShapeStyle(JRBarUI.Tone.failure.textColor) : AnyShapeStyle(.primary))
                .jrbarType(.body)
                .lineLimit(1)
            Spacer(minLength: 8)
            if let chord = item.shortcut(for: action) {
                PaletteKeycaps(caps: chord.keycaps)
            }
        }
        .padding(.horizontal, 8)
        .frame(height: 30)
        .background(PaletteSelection(selected: selected, cornerRadius: 7))
        .padding(.horizontal, 6)
        .contentShape(Rectangle())
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(action.title)
        .accessibilityValue(item.shortcut(for: action)?.spoken ?? "")
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
    }
}

/// ⌘ K drawn as small key tops.
struct PaletteKeycaps: View {
    let caps: [String]

    var body: some View {
        HStack(spacing: 3) {
            ForEach(Array(caps.enumerated()), id: \.offset) { _, cap in
                Text(cap)
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.caption).fontWeight(.medium).fontDesign(.rounded)
                    .frame(minWidth: 18, minHeight: 18)
                    .padding(.horizontal, cap.count > 1 ? 4 : 0)
                    .background(RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .fill(Color.primary.opacity(0.08)))
            }
        }
        .accessibilityHidden(true)
    }
}

/// A footer verb: its title and its keycaps, clickable.
private struct PaletteFooterButton: View {
    let title: String
    let caps: [String]
    let action: @MainActor () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 6) {
                Text(title)
                    .foregroundStyle(.primary.opacity(0.85))
                    .lineLimit(1)
                PaletteKeycaps(caps: caps)
            }
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
    }
}

/// The HUD's face: a symbol and one line on glass, the confirmation a
/// verb leaves behind after the palette folds.
struct PaletteHUDView: View {
    let text: String
    let symbol: String

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: symbol)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.body).fontWeight(.semibold)
            Text(text)
                .jrbarType(.body).fontWeight(.medium)
                .lineLimit(1)
        }
        .padding(.horizontal, 16)
        .frame(height: PaletteHUD.height)
        .fixedSize()
        .accessibilityElement(children: .combine)
    }
}

extension PaletteTint {
    var color: Color {
        switch self {
        case .gray: return Color(nsColor: .systemGray)
        case .blue: return Color(nsColor: .systemBlue)
        case .orange: return JRBarUI.Tone.neutral.color // jrbar-token-exception: palette identifier, not a raw colour
        case .red: return JRBarUI.Tone.failure.color // jrbar-token-exception: palette identifier, not a raw colour
        case .green: return JRBarUI.Tone.done.color // jrbar-token-exception: palette identifier, not a raw colour
        case .purple: return Color(nsColor: .systemPurple)
        case .pink: return Color(nsColor: .systemPink)
        case .teal: return Color(nsColor: .systemTeal)
        case .indigo: return Color(nsColor: .systemIndigo)
        case .yellow: return Color(nsColor: .systemYellow)
        case .mint: return Color(nsColor: .systemMint)
        case .brown: return Color(nsColor: .systemBrown)
        case .provider(let id): return ProviderStyle.style(for: id).accent
        case .semantic(let tone): return tone.color
        }
    }
}

extension PaletteTag.Tone {
    var color: Color {
        switch self {
        case .neutral: return .secondary
        case .accent: return .accentColor
        case .attention: return JRBarUI.Tone.ask.color
        case .warning: return JRBarUI.Tone.warning.color
        case .alert: return JRBarUI.Tone.failure.color
        case .positive: return JRBarUI.Tone.done.color
        }
    }
}

/// App icons for the menu-bar rows, looked up once per palette open —
/// `NSRunningApplication` and LaunchServices are a lookup each, never
/// something to pay per frame.
@MainActor
enum PaletteAppIcons {
    static func icon(pid: Int32, bundleID: String?) -> NSImage {
        let url = RunningApps.shared.app(pid: pid)?.bundleURL
            ?? bundleID.flatMap { NSWorkspace.shared.urlForApplication(withBundleIdentifier: $0) }
        return url.map { ExternalFileMetadata.shared.icon($0) }
            ?? NSWorkspace.shared.icon(for: .applicationBundle)
    }

    /// Dropped on close — a relaunched app may have a new icon.
    static func reset() {}
}
